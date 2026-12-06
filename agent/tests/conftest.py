from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture
def rdc_info_result() -> dict:
    with open(FIXTURES_DIR / "rdc_info_result.json", encoding="utf-8") as f:
        return json.load(f)
