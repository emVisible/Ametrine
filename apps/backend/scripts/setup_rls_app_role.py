"""Create/refresh the restricted PostgreSQL runtime role used for RLS enforcement.

Usage:
  .venv/bin/python scripts/setup_rls_app_role.py            # default role: ametrine_app
  .venv/bin/python scripts/setup_rls_app_role.py --role my_app

The role is LOGIN, NOSUPERUSER, NOBYPASSRLS, NOCREATEDB, NOCREATEROLE and gets
DML privileges on existing tables/sequences in schema public plus default
privileges for future tables created by POSTGRE_ADDR's owner. Migrations keep
running with POSTGRE_ADDR (admin/owner); point APP_POSTGRE_ADDR at this role.

Local Homebrew PostgreSQL usually trusts local connections; for password auth
set a password out-of-band (ALTER ROLE ... PASSWORD ...) and include it in the
APP_POSTGRE_ADDR URL.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config import postgre_addr  # noqa: E402

ROLE_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


async def run(role: str) -> dict:
    if not ROLE_RE.fullmatch(role):
        raise SystemExit(f"invalid role name: {role!r}")
    admin = create_async_engine(postgre_addr)
    try:
        async with admin.begin() as conn:
            dbname = (await conn.execute(text("SELECT current_database()"))).scalar()
            exists = (
                await conn.execute(
                    text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}
                )
            ).scalar()
            if not exists:
                await conn.execute(
                    text(
                        f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS '
                        "NOCREATEDB NOCREATEROLE"
                    )
                )
            await conn.execute(text(f'GRANT CONNECT ON DATABASE "{dbname}" TO "{role}"'))
            await conn.execute(text(f'GRANT USAGE ON SCHEMA public TO "{role}"'))
            await conn.execute(
                text(
                    f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{role}"'
                )
            )
            await conn.execute(
                text(
                    f'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO "{role}"'
                )
            )
            await conn.execute(
                text(
                    f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT '
                    f'SELECT, INSERT, UPDATE, DELETE ON TABLES TO "{role}"'
                )
            )
            await conn.execute(
                text(
                    f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT '
                    f'USAGE, SELECT, UPDATE ON SEQUENCES TO "{role}"'
                )
            )
            attrs = (
                await conn.execute(
                    text(
                        "SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole, rolcanlogin "
                        "FROM pg_roles WHERE rolname = :r"
                    ),
                    {"r": role},
                )
            ).first()
        base = make_url(postgre_addr)
        app_url = base.set(username=role)
        return {
            "role": role,
            "created_or_updated": True,
            "attributes": {
                "superuser": bool(attrs[0]),
                "bypassrls": bool(attrs[1]),
                "createdb": bool(attrs[2]),
                "createrole": bool(attrs[3]),
                "login": bool(attrs[4]),
            },
            "database": dbname,
            "app_postgre_addr_hint": str(app_url).replace(":", ":", 1),
            "next": "把 APP_POSTGRE_ADDR 指向该角色（保留 POSTGRE_ADDR 管理员给 alembic/运维）并重启后端",
        }
    finally:
        await admin.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", default="ametrine_app")
    args = parser.parse_args()
    import json

    print(json.dumps(asyncio.run(run(args.role)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
