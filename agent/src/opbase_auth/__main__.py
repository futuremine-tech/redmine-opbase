"""`python -m opbase_auth`のエントリポイント（1I-DESIGN-pam-authentication.md 5.3節）"""
from __future__ import annotations

import logging

from opbase_auth import config, server


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    server.serve(config.SOCKET_PATH, config.load())


if __name__ == "__main__":
    main()
