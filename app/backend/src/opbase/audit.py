"""AuditLogger: ログイン成功時の操作ログ出力 (20-DESIGN-INTERNAL.md参照)

ログインしたLinuxアカウント名を記録する。

対応要件: OPB-REQ-F0304
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

_logger = logging.getLogger("opbase.audit")
if not _logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(_handler)
    _logger.setLevel(logging.INFO)
    _logger.propagate = False


def log_login_success(username: str) -> None:
    record = {
        "event": "login_success",
        "user": username,
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    _logger.info(json.dumps(record, ensure_ascii=False))
