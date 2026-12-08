# -*- coding: utf-8 -*-
"""值域索引测试：结构之外的「字段里到底有哪些值」。

背景：只索引表结构时，用户问「A4复印纸质量最好的是哪一个」会被判越界——
模型在上下文里找不到「A4复印纸」这个实体，而它其实是 price.item 的取值。
这里锁住三件事：
1. 低基数短文本列要采出值域；
2. 正文/描述类长文本列必须被排除（否则索引被污染）；
3. 凭据类与 ID 类列不进索引。
"""
from __future__ import annotations

import sqlite3

import pytest
from langchain_core.vectorstores import InMemoryVectorStore

from app.datasource import MAX_VALUE_LEN, SQLiteSource
from app.embeddings import HashEmbeddings
from app.schema_store import SchemaStore


@pytest.fixture()
def value_db(tmp_path):
    path = tmp_path / "value.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE price (
            id INTEGER PRIMARY KEY,
            item TEXT,
            unit_price REAL,
            quantity INTEGER
        );
        CREATE TABLE doc (
            id INTEGER PRIMARY KEY,
            title TEXT,
            content TEXT
        );
        CREATE TABLE users (
            id INTEGER PRIMARY KEY,
            name TEXT,
            email TEXT,
            password TEXT
        );
        CREATE TABLE catalog (
            id INTEGER PRIMARY KEY,
            sku TEXT,
            goods_name TEXT,
            remark TEXT
        );
        CREATE TABLE region (
            id INTEGER PRIMARY KEY,
            city_name TEXT
        );
        """
    )
    conn.executemany(
        "INSERT INTO price VALUES (?,?,?,?)",
        [
            (1, "A4复印纸", 21.5, 200), (2, "A4复印纸", 22.8, 150),
            (3, "签字笔", 2.8, 1000), (4, "签字笔", 2.4, 3000),
            (5, "档案盒", 8.6, 300),
        ],
    )
    long_text = "单笔采购金额超过 50 万元的，必须走公开招标，" * 4
    conn.executemany(
        "INSERT INTO doc VALUES (?,?,?)",
        [
            (1, "供应商准入规则", long_text),
            (2, "招标与询价流程", long_text + "流程说明"),
        ],
    )
    conn.executemany(
        "INSERT INTO users VALUES (?,?,?,?)",
        [(1, "张三", "zhangsan@example.com", "s3cret")],
    )
    # 高基数列：30 个互不相同的商品名 + 30 个 SKU 编码，都超过 MAX_VALUE_CARDINALITY
    long_remark = "该商品为季节性主推款，促销期间价格另议，" * 2
    conn.executemany(
        "INSERT INTO catalog VALUES (?,?,?,?)",
        [
            (i, f"SKU{i:04d}", f"商品名称{i:02d}号", long_remark)
            for i in range(1, 31)
        ],
    )
    # 15 个城市：未超过基数上限，但超过「最多列 12 个」的展示上限 → 截断要报总数
    conn.executemany(
        "INSERT INTO region VALUES (?,?)",
        [(i, f"城市{i:02d}") for i in range(1, 16)],
    )
    conn.commit()
    conn.close()
    return path


def test_value_samples_capture_low_cardinality(value_db):
    src = SQLiteSource(value_db)
    samples = src.value_samples("price")
    assert samples["item"] == ["A4复印纸", "签字笔", "档案盒"]
    # 数值列不是文本，不建值域
    assert "unit_price" not in samples
    assert "quantity" not in samples


def test_value_samples_exclude_long_text(value_db):
    """正文列必须被排除：doc.content 每条都远超长度上限。"""
    src = SQLiteSource(value_db)
    samples = src.value_samples("doc")
    assert "title" in samples
    assert "content" not in samples
    assert all(len(v) <= MAX_VALUE_LEN for vals in samples.values() for v in vals)


def test_value_samples_skip_credentials_and_ids(value_db):
    src = SQLiteSource(value_db)
    samples = src.value_samples("users")
    assert "name" in samples
    assert "email" not in samples
    assert "password" not in samples
    assert "id" not in samples


def test_value_document_is_retrievable_text(value_db):
    src = SQLiteSource(value_db)
    doc = src.value_document("price", src.value_samples("price"))
    assert "A4复印纸" in doc
    assert "price" in doc
    assert "LIKE" in doc          # 明确告诉模型怎么用这些值


def test_schema_document_includes_value_preview(value_db):
    src = SQLiteSource(value_db)
    samples = src.value_samples("price")
    text = src.schema_document("price", src.columns("price"), None, samples)
    assert "常见取值" in text
    assert "A4复印纸" in text


def test_schema_store_emits_value_documents(value_db):
    """索引里必须真的多出 kind=values 的文档，否则检索层拿不到值域。"""
    src = SQLiteSource(value_db)
    store = SchemaStore(
        value_db,
        None,
        embeddings=HashEmbeddings(256),
        vectorstore=InMemoryVectorStore(HashEmbeddings(256)),
        namespace="test_values",
        source=src,
    )
    kinds = [item["kind"] for item in store.items]
    assert "values" in kinds
    value_docs = [i for i in store.items if i["kind"] == "values"]
    assert any("A4复印纸" in d["text"] for d in value_docs)
    # values 文档必须标好所属表，检索结果才能把表名带给前端
    assert all(d["tables"] == ["price"] for d in value_docs if "A4复印纸" in d["text"])


# ---------------------------------------------------------------- 高基数列的声明
def test_high_cardinality_column_is_declared_not_dropped(value_db):
    """基数超上限的名称列不能整列丢掉，要留一句「这是名称列」。

    背景：商品名有 60 个取值，早期实现直接跳过，结果模型既不知道这是名称列，
    也没法判断「你说的这个商品到底有没有」，只能把不存在的商品当 0 交卷。
    """
    src = SQLiteSource(value_db)
    profiles = src.value_profile_many(["catalog"])["catalog"]
    name = profiles["goods_name"]
    assert name.kind == "high_card"
    assert name.values == []          # 不枚举取值，避免索引膨胀
    assert name.distinct == 30

    # 编码类和名称类的处理必须分开：编码只做等值，名称才做 LIKE
    assert profiles["sku"].kind == "identifier"

    # 长文本列单独声明，不参与精确匹配
    assert profiles["remark"].kind == "long_text"

    # 只要枚举值的老接口不受影响
    samples = src.value_samples("catalog")
    assert "goods_name" not in samples
    assert "sku" not in samples


def test_value_document_tells_how_to_match_and_when_to_stop(value_db):
    src = SQLiteSource(value_db)
    doc = src.value_document("catalog", src.value_profile_many(["catalog"])["catalog"])
    assert "goods_name" in doc and "名称类字段" in doc
    assert "LIKE" in doc
    # 「匹配不到就是库里没有」这句是防止拿 0 当答案的关键
    assert "没有这个名称" in doc
    assert "sku" in doc and "等值" in doc


def test_truncated_enumeration_reports_total_count(value_db):
    """枚举列只列前 N 个时要说明总数，否则模型以为列出的就是全部。"""
    src = SQLiteSource(value_db)
    profiles = src.value_profile_many(["region"])["region"]
    city = profiles["city_name"]
    assert city.kind == "enum"
    assert city.distinct == 15
    assert len(city.values) == 12
    assert city.truncated is True
    doc = src.value_document("region", profiles)
    assert "共 15 种" in doc


def test_enumeration_within_limit_is_not_marked_truncated(value_db):
    src = SQLiteSource(value_db)
    profiles = src.value_profile_many(["price"])["price"]
    assert profiles["item"].enumerated
    assert profiles["item"].truncated is False
    assert "A4复印纸" in src.value_document("price", profiles)


# ---------------------------------------------------------------- 「名称存不存在」回查
def test_like_name_filters_extract_column_and_keyword():
    from app.graph import like_name_filters

    assert like_name_filters("SELECT 1 FROM s WHERE s.store_name LIKE '%青岛店%'") == [
        ("store_name", "青岛店")
    ]
    assert like_name_filters("SELECT 1") == []
    # 引号里的片段必须被排除，否则拼回探测 SQL 会被截断
    assert like_name_filters("WHERE a LIKE '%x%' AND b LIKE '%y%'") == [("a", "x"), ("b", "y")]


def test_missing_names_只回查不存在的名称(value_db):
    """结果为空时用来区分「没数据」和「没这个东西」。

    不打桩整个 runtime：这个方法只用到 self.source，直接拿个只有 source 的对象调它。
    """
    from app.graph import BIRuntime

    class OnlySource:
        source = SQLiteSource(value_db)

    rt = OnlySource()
    hit = BIRuntime._missing_names(rt, "SELECT * FROM price WHERE item LIKE '%A4复印纸%'")
    assert hit == []
    miss = BIRuntime._missing_names(rt, "SELECT * FROM price WHERE item LIKE '%不存在的纸%'")
    assert miss == ["不存在的纸"]

