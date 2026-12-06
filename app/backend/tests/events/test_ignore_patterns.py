"""events/ignore_patterns.py (`IgnorePatternStore`) の単体テスト
(20-DESIGN-INTERNAL.md「#### events/ignore_patterns.py」参照)

【インターフェース前提（STEP4実装者はレビューのこと）】

    class IgnorePatternStore:
        def load(self, path: str) -> None: ...
        def reload_if_changed(self) -> bool: ...
        def is_ignored(self, target: Literal["system_log", "redmine_log"], line: str) -> bool: ...

対応要件: OPB-REQ-F0008, F0516
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from opbase.events.ignore_patterns import IgnorePatternStore

SAMPLE_YAML = """\
- target: redmine_log
  pattern: '^Started GET /health'
  reason: "ヘルスチェックの通常アクセスログ"
- target: system_log
  pattern: 'Accepted publickey for'
  reason: "正常なSSH公開鍵認証ログ"
"""


def test_is_ignored_matches_only_the_declared_target(
    tmp_path: Path, ignore_patterns_sample_path: Path
) -> None:
    """OPB-REQ-F0008: YAML中のtargetに応じてis_ignoredが該当ドメインのみへマッチする"""
    store = IgnorePatternStore()
    store.load(str(ignore_patterns_sample_path))

    assert store.is_ignored("redmine_log", "Started GET /health/check") is True
    assert store.is_ignored("system_log", "Started GET /health/check") is False
    assert store.is_ignored("system_log", "Accepted publickey for admin") is True
    assert store.is_ignored("redmine_log", "Accepted publickey for admin") is False


def test_is_ignored_returns_false_always_when_file_missing(tmp_path: Path) -> None:
    """OPB-REQ-F0008: ファイル不在時はis_ignoredが常にFalseを返す"""
    missing_path = tmp_path / "does-not-exist.yml"
    store = IgnorePatternStore()
    store.load(str(missing_path))

    assert store.is_ignored("system_log", "anything ERROR happened") is False
    assert store.is_ignored("redmine_log", "anything ERROR happened") is False


def test_reload_if_changed_picks_up_new_patterns_after_mtime_change(tmp_path: Path) -> None:
    """OPB-REQ-F0008: mtime変化後にreload_if_changedを呼ぶと新しいパターンが反映される"""
    path = tmp_path / "opbase-event-ignore-patterns.yml"
    path.write_text(SAMPLE_YAML, encoding="utf-8")
    store = IgnorePatternStore()
    store.load(str(path))
    assert store.is_ignored("redmine_log", "Completed 500 Internal Server Error") is False

    new_content = SAMPLE_YAML + (
        "- target: redmine_log\n"
        "  pattern: 'Completed 500'\n"
        "  reason: \"追加テスト用パターン\"\n"
    )
    path.write_text(new_content, encoding="utf-8")
    # mtimeが確実に変化するよう明示的に未来時刻へ設定する（高速なファイルシステムだと
    # write間隔がmtime粒度未満になりうるため）
    future = time.time() + 5
    os.utime(path, (future, future))

    changed = store.reload_if_changed()

    assert changed is True
    assert store.is_ignored("redmine_log", "Completed 500 Internal Server Error") is True


def test_reload_if_changed_returns_false_when_mtime_unchanged(tmp_path: Path) -> None:
    """OPB-REQ-F0008: mtime変化が無い場合はreload_if_changedがFalseを返し再パースしない"""
    path = tmp_path / "opbase-event-ignore-patterns.yml"
    path.write_text(SAMPLE_YAML, encoding="utf-8")
    store = IgnorePatternStore()
    store.load(str(path))

    changed = store.reload_if_changed()

    assert changed is False
