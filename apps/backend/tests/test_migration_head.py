"""迁移 head 只有一处来源：与 alembic scripts 的当前 head 一致。"""

from __future__ import annotations

from pathlib import Path

from src.migration import alembic_head


def test_alembic_head_reads_current_script_head():
    backend = Path(__file__).resolve().parents[1]
    assert alembic_head(backend) == "p2e3f4a5b6c7"
    assert alembic_head() == "p2e3f4a5b6c7"
