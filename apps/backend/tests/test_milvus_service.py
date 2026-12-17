"""Milvus 依赖惰性建连与 503 提示。"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from src import client
from src.middleware.exceptions import milvus_unavailable_handler
from src.vector.errors import MilvusServiceUnavailable


def test_get_milvus_service_is_lazy_and_reports_unavailable(monkeypatch):
    def fail_connect(*args, **kwargs):
        raise OSError("connection refused")

    def fail_client(*args, **kwargs):
        raise AssertionError("MilvusClient should not be constructed when Milvus is down")

    monkeypatch.setattr(client.socket, "create_connection", fail_connect)
    monkeypatch.setattr(client, "MilvusClient", fail_client)

    svc = asyncio.run(client.get_milvus_service())
    # 建依赖和收尾都不该触发建连
    svc.close()

    with pytest.raises(MilvusServiceUnavailable, match="Milvus 当前不可用"):
        svc.list_databases()


def test_lazy_milvus_connects_once_on_first_call(monkeypatch):
    created = []

    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeMilvus:
        def __init__(self, host, port):
            created.append((host, port))
            self.calls = []

        def list_databases(self):
            self.calls.append("list_databases")
            return ["default"]

    monkeypatch.setattr(
        client.socket, "create_connection", lambda *args, **kwargs: FakeSocket()
    )
    monkeypatch.setattr(client, "MilvusClient", FakeMilvus)

    svc = asyncio.run(client.get_milvus_service())
    assert svc.list_databases() == ["default"]
    assert svc.list_databases() == ["default"]
    assert len(created) == 1
    assert len(svc._client.calls) == 2


def test_system_service_reports_milvus_down_instead_of_raising(monkeypatch):
    from src.system.service import SystemService

    def fail_connect(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(client.socket, "create_connection", fail_connect)
    proxy = asyncio.run(client.get_milvus_service())
    svc = SystemService(
        relation_db=None,
        redis=SimpleNamespace(ping=lambda: True),
        milvus=proxy,
    )
    out = svc._probe_sync_services(True)
    assert out["redis"] == {"ok": True}
    assert out["milvus"]["ok"] is False
    assert out["milvus"]["reason"] == "MilvusServiceUnavailable"
    assert "Milvus" in out["milvus"]["detail"]


def test_milvus_unavailable_handler_returns_503_envelope():
    response = asyncio.run(
        milvus_unavailable_handler(
            SimpleNamespace(), MilvusServiceUnavailable("向量库 Milvus 当前不可用", retry_after=5)
        )
    )
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    body = json.loads(response.body)
    assert body["code"] == 503
    assert "Milvus" in body["message"]
    assert body["data"] is None
