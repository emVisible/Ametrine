"""Alembic 迁移版本的单一读取点（doctor 与 init_db 共用）。

不在脚本里写死 head revision：每次加迁移都要同步两处字符串是必然漏的旧债，
之前 doctor 的台账已经因此把「已升级到最新」误报成 FAIL。
"""

from __future__ import annotations

from pathlib import Path


def alembic_head(backend_dir: Path | str | None = None) -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    backend = Path(backend_dir) if backend_dir is not None else Path(__file__).resolve().parent.parent
    cfg = Config(str(backend / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend / "alembic"))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    if not head:
        raise RuntimeError("alembic 没有 head revision")
    return head
