"""`opbase-event-ignore-patterns.yml`の読み込み・ホットリロード
(20-DESIGN-INTERNAL.md「#### events/ignore_patterns.py」参照)

対応要件: OPB-REQ-F0008, F0516
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Literal

import yaml

logger = logging.getLogger(__name__)

Target = Literal["system_log", "redmine_log"]


@dataclass
class IgnorePattern:
    target: Target
    pattern: re.Pattern
    reason: str


class IgnorePatternStore:
    def __init__(self) -> None:
        self._patterns: list[IgnorePattern] = []
        self._path: str | None = None
        self._mtime: float | None = None

    def load(self, path: str) -> None:
        """YAMLを読み込みコンパイル済み正規表現一覧を保持する。ファイル不在時は
        空リストとし、INFOログで警告を出力する。"""
        self._path = path
        if not os.path.exists(path):
            logger.info(
                "events.ignore_patterns: %s が見つかりません"
                "（ノイズが多く記録される可能性があります）",
                path,
            )
            self._patterns = []
            self._mtime = None
            return

        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or []

        patterns: list[IgnorePattern] = []
        for entry in raw:
            patterns.append(
                IgnorePattern(
                    target=entry["target"],
                    pattern=re.compile(entry["pattern"]),
                    reason=entry.get("reason", ""),
                )
            )
        self._patterns = patterns
        self._mtime = os.path.getmtime(path)

    def reload_if_changed(self) -> bool:
        """mtimeが前回読み込み時と異なれば`load`を再実行する。"""
        if self._path is None:
            return False
        if not os.path.exists(self._path):
            return False
        current_mtime = os.path.getmtime(self._path)
        if current_mtime == self._mtime:
            return False
        self.load(self._path)
        return True

    def is_ignored(self, target: Target, line: str) -> bool:
        return any(
            pattern.target == target and pattern.pattern.search(line)
            for pattern in self._patterns
        )
