# -*- coding: utf-8 -*-
"""数据导入层测试：解析、类型推断、注入防护、注册表生命周期。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from app.ingest import (
    DatasetManager, _coerce, _infer_type, _safe_ident, parse_csv, parse_json,
)

CSV_SAMPLE = (
    "month,store,revenue,orders\n"
    "2026-01,北京,12000,35\n"
    "2026-01,上海,9800,28\n"
    "2026-02,北京,15000,42\n"
)


@pytest.fixture()
def manager(tmp_path: Path):
    builtin = tmp_path / "builtin.db"
    conn = sqlite3.connect(builtin)
    conn.execute("CREATE TABLE orders (id INTEGER, amount REAL)")
    conn.execute("INSERT INTO orders VALUES (1, 320.5)")
    conn.commit()
    conn.close()
    notes = tmp_path / "notes.md"
    notes.write_text("## 口径\nGMV 只统计已完成订单。\n", encoding="utf-8")
    return DatasetManager(tmp_path / "datasets", builtin, notes, max_rows=10)


def test_safe_ident_rejects_injection():
    assert _safe_ident("store_metrics") == "store_metrics"
    for bad in ("1abc", "a-b", "a;DROP TABLE x", "", "a b", "x" * 70):
        with pytest.raises(ValueError):
            _safe_ident(bad)


def test_infer_type_and_coerce():
    assert _infer_type(["1", "2", "3"]) == "INTEGER"
    assert _infer_type(["1.5", "2", ""]) == "REAL"
    assert _infer_type(["北京", "上海"]) == "TEXT"
    assert _coerce("42", "INTEGER") == 42
    assert _coerce("", "REAL") is None
    assert _coerce("x" * 3000, "TEXT") == "x" * 2000


def test_parse_csv_and_json():
    fields, rows = parse_csv(CSV_SAMPLE, 100)
    assert fields == ["month", "store", "revenue", "orders"]
    assert len(rows) == 3 and rows[0]["store"] == "北京"
    jf, jr = parse_json(json.dumps([{"a": 1, "b": "x"}, {"a": 2, "b": "y"}],
                                  ensure_ascii=False), 100)
    assert jf == ["a", "b"] and len(jr) == 2
    jf2, jr2 = parse_json(json.dumps({"rows": [{"a": 1}]}), 100)
    assert jf2 == ["a"] and len(jr2) == 1


def test_parse_csv_rejects_bad_header_and_empty():
    with pytest.raises(ValueError, match="列名"):
        parse_csv("a;DROP TABLE x,v\n1,2\n", 100)
    with pytest.raises(ValueError, match="表头"):
        parse_csv("", 100)
    with pytest.raises(ValueError, match="数据行"):
        parse_csv("a,b\n", 100)


def test_parse_respects_max_rows():
    content = "a\n" + "\n".join(str(i) for i in range(30))
    _, rows = parse_csv(content, 5)
    assert len(rows) == 5


def test_import_creates_independent_db(manager: DatasetManager):
    meta = manager.import_dataset("门店月度", "csv", CSV_SAMPLE,
                                  table="store_metrics", notes="revenue 为营收")
    assert meta["rows"] == 3 and meta["columns"][2]["type"] == "INTEGER"
    db = Path(meta["db_path"])
    assert db.exists() and db.parent != manager.root
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM store_metrics").fetchone()[0] == 3
        assert conn.execute("SELECT revenue FROM store_metrics LIMIT 1").fetchone()[0] == 12000
    finally:
        conn.close()
    assert "revenue 为营收" in Path(meta["notes_path"]).read_text(encoding="utf-8")


def test_import_validation_errors(manager: DatasetManager):
    with pytest.raises(ValueError, match="format"):
        manager.import_dataset("x", "xml", CSV_SAMPLE)
    with pytest.raises(ValueError, match="表名"):
        manager.import_dataset("x", "csv", CSV_SAMPLE, table="a;DROP")
    with pytest.raises(ValueError, match="名称"):
        manager.import_dataset("", "csv", CSV_SAMPLE)


def test_activate_list_and_delete(manager: DatasetManager):
    assert manager.current()["id"] == "builtin"
    meta = manager.import_dataset("门店月度", "csv", CSV_SAMPLE, table="m")
    assert len(manager.list()) == 2
    manager.activate(meta["id"])
    assert manager.current()["id"] == meta["id"]
    db, notes = manager.paths()
    assert db.name == "data.db" and notes.exists()
    assert manager.preview(meta["id"])["rows"]
    assert manager.delete(meta["id"]) is True
    assert manager.current()["id"] == "builtin", "删除激活项后自动回退内置库"
    assert not Path(meta["db_path"]).exists()


def test_builtin_cannot_be_deleted(manager: DatasetManager):
    assert manager.delete("builtin") is False
    assert len(manager.list()) == 1


def test_update_notes_rewrites_file(manager: DatasetManager):
    manager.update_notes("builtin", "## 新口径\n只算已完成。")
    assert "新口径" in manager.builtin_notes.read_text(encoding="utf-8")


def test_manifest_persists_across_instances(tmp_path: Path):
    builtin = tmp_path / "b.db"
    sqlite3.connect(builtin).close()
    notes = tmp_path / "n.md"
    notes.write_text("x", encoding="utf-8")
    root = tmp_path / "datasets"
    m1 = DatasetManager(root, builtin, notes)
    meta = m1.import_dataset("A", "csv", CSV_SAMPLE, table="t")
    m1.activate(meta["id"])
    m2 = DatasetManager(root, builtin, notes)
    assert m2.current()["id"] == meta["id"], "激活状态写入 manifest 并可跨实例恢复"
