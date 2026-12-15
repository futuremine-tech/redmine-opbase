from __future__ import annotations

import sys
from pathlib import Path

# register.py はパッケージ化されていない単体スクリプト（1H-DESIGN-agent-setup-negotiation.md
# 2節参照）のため、tools/ 自身をsys.pathへ追加してテストからimportできるようにする。
sys.path.insert(0, str(Path(__file__).parent))
