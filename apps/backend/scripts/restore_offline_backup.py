"""Verify or restore an encrypted offline backup.

Restore is deliberately a CLI, not an HTTP write: replacing personal content
over the network is too easy to trigger by accident. The target tenant must
have an empty personal ledger.

  .venv/bin/python scripts/restore_offline_backup.py \
      --backup /path/offline-backup-t1-v1-xxxx.json --verify-only
  .venv/bin/python scripts/restore_offline_backup.py \
      --backup /path/offline-backup-t1-v1-xxxx.json --tenant amy --yes
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.client import async_session  # noqa: E402
from src.models import Tenant, TenantMember  # noqa: E402
from src.offline.backup import BackupService  # noqa: E402


async def run(args) -> dict:
    envelope = json.loads(Path(args.backup).read_text(encoding="utf-8"))
    async with async_session() as db:
        service = BackupService(db)
        try:
            payload = await service.decrypt_envelope(envelope)
        except Exception as exc:  # noqa: BLE001
            raise SystemExit(f"cannot decrypt backup: {getattr(exc, 'detail', exc)}")
        if args.verify_only:
            counts = payload.get("counts") or {}
            return {
                "ok": True,
                "tenant_id": payload.get("tenant_id"),
                "key_version": payload.get("key_version"),
                "space": payload.get("space"),
                "exported_at": payload.get("exported_at"),
                "counts": counts,
            }
        if not args.yes:
            raise SystemExit("refusing without --yes")
        tenant = (
            await db.execute(select(Tenant).where(Tenant.name == args.tenant))
        ).scalar_one_or_none()
        if tenant is None:
            raise SystemExit(f"tenant not found: {args.tenant}")
        owner = (
            await db.execute(
                select(TenantMember.user_id)
                .where(
                    TenantMember.tenant_id == tenant.id,
                    TenantMember.role == "owner",
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if owner is None:
            raise SystemExit(f"tenant has no owner: {args.tenant}")
        try:
            return await service.restore_into_empty_tenant(
                payload,
                target_tenant_id=tenant.id,
                owner_user_id=int(owner),
            )
        except ValueError as exc:
            raise SystemExit(str(exc))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup", required=True)
    parser.add_argument("--tenant", default="amy")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--yes", action="store_true")
    print(
        json.dumps(
            asyncio.run(run(parser.parse_args())),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
