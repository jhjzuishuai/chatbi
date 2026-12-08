# -*- coding: utf-8 -*-
"""向量后端选择：默认 sqlite、可选 chroma、未知值回退，都不能影响主链路。

chroma 未安装是默认状态（项目要求零额外依赖），所以「没装时给可操作的报错」
本身就是要测的行为，而不是跳过。
"""
from __future__ import annotations

import importlib.util

import pytest

from app.embeddings import HashEmbeddings
from app.vectorstore import _collection_name, build_vectorstore

CHROMA_INSTALLED = importlib.util.find_spec("langchain_chroma") is not None or \
    importlib.util.find_spec("langchain_community") is not None


class _Settings:
    def __init__(self, backend: str, path) -> None:
        self.vector_backend = backend
        self.vector_path = path


def test_collection_name_keeps_legal_names():
    assert _collection_name("sakila") == "sakila"
    assert _collection_name("ds_0ce58d5345") == "ds_0ce58d5345"


def test_collection_name_makes_illegal_names_legal():
    """中文库名 / 过短名 / 纯符号都要变成合法且不撞车的集合名。"""
    chinese = _collection_name("中文库名")
    assert len(chinese) >= 3
    assert chinese[0].isalnum() and chinese[-1].isalnum()
    # 不同库不能映射成同一个集合，否则检索会串库
    assert chinese != _collection_name("另一个中文库")

    short = _collection_name("a")
    assert len(short) >= 3 and short[0].isalnum() and short[-1].isalnum()


def test_default_backend_is_sqlite(tmp_path):
    store, meta = build_vectorstore(_Settings("sqlite", tmp_path / "v.db"), HashEmbeddings(), "sakila")
    assert meta["backend"] == "sqlite"
    assert meta["persistent"] is True
    store.add_texts(["影片租赁明细"], metadatas=[{"kind": "schema"}])
    assert store.count() == 1
    store.close()


def test_unknown_backend_falls_back_with_reason(tmp_path):
    """后端名拼错时不能静默走 sqlite，元信息里要留下 requested 与原因。"""
    _, meta = build_vectorstore(_Settings("faiss", tmp_path / "v.db"), HashEmbeddings(), "sakila")
    assert meta["backend"] == "sqlite"
    assert meta["requested"] == "faiss"
    assert "回退" in meta["fallback_reason"]


@pytest.mark.skipif(CHROMA_INSTALLED, reason="已安装 chroma 时走真实后端，另见下面的用例")
def test_chroma_missing_gives_actionable_error(tmp_path):
    """没装 chroma 时报错必须带安装命令，而不是裸 ModuleNotFoundError。"""
    with pytest.raises(RuntimeError) as err:
        build_vectorstore(_Settings("chroma", tmp_path / "v.db"), HashEmbeddings(), "sakila")
    msg = str(err.value)
    assert "langchain-chroma" in msg
    assert "sqlite" in msg


@pytest.mark.skipif(not CHROMA_INSTALLED, reason="未安装 chroma，跳过真实后端用例")
def test_chroma_backend_isolates_namespace(tmp_path):
    a, meta = build_vectorstore(_Settings("chroma", tmp_path / "v.db"), HashEmbeddings(), "sakila")
    assert meta["backend"] == "chroma"
    a.add_texts(["影片表"], metadatas=[{"kind": "schema"}])
    assert a.count() == 1
    # 重建前清空：reset 后计数归零，再写入不产生重复
    assert a.delete_namespace() == 1
    assert a.count() == 0
