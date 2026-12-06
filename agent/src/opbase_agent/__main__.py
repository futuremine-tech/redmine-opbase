"""opbase-agent のエントリポイント

`python -m opbase_agent` で起動する。agent.conf を読み込み、opbaseへの接続を
無期限に維持する（OPB-REQ-F0601, F0604）。systemdサービス（opbase-agent.service）の
ExecStartから呼び出される想定。

対応要件: (11-DESIGN-registry-and-opbase-agent.md 6節)
"""
from __future__ import annotations

import asyncio
import logging

from opbase_agent import config
from opbase_agent.client import run_forever


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = config.load()
    asyncio.run(run_forever(settings))


if __name__ == "__main__":
    main()
