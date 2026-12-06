"""blackbox_targets.write_file_sd の単体テスト (新規モジュール)

【インターフェース前提（STEP4実装者はレビューのこと）】

    def write_file_sd(entries: list[TargetEntry], output_path: Path) -> None: ...

各エントリの`registry.resolve_auth_url(entry)`を集め、Prometheusの`file_sd_configs`用
ターゲットファイル形式`[{"targets": [...]}]`を`output_path`へJSONとして書き出す。
`resolve_auth_url`が`None`を返すエントリ（`url`欠落。通常`validate()`済みのため発生しない）は
対象から除外する。URL解決ロジックは`registry.resolve_auth_url`を再利用し、本モジュールで
URL変換ロジックを重複実装しないこと
（20-DESIGN-INTERNAL.md「実装エージェントへの申し送り（追加分）」参照）。

対応要件: OPB-REQ-F0507
"""
from __future__ import annotations

import json
from pathlib import Path

from opbase.targets.blackbox_targets import write_file_sd
from opbase.targets.registry import TargetEntry


def make_entry(*, url: str, file_stem: str) -> TargetEntry:
    return TargetEntry(
        display_name=f"{file_stem} instance",
        host_id=f"host-{file_stem}",
        description=None,
        workspace_path=f"/opt/redmine-workspaces/{file_stem}",
        url=url,
        image=None,
        target_image_tag=None,
        auth_delegation=None,
        file_path=Path(f"/opbase-targets.d/{file_stem}.yml"),
    )


def test_write_file_sd_writes_resolved_urls(tmp_path: Path) -> None:
    """エントリ一覧からresolve_auth_url解決後のURL（=entry.url）を集めたfile_sd形式JSONを
    書き出す（2026-09-01、`locality`廃止に伴い変換なし、`16-DESIGN-locality-removal.md`参照）"""
    entry = make_entry(url="https://remote.example.com/redmine", file_stem="remote1")
    output_path = tmp_path / "opbase-targets.json"

    write_file_sd([entry], output_path)

    with open(output_path, encoding="utf-8") as f:
        written = json.load(f)
    assert written == [{"targets": ["https://remote.example.com/redmine"]}]


def test_write_file_sd_combines_multiple_entries_into_single_targets_list(
    tmp_path: Path,
) -> None:
    """複数エントリは1つのtargets配列へまとめて書き出される"""
    entry1 = make_entry(url="https://remote.example.com/redmine", file_stem="remote1")
    entry2 = make_entry(url="https://another.example.com/redmine7", file_stem="another1")
    output_path = tmp_path / "opbase-targets.json"

    write_file_sd([entry1, entry2], output_path)

    with open(output_path, encoding="utf-8") as f:
        written = json.load(f)
    assert len(written) == 1
    assert set(written[0]["targets"]) == {
        "https://remote.example.com/redmine",
        "https://another.example.com/redmine7",
    }
