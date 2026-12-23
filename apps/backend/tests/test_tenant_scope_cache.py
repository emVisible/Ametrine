"""Step 3：缓存键按 tenant + acl_epoch + principal 绑定，ACL 变更后旧键失效。"""

from __future__ import annotations

from src.llm.controller import ref_key
from src.llm.telemetry import telemetry_key
from src.tenant_scope import scoped_cache_key


def test_ref_and_telemetry_keys_bind_tenant_and_acl_epoch():
    a = ref_key(7, "sess-1", tenant_id=1, acl_epoch=3)
    b = ref_key(7, "sess-1", tenant_id=2, acl_epoch=3)
    c = ref_key(7, "sess-1", tenant_id=1, acl_epoch=4)
    d = ref_key(8, "sess-1", tenant_id=1, acl_epoch=3)
    assert len({a, b, c, d}) == 4
    assert "t1" in a and "e3" in a and "u7" in a

    t1 = telemetry_key(7, "sess-1", tenant_id=1, acl_epoch=3)
    t2 = telemetry_key(7, "sess-1", tenant_id=1, acl_epoch=4)
    t3 = telemetry_key(7, "sess-1", tenant_id=2, acl_epoch=4)
    assert len({t1, t2, t3}) == 3
    assert t1.startswith("chat_tel:t1:e3:u7:")
    assert "t-" not in t1
    # 旧调用（未传 tenant/epoch）也仍生成合法键，但不会与新键相撞
    legacy = telemetry_key(7, "sess-1")
    assert legacy not in {t1, t2, t3}


def test_scoped_cache_key_shape():
    key = scoped_cache_key(
        "kb_search", user_id=9, tenant_id=4, acl_epoch=12, suffix="q:foo"
    )
    assert key == "kb_search:t4:e12:u9:q:foo"
    assert scoped_cache_key(
        "kb_search", user_id=9, tenant_id=None, acl_epoch=0, suffix="q"
    ) == "kb_search:t-:e0:u9:q"
