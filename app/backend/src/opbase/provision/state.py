"""ProvisionStateStore: grafana-provision.json の読み書き (20-DESIGN-INTERNAL.md参照)

対応要件: OPB-REQ-F0106, OPB-REQ-F0201, OPB-REQ-F0202
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class ProvisionState:
    provisioned_at: str
    service_account_id: int
    service_account_token: str
    admin_password: str


class ProvisionStateStore:
    def __init__(self, path: str) -> None:
        self._path = path

    def load(self) -> ProvisionState | None:
        if not os.path.exists(self._path):
            return None
        with open(self._path, encoding="utf-8") as f:
            data = json.load(f)
        return ProvisionState(**data)

    def save(self, state: ProvisionState) -> None:
        directory = os.path.dirname(self._path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(self._path, "w", encoding="utf-8") as f:
            json.dump(asdict(state), f)
        os.chmod(self._path, 0o600)
