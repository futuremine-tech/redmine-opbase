"""uvicornが読み込むASGIエントリ。`uvicorn opbase.asgi:app` で起動する。

uvicornの既定ログ設定は`uvicorn`/`uvicorn.access`等の専用loggerにのみハンドラを設定し、
root loggerにはハンドラを設定しない（`disable_existing_loggers: False`かつ`root`キーが
無いため、root logger自体には触れない）。そのため`opbase.*`配下の各モジュールのlogger
（`logging.getLogger(__name__)`）は、ここで明示的にハンドラ・レベルを設定しておかないと、
`docker logs`へ出力されない（OPB-REQ-F0628）。

root logger（`logging.basicConfig()`）ではなく`opbase`名前空間のloggerへ直接ハンドラを
設定する。root loggerに設定すると、`httpx`（Grafana/Prometheus・認証コンポーネントへの定期的な
HTTPリクエスト）等のサードパーティライブラリのINFOログも`docker logs`に出力され、
異常検知のノイズになるため（2026-10-08、実機確認で判明）。

対応要件: OPB-REQ-F0002, OPB-REQ-F0003, OPB-REQ-F0103, OPB-REQ-F0104, OPB-REQ-F0628
"""
from __future__ import annotations

import logging

from opbase.config import load
from opbase.main import create_app

_opbase_logger = logging.getLogger("opbase")
_opbase_logger.setLevel(logging.INFO)
_handler = logging.StreamHandler()
_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
_opbase_logger.addHandler(_handler)

app = create_app(load())
