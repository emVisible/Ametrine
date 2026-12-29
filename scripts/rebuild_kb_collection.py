#!/usr/bin/env python
"""从 PG 分块/文档重建单个知识库集合为 Milvus schema v2（需 --confirm）。"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "apps" / "backend"))


async def _run(args):
    from src.client import async_session, get_embedding_model, get_milvus_service
    from src.vector.documents.rebuild import rebuild_collection

    milvus = await get_milvus_service()
    embedding = get_embedding_model()
    async with async_session() as db:
        result = await rebuild_collection(
            db,
            database_name=args.database,
            collection_name=args.collection,
            milvus=milvus,
            embedding_model=embedding,
            confirm=args.confirm,
        )
    print(result)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True)
    parser.add_argument("--collection", required=True)
    parser.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    try:
        asyncio.run(_run(args))
    except Exception as exc:  # noqa: BLE001
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
