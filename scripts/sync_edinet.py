"""Run or inspect the local EDINET metadata sync."""

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import database  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.middleware import TokenRedactingFormatter  # noqa: E402
from app.services.edinet_sync import SyncResult, sync_edinet, sync_status  # noqa: E402


async def main(status: bool) -> int:
    handler = logging.StreamHandler()
    handler.setFormatter(TokenRedactingFormatter("%(levelname)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    try:
        if status:
            async with database.AsyncSessionLocal() as db:
                print(json.dumps(await sync_status(db, settings), default=str, ensure_ascii=False, indent=2))
            return 0
        if settings.edinet_active:
            await database.upgrade_db()
        result = await sync_edinet(settings)
        if result == SyncResult.COMPLETE:
            print("EDINET同期が完了しました。")
            return 0
        if result == SyncResult.DISABLED:
            print("EDINET APIキーまたはEDINET_ENABLEDを確認してください。")
        elif result == SyncResult.BUSY:
            print("別の処理がEDINETを同期しています。")
        return 1
    finally:
        await database.engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true", help="同期状態を表示")
    raise SystemExit(asyncio.run(main(parser.parse_args().status)))
