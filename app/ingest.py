# -*- coding: utf-8 -*-
"""数据集导入与管理：让系统不再只能用固定样例库。

设计原则（面试要能讲清）：
1. 分析库只读、导入库可写，两者物理隔离 —— 导入走独立的 data.db，
   查询链路始终用 mode=ro 连接，导入接口永远不会污染在线分析路径。
2. 表名 / 列名一律正则白名单校验后再拼进 DDL，杜绝 CSV 头注入。
3. 每个数据集一个 namespace，切换时热重建 SchemaStore、allowed_tables、
   DataCatalog，并清空查询缓存（不同数据集的结果不能复用）。
4. 口径文档与数据一起管理，改口径会触发 RAG 索引重建。
"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .datasource import MySQLSource, build_source

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_COLS = 60
_MAX_CELL = 2000
_MAX_CONTENT = 5 * 1024 * 1024
# 业务规则文档是纯文本：20 万字足够写完整套口径，再大就该拆数据集而不是塞一篇
_MAX_KNOWLEDGE = 200_000


@dataclass
class DatasetMeta:
    id: str
    name: str
    kind: str                      # builtin | csv | json | mysql
    table: str
    rows: int
    columns: list[dict] = field(default_factory=list)
    db_path: str = ""
    notes_path: str = ""
    knowledge_path: str = ""
    created_at: float = 0.0
    builtin: bool = False
    notes: str = ""
    type: str = "sqlite"           # sqlite（文件导入）| mysql（直连）
    host: str = ""
    port: int = 3306
    user: str = ""
    password: str = ""
    database: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _safe_ident(value: str, what: str = "标识符") -> str:
    v = str(value or "").strip()
    if not v:
        raise ValueError(f"{what}不能为空")
    if len(v) > 64 or not _IDENT.match(v):
        raise ValueError(f"{what}不合法：{v[:40]!r}（只允许字母/数字/下划线，且不以数字开头）")
    return v


def _infer_type(values: list[Any]) -> str:
    """按列采样推断 SQLite 类型：整数字符串 -> INTEGER，浮点 -> REAL，否则 TEXT。

    CSV 读出来的值是字符串，不能只看 isinstance(int)，否则 12000 会被
    误判成 REAL；这里用正则判断「整列是否都是整数文本」。
    """
    present = [v for v in values if v not in (None, "")]
    if not present:
        return "TEXT"

    def is_int(v: Any) -> bool:
        if isinstance(v, bool):
            return False
        if isinstance(v, int):
            return True
        return bool(re.fullmatch(r"[+-]?\d+", str(v).strip()))

    if all(is_int(v) for v in present):
        return "INTEGER"
    numeric = True
    for v in present:
        try:
            float(v)
        except (TypeError, ValueError):
            numeric = False
            break
    return "REAL" if numeric else "TEXT"


def _coerce(value: Any, col_type: str) -> Any:
    if value in (None, ""):
        return None
    s = str(value)
    if len(s) > _MAX_CELL:
        s = s[:_MAX_CELL]
    if col_type == "INTEGER":
        try:
            return int(s)
        except ValueError:
            return None
    if col_type == "REAL":
        try:
            return float(s)
        except ValueError:
            return None
    return s


def parse_csv(content: str, max_rows: int) -> tuple[list[str], list[dict]]:
    try:
        reader = csv.DictReader(io.StringIO(content))
    except csv.Error as exc:
        raise ValueError(f"CSV 解析失败：{exc}") from exc
    fields = reader.fieldnames or []
    if not fields:
        raise ValueError("CSV 缺少表头")
    if len(fields) > _MAX_COLS:
        raise ValueError(f"列数超过上限 {_MAX_COLS}")
    clean_fields = [_safe_ident(f, "列名") for f in fields]
    if len(set(clean_fields)) != len(clean_fields):
        raise ValueError("存在重复的列名")
    rows: list[dict] = []
    for i, raw in enumerate(reader):
        if i >= max_rows:
            break
        rows.append({f: raw.get(orig) for f, orig in zip(clean_fields, fields)})
    if not rows:
        raise ValueError("CSV 没有数据行")
    return clean_fields, rows


def parse_json(content: str, max_rows: int) -> tuple[list[str], list[dict]]:
    try:
        payload = json.loads(content)
    except ValueError as exc:
        raise ValueError(f"JSON 解析失败：{exc}") from exc
    if isinstance(payload, dict):
        for key in ("rows", "data", "items"):
            if key in payload and isinstance(payload[key], list):
                payload = payload[key]
                break
    if not isinstance(payload, list):
        raise ValueError("JSON 需要是对象数组，或含 rows/data/items 数组的对象")
    rows = payload[:max_rows]
    if not rows or not isinstance(rows[0], dict):
        raise ValueError("JSON 数组的元素必须是对象")
    fields = [_safe_ident(k, "列名") for k in rows[0].keys()]
    if len(fields) > _MAX_COLS:
        raise ValueError(f"列数超过上限 {_MAX_COLS}")
    return fields, [{f: row.get(f) for f in fields} for row in rows]


class DatasetManager:
    """数据集注册表：manifest.json 记录元信息，每个数据集一个独立目录。"""

    def __init__(
        self,
        root: str | Path,
        builtin_db: str | Path,
        builtin_notes: str | Path,
        max_rows: int = 5000,
        knowledge_dir: str | Path | None = None,
    ) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.root / "manifest.json"
        self.builtin_db = Path(builtin_db)
        self.builtin_notes = Path(builtin_notes)
        self.max_rows = max_rows
        # 业务规则文档统一放在 knowledge 目录，文件名就是数据集 id：
        # 这样「往目录里丢一个 <id>.md」就等于上传，不需要前端，也不需要重启
        self.knowledge_dir = Path(knowledge_dir or (self.builtin_notes.parent / "knowledge"))
        self.knowledge_dir.mkdir(parents=True, exist_ok=True)
        self._state: dict = {"active": "builtin", "datasets": []}
        self._load()
        self._ensure_builtin()

    # ------------------------------------------------------------ 持久化
    def _load(self) -> None:
        if self.manifest_path.exists():
            try:
                data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("datasets"), list):
                    self._state = data
            except (ValueError, OSError):
                pass

    def _save(self) -> None:
        self.manifest_path.write_text(
            json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _ensure_builtin(self) -> None:
        items = [d for d in self._state["datasets"] if d.get("id") == "builtin"]
        if not items:
            self._state["datasets"].insert(0, {
                "id": "builtin",
                "name": "零售销售样例库（内置）",
                "kind": "builtin",
                "type": "sqlite",
                "table": "orders 等 5 张表",
                "rows": 37,
                "columns": [],
                "db_path": str(self.builtin_db),
                "notes_path": str(self.builtin_notes),
                "created_at": time.time(),
                "builtin": True,
                "notes": "",
            })
            if self._state.get("active") not in ("builtin",):
                self._state["active"] = "builtin"
            self._save()

    # ------------------------------------------------------------ 查询
    @staticmethod
    def _redact(item: dict) -> dict:
        """对外展示一律不带密码，只说明有没有配。"""
        out = dict(item)
        if out.get("type") == "mysql":
            out["has_password"] = bool(out.pop("password", ""))
        return out

    def list(self) -> list[dict]:
        active = self._state.get("active", "builtin")
        return [
            self._redact({**d, "active": d.get("id") == active})
            for d in self._state["datasets"]
        ]

    def _raw_get(self, dataset_id: str) -> dict | None:
        for d in self._state["datasets"]:
            if d.get("id") == dataset_id:
                return d
        return None

    def get(self, dataset_id: str) -> dict | None:
        item = self._raw_get(dataset_id)
        return self._redact(item) if item else None

    def current(self) -> dict:
        item = self._raw_get(self._state.get("active", "builtin"))
        if item is None:
            item = self._raw_get("builtin")
            self._state["active"] = "builtin"
            self._save()
        return self._redact({**item, "active": True})

    def paths(self, dataset_id: str | None = None) -> tuple[Path | None, Path]:
        """本地库路径。MySQL 数据集没有本地库文件，第一个返回 None。"""
        item = self._raw_get(dataset_id) if dataset_id else self._raw_get(
            self._state.get("active", "builtin")
        )
        if item is None:
            raise ValueError("数据集不存在")
        notes = Path(item["notes_path"]) if item.get("notes_path") else Path()
        if item.get("type") == "mysql":
            return None, notes
        return Path(item["db_path"]), notes

    def source_spec(self, dataset_id: str | None = None) -> dict:
        """给 build_source 用的连接信息（含密码，仅供内部装配）。"""
        item = self._raw_get(dataset_id) if dataset_id else self._raw_get(
            self._state.get("active", "builtin")
        )
        if item is None:
            raise ValueError("数据集不存在")
        if item.get("type") == "mysql":
            return {
                "type": "mysql",
                "host": item.get("host", "127.0.0.1"),
                "port": int(item.get("port", 3306)),
                "user": item.get("user", "root"),
                "password": item.get("password", ""),
                "database": item.get("database", ""),
                "notes_path": item.get("notes_path", ""),
            }
        return {
            "type": "sqlite",
            "db_path": item.get("db_path", ""),
            "notes_path": item.get("notes_path", ""),
        }

    # ------------------------------------------------------------ 连接数据库
    @staticmethod
    def test_mysql(host: str, port: int, user: str, password: str,
                   database: str) -> dict:
        """连接自检：不注册数据集，只验证能不能连上、库里有什么。"""
        src = MySQLSource(
            host=host, port=int(port), user=user,
            password=password, database=database,
        )
        info = src.ping()
        tables = src.tables()
        return {
            **info,
            "tables": tables[:30],
            "table_total": len(tables),
        }

    def connect_mysql(
        self,
        name: str,
        host: str,
        port: int,
        user: str,
        password: str,
        database: str,
        notes: str = "",
    ) -> dict:
        """把已有 MySQL 库注册成一个数据集：不搬数据，只登记连接与口径。"""
        name = str(name or "").strip()
        if not name or len(name) > 60:
            raise ValueError("数据集名称需为 1~60 个字符")
        if not str(database or "").strip():
            raise ValueError("数据库名不能为空")

        src = MySQLSource(
            host=host, port=int(port), user=user,
            password=password, database=database,
        )
        info = src.ping()
        tables = src.tables()
        if not tables:
            raise ValueError(f"库 {database} 中没有可用的基表")

        dataset_id = "ds_" + uuid.uuid4().hex[:10]
        folder = self.root / dataset_id
        folder.mkdir(parents=True, exist_ok=True)
        notes_path = folder / "notes.md"
        auto_notes = (
            f"## 数据集 {name}\n\n"
            f"直连 MySQL：{user}@{host}:{port}/{database}，"
            f"共 {len(tables)} 张表：{'、'.join(tables[:20])}"
            + ("…" if len(tables) > 20 else "")
            + "。该库数据实时读取，不需要导入。\n"
        )
        notes_path.write_text(
            auto_notes + (("\n" + notes.strip()) if notes.strip() else ""),
            encoding="utf-8",
        )

        meta = {
            "id": dataset_id,
            "name": name,
            "kind": "mysql",
            "type": "mysql",
            "table": f"{len(tables)} 张表",
            "rows": 0,
            "columns": [],
            "db_path": "",
            "notes_path": str(notes_path),
            "created_at": time.time(),
            "builtin": False,
            "notes": str(notes or "").strip(),
            "host": host,
            "port": int(port),
            "user": user,
            "password": password,
            "database": database,
            "server_version": info.get("server_version", ""),
            "readonly_account": info.get("readonly_account"),
        }
        self._state["datasets"].append(meta)
        self._save()
        return {**self._redact(meta), "active": False, "tables": tables}

    # ------------------------------------------------------------ 导入
    def import_dataset(
        self,
        name: str,
        fmt: str,
        content: str,
        table: str | None = None,
        notes: str = "",
    ) -> dict:
        name = str(name or "").strip()
        if not name or len(name) > 60:
            raise ValueError("数据集名称需为 1~60 个字符")
        if len(content) > _MAX_CONTENT:
            raise ValueError(f"内容超过 {_MAX_CONTENT // 1024 // 1024} MB 上限")
        fmt = fmt.lower().strip()
        if fmt not in ("csv", "json"):
            raise ValueError("format 只能是 csv 或 json")
        table_name = _safe_ident(table or "records", "表名")
        fields, rows = (parse_csv if fmt == "csv" else parse_json)(content, self.max_rows)
        types = {
            f: _infer_type([r.get(f) for r in rows[:200]])
            for f in fields
        }
        columns = [{"name": f, "type": types[f]} for f in fields]

        dataset_id = "ds_" + uuid.uuid4().hex[:10]
        folder = self.root / dataset_id
        folder.mkdir(parents=True, exist_ok=True)
        db_path = folder / "data.db"
        notes_path = folder / "notes.md"

        conn = sqlite3.connect(db_path)
        try:
            cols_ddl = ", ".join(f'"{c["name"]}" {c["type"]}' for c in columns)
            conn.execute(f'CREATE TABLE "{table_name}" ({cols_ddl})')
            placeholders = ", ".join("?" for _ in fields)
            col_list = ", ".join(f'"{f}"' for f in fields)
            conn.executemany(
                f'INSERT INTO "{table_name}" ({col_list}) VALUES ({placeholders})',
                [tuple(_coerce(r.get(f), types[f]) for f in fields) for r in rows],
            )
            conn.commit()
        finally:
            conn.close()

        auto_notes = (
            f"## 数据集 {name}\n\n"
            f"表 {table_name} 共 {len(rows)} 行，字段："
            + "、".join(f"{c['name']}({c['type']})" for c in columns)
            + "。该表可用于 SELECT 查询与聚合分析。\n"
        )
        notes_path.write_text(auto_notes + (("\n" + notes.strip()) if notes.strip() else ""),
                              encoding="utf-8")
        meta = {
            "id": dataset_id,
            "name": name,
            "kind": fmt,
            "type": "sqlite",
            "table": table_name,
            "rows": len(rows),
            "columns": columns,
            "db_path": str(db_path),
            "notes_path": str(notes_path),
            "created_at": time.time(),
            "builtin": False,
            "notes": notes.strip(),
        }
        self._state["datasets"].append(meta)
        self._save()
        return {**meta, "active": False}

    # ------------------------------------------------------------ 管理
    def activate(self, dataset_id: str) -> dict:
        item = self.get(dataset_id)
        if item is None:
            raise ValueError("数据集不存在")
        self._state["active"] = dataset_id
        self._save()
        return {**item, "active": True}

    def delete(self, dataset_id: str) -> bool:
        item = self.get(dataset_id)
        if item is None or item.get("builtin"):
            return False
        self._state["datasets"] = [
            d for d in self._state["datasets"] if d.get("id") != dataset_id
        ]
        if self._state.get("active") == dataset_id:
            self._state["active"] = "builtin"
        self._save()
        folder = self.root / dataset_id
        if folder.exists():
            for p in folder.iterdir():
                p.unlink(missing_ok=True)
            folder.rmdir()
        # 规则文档不在数据集目录里（要能被「直接丢文件」发现），要单独清掉
        self.knowledge_path_for(dataset_id).unlink(missing_ok=True)
        return True

    def update_notes(self, dataset_id: str, notes: str) -> dict:
        item = self.get(dataset_id)
        if item is None:
            raise ValueError("数据集不存在")
        if item.get("builtin"):
            # 内置口径文档允许编辑，方便演示「改口径 -> 重建索引」
            pass
        p = Path(item["notes_path"])
        p.write_text(str(notes or "").strip() + "\n", encoding="utf-8")
        item["notes"] = str(notes or "").strip()
        self._save()
        return dict(item)

    # ------------------------------------------------------------ 业务规则文档
    def knowledge_path_for(self, dataset_id: str) -> Path:
        """数据集专属规则文件的位置（只算路径，不判断是否存在）。

        命名规则「目录 + 数据集 id」是为了让「上传」等于「丢文件」：
        把 rules.md 拷成 <knowledge_dir>/builtin.md 就生效，不用调接口、不用重启。
        """
        return self.knowledge_dir / f"{_safe_ident(dataset_id, '数据集 id')}.md"

    def knowledge_text(self, dataset_id: str) -> dict:
        item = self.get(dataset_id)
        if item is None:
            raise ValueError("数据集不存在")
        p = self.knowledge_path_for(dataset_id)
        if not p.exists():
            # scope=none 表示「没有专属规则」，调用方据此决定要不要退回全局 faq.md
            return {"dataset": dataset_id, "scope": "none", "path": str(p), "text": ""}
        return {
            "dataset": dataset_id,
            "scope": "dataset",
            "path": str(p),
            "text": p.read_text(encoding="utf-8"),
        }

    def update_knowledge(self, dataset_id: str, text: str) -> dict:
        """写入 / 清空某个数据集的专属规则。空字符串 = 删除，退回全局兜底。"""
        item = self.get(dataset_id)
        if item is None:
            raise ValueError("数据集不存在")
        p = self.knowledge_path_for(dataset_id)
        body = str(text or "").strip()
        if not body:
            p.unlink(missing_ok=True)
            item["knowledge_path"] = ""
        else:
            if len(body) > _MAX_KNOWLEDGE:
                raise ValueError(f"规则文档过长（上限 {_MAX_KNOWLEDGE} 字）")
            p.write_text(body + "\n", encoding="utf-8")
            item["knowledge_path"] = str(p)
        self._save()
        return dict(item)

    # ------------------------------------------------------------ 表关系 / 建表语句
    @staticmethod
    def _sidecar(item: dict) -> Path:
        """关系与建表语句跟口径文件放同一目录，按数据集天然隔离。"""
        return Path(item["notes_path"]).parent

    def relation_text(self, dataset_id: str) -> str:
        item = self.get(dataset_id)
        if item is None:
            raise ValueError("数据集不存在")
        p = self._sidecar(item) / "relations.md"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def update_relations(self, dataset_id: str, text: str) -> dict:
        """人工声明表关系。空内容等于删除文件，退回全自动探测。"""
        item = self.get(dataset_id)
        if item is None:
            raise ValueError("数据集不存在")
        p = self._sidecar(item) / "relations.md"
        body = str(text or "").strip()
        if body:
            p.write_text(body + "\n", encoding="utf-8")
        elif p.exists():
            p.unlink()
        return dict(item)

    def ddl_text(self, dataset_id: str) -> str:
        item = self.get(dataset_id)
        if item is None:
            raise ValueError("数据集不存在")
        p = self._sidecar(item) / "schema.sql"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def update_ddl(self, dataset_id: str, text: str) -> dict:
        """上传建表语句：只取里面的外键约束，用来补线上库缺失的外键。"""
        item = self.get(dataset_id)
        if item is None:
            raise ValueError("数据集不存在")
        p = self._sidecar(item) / "schema.sql"
        body = str(text or "").strip()
        if body:
            p.write_text(body + "\n", encoding="utf-8")
        elif p.exists():
            p.unlink()
        return dict(item)

    def preview(self, dataset_id: str, limit: int = 5) -> dict:
        item = self.get(dataset_id)
        if item is None:
            raise ValueError("数据集不存在")

        # 直连库没有本地文件，直接从远端取前几行
        if item.get("type") == "mysql":
            try:
                src = build_source(self.source_spec(dataset_id))
                names = src.tables()
                if not names:
                    return {"columns": [], "rows": [], "table": ""}
                table = names[0]
                n = min(limit, 50)
                cols, rows = src.execute(
                    f"SELECT * FROM {src.quote(table)} LIMIT {n}", limit=n
                )
                return {"columns": cols, "rows": rows, "table": table}
            except Exception as exc:
                return {"columns": [], "rows": [], "table": "",
                        "error": f"{type(exc).__name__}: {exc}"}

        db = Path(item["db_path"])
        if not db.exists():
            return {"columns": [], "rows": []}
        conn = sqlite3.connect(f"file:{db.resolve().as_posix()}?mode=ro", uri=True)
        try:
            existing = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()]
            candidate = item["table"] if _IDENT.match(str(item["table"])) else ""
            table = candidate if candidate in existing else (existing[0] if existing else None)
            if table is None:
                return {"columns": [], "rows": [], "table": item["table"]}
            cur = conn.execute(f'SELECT * FROM "{table}" LIMIT ?', (min(limit, 50),))
            cols = [c[0] for c in cur.description] if cur.description else []
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        finally:
            conn.close()
        return {"columns": cols, "rows": rows, "table": table}
