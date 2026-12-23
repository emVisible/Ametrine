"""重分块分块 ACL 迁移规划（fail-closed）单测。"""

from __future__ import annotations

from src.relation.chunk_acl import content_anchor, content_hash, plan_rechunk_acl


def _old(cid, content, inherit=True):
    return {"id": cid, "content": content, "inherit_acl": inherit}


def _rel(relation="read", subject_id="7"):
    return {
        "relation": relation,
        "subject_type": "user",
        "subject_id": subject_id,
        "condition": {},
        "expires_at": None,
        "created_by": 1,
    }


def test_content_hash_normalizes_whitespace():
    assert content_hash("  a\n b\t c ") == content_hash("a b c")
    assert content_hash("a b") != content_hash("a c")
    assert content_anchor("a b") == {"text_sha256": content_hash("a b")}


def test_no_restricted_chunks_keeps_default_inheritance():
    plan = plan_rechunk_acl(
        [_old(1, "alpha"), _old(2, "beta")],
        [{"index": 0, "content": "alpha beta"}],
        {},
    )
    assert plan["plans"] == [
        {"index": 0, "inherit_acl": True, "anchor": {}, "relations": [],
         "pending_review": False}
    ]
    assert plan["migrated_old_ids"] == []
    assert plan["unmapped_old_ids"] == []
    assert plan["pending_new_indexes"] == []


def test_restricted_chunk_match_copies_inherit_and_relations():
    rels = {1: [_rel("read", "7"), _rel("write", "8")]}
    plan = plan_rechunk_acl(
        [_old(1, "secret", inherit=False)],
        [{"index": 0, "content": "secret"}, {"index": 1, "content": "secret"}],
        rels,
    )
    digest = content_hash("secret")
    for idx in (0, 1):
        item = plan["plans"][idx]
        assert item["inherit_acl"] is False
        assert item["anchor"] == {"text_sha256": digest}
        assert item["relations"] == rels[1]
        assert item["pending_review"] is False
    assert plan["migrated_old_ids"] == [1]
    assert plan["unmapped_old_ids"] == []
    assert plan["pending_new_indexes"] == []


def test_unmatched_new_chunk_fails_closed_pending_review():
    rels = {1: [_rel("read", "7")]}
    plan = plan_rechunk_acl(
        [_old(1, "old restricted text", inherit=False)],
        [{"index": 0, "content": "rechunked restricted text"}],
        rels,
    )
    item = plan["plans"][0]
    assert item["inherit_acl"] is False
    assert item["relations"] == []
    assert item["pending_review"] is True
    assert item["anchor"] == {
        "text_sha256": content_hash("rechunked restricted text"),
        "pending_review": True,
        "reason": "rechunk_acl_unmapped",
    }
    assert plan["migrated_old_ids"] == []
    assert plan["unmapped_old_ids"] == [1]
    assert plan["pending_new_indexes"] == [0]


def test_relation_only_restriction_migrates_and_plain_content_stays_plain():
    rels = {2: [_rel("read", "7")]}
    plan = plan_rechunk_acl(
        [_old(1, "public"), _old(2, "shared-only", inherit=True), _old(3, "removed", inherit=False)],
        [{"index": 0, "content": "public"}, {"index": 1, "content": "shared-only"}],
        rels,
    )
    plain, shared = plan["plans"]
    assert plain["inherit_acl"] is True
    assert plain["relations"] == []
    assert plain["pending_review"] is False
    assert shared["inherit_acl"] is True
    assert shared["relations"] == rels[2]
    assert shared["pending_review"] is False
    assert plan["migrated_old_ids"] == [2]
    assert plan["unmapped_old_ids"] == [3]
    assert plan["pending_new_indexes"] == []
