from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# register_client.py は opbase_agent パッケージに依存しない単体スクリプト
# （1H-DESIGN-agent-setup-negotiation.md 2節参照）のため、agent/ 自身をsys.pathへ
# 追加してテストからimportできるようにする。
sys.path.insert(0, str(Path(__file__).parent.parent))

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture
def rdc_info_result() -> dict:
    with open(FIXTURES_DIR / "rdc_info_result.json", encoding="utf-8") as f:
        return json.load(f)
