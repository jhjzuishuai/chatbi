# -*- coding: utf-8 -*-
"""值域采样的规模测试：从「表数 × 文本列数」次往返降到「表数」次。

背景：值域索引（哪些列是低基数短文本）原来是「每表每列一条 GROUP BY」，
1000 张表 × 3 个文本列 ≈ 3000 次往返，还要额外为每张表发一条 COUNT(*)，
串行跑一分钟以上。改成「每表一条抽样 SQL + 多表并发」后往返次数与列数无关。

这里锁住四件事：
1. 一张表只发一条业务 SQL（不能再按列数增长）；
2. 结果与「逐列 GROUP BY」一致（换了实现，不能换答案）；
3. 并发与串行结果相同（并发不能改变语义）；
4. 单表采样失败只影响该表，不拖垮整次索引构建。
"""
from __future__ import annotations

import sqlite3
import threading
from itertools import count

from app.datasource import (
    MAX_VALUE_CARDINALITY,
    MAX_VALUE_LEN,
    VALUE_SAMPLE_LIMIT,
    SQLiteSource,
)

_COUNTER = count()
_LOCK = threading.Lock()


class CountingSource(SQLiteSource):
    """记录业务 SQL 条数：用来证明采样不再随列数线性增长。"""

    def __init__(self, db_path, notes_path=None):
        super().__init__(db_path, notes_path)
        self.calls: list[str] = []

    def execute(self, sql, limit=200, timeout=5.0):
        with _LOCK:
            self.calls.append(sql)
        return super().execute(sql, limit, timeout)


def _build_db(path, tables: int = 20, rows: int = 200, text_cols: int = 4):
    """造一个「表多、列多」的库：模拟企业库的表结构规模。"""
    conn = sqlite3.connect(path)
    for i in range(tables):
        cols = ", ".join(f"c{j} TEXT" for j in range(text_cols))
        conn.execute(
            f'CREATE TABLE t{i:03d} (id INTEGER PRIMARY KEY, {cols}, '
            f"amount REAL, cnt INTEGER)"
        )
        payload = [
            (r, *[f"取值{r % 7}" for _ in range(text_cols)], 1.5 * r, r)
            for r in range(rows)
        ]
        placeholders = ",".join("?" * (text_cols + 3))
        conn.executemany(f"INSERT INTO t{i:03d} VALUES ({placeholders})", payload)
    conn.commit()
    conn.close()
    return path


def _legacy_samples(src: SQLiteSource, table: str) -> dict[str, list[str]]:
    """上一版实现（逐列 GROUP BY + 每表 COUNT），只用于对照答案。"""
    out: dict[str, list[str]] = {}
    for col in src.columns(table):
        if src._skip_value_column(col):
            continue
        q = src.quote
        inner = (f"SELECT {q(col.name)} AS v FROM {q(table)} "
                 f"WHERE {q(col.name)} IS NOT NULL AND {q(col.name)} <> ''")
        sql = (f"SELECT v, COUNT(*) AS n FROM ({inner}) s "
               f"GROUP BY v ORDER BY n DESC, v LIMIT {MAX_VALUE_CARDINALITY + 1}")
        try:
            _, rows = src.execute(sql, limit=MAX_VALUE_CARDINALITY + 1)
        except Exception:
            continue
        if not rows or len(rows) > MAX_VALUE_CARDINALITY:
            continue
        vals = [str(r["v"]) for r in rows]
        if any(len(v) > MAX_VALUE_LEN for v in vals):
            continue
        out[col.name] = vals[:VALUE_SAMPLE_LIMIT]
    return out


def test_one_query_per_table(tmp_path):
    """20 张表 × 4 个文本列：旧实现 20+80=100 条，新实现应当只有 20 条。"""
    db = _build_db(tmp_path / "scale.db", tables=20, rows=50, text_cols=4)
    src = CountingSource(db)
    tables = src.tables()
    src.calls.clear()

    src.value_samples_many(tables, workers=1)

    assert len(src.calls) == len(tables), f"应每表一条 SQL，实际 {len(src.calls)} 条"


def test_query_count_does_not_grow_with_columns(tmp_path):
    """列数翻倍，往返次数不变——这是这次改动的核心收益。"""
    db = _build_db(tmp_path / "cols.db", tables=6, rows=40, text_cols=2)
    narrow = CountingSource(db)
    narrow.calls.clear()
    narrow.value_samples_many(narrow.tables(), workers=1)

    wide_db = _build_db(tmp_path / "cols_wide.db", tables=6, rows=40, text_cols=8)
    wide = CountingSource(wide_db)
    wide.calls.clear()
    wide.value_samples_many(wide.tables(), workers=1)

    assert len(wide.calls) == len(narrow.calls)


def test_matches_legacy_answers(tmp_path):
    """换了取数方式，答案不能变：列集合与取值集合都要与逐列聚合一致。"""
    db = _build_db(tmp_path / "same.db", tables=8, rows=120, text_cols=3)
    src = SQLiteSource(db)
    for table in src.tables():
        new = src.value_samples(table)
        old = _legacy_samples(src, table)
        assert set(new) == set(old), table
        for col, vals in old.items():
            assert set(new[col]) == set(vals), (table, col)
            assert len(new[col]) <= VALUE_SAMPLE_LIMIT


def test_parallel_matches_serial(tmp_path):
    """并发只影响耗时，不影响结果顺序（顺序即提示词顺序）。"""
    db = _build_db(tmp_path / "par.db", tables=12, rows=80, text_cols=3)
    src = SQLiteSource(db)
    tables = src.tables()
    serial = src.value_samples_many(tables, workers=1)
    parallel = src.value_samples_many(tables, workers=8)
    assert serial == parallel
    assert list(serial) == tables          # 结果顺序跟输入表顺序一致


def test_broken_table_does_not_break_others(tmp_path):
    """单表采样失败（例如没权限/超时）只丢该表值域，其余照常。"""
    db = _build_db(tmp_path / "broken.db", tables=4, rows=30, text_cols=2)

    class FlakySource(SQLiteSource):
        def execute(self, sql, limit=200, timeout=5.0):
            if "t001" in sql:
                raise RuntimeError("模拟读表失败")
            return super().execute(sql, limit, timeout)

    out = FlakySource(db).value_samples_many(["t000", "t001", "t002"], workers=4)
    assert out["t000"], "正常表应采到值域"
    assert out["t001"] == {}
    assert out["t002"]


def test_long_text_and_credentials_still_excluded(tmp_path):
    """抽样实现不能把正文列或凭据列放进来。"""
    path = tmp_path / "guard.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE d (id INTEGER PRIMARY KEY, title TEXT, body TEXT, "
                 "email TEXT, pwd TEXT)")
    body = "采购金额超过 50 万元必须公开招标，" * 5
    conn.executemany(
        "INSERT INTO d VALUES (?,?,?,?,?)",
        [(1, "管理办法", body, "a@b.com", "x1"), (2, "实施细则", body, "c@d.com", "x2")],
    )
    conn.commit()
    conn.close()

    samples = SQLiteSource(path).value_samples("d")
    assert "title" in samples
    assert "body" not in samples
    assert "email" not in samples
    assert "pwd" not in samples
    assert all(len(v) <= MAX_VALUE_LEN for vals in samples.values() for v in vals)
