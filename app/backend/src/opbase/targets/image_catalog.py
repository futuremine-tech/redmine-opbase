"""ImageCatalog: opbase-image-catalog/配下のRDCカタログJSON読み込み
(17-DESIGN-version-selection-filter.md参照、2026-09-03全面改訂)

opbaseは`list-all.json`のみを読む（RDCの`init --list --json`である`list.json`は今後
一切参照しない。opbase独自の基準で絞り込みを行うため、RDC側の`--list`/`--list-all`の
区別・内部のバージョンしきい値ロジック（例: Redmine 7.0.0以上はfuturemine/redmine）には
依存しない）。候補の見出しは生の`repo`名を使う。

タグは`latest`・裸のセマンティックバージョン（`^\\d+\\.\\d+\\.\\d+$`、RDC自身が
`init --list`のsemverフィルタで使う正規表現と同じ）・それ以外の非セマンティックバージョン
（OSサフィックス付きタグ・浮動タグ等）の3種に分類して返す。

対応要件: OPB-REQ-F0013
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

_SEMVER_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")
_VERSION_PREFIX_PATTERN = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?")


@dataclass(frozen=True)
class RepoGroup:
    repo: str
    has_latest: bool
    semver_tags: list[str]
    nonsemver_tags: list[str]


def _version_sort_key(tag: str) -> tuple[int, int, int, int]:
    """バージョン番号降順ソート用キー。先頭からmajor[.minor[.patch]]を抽出できるものは
    数値の降順で配置（"7.0.1-bookworm"は"7.0.1"部分で抽出され他の"7.0.1"系と同じ位置に
    まとまる）。抽出できないもの（"alpine"等）は最下位に配置する。
    """
    match = _VERSION_PREFIX_PATTERN.match(tag)
    if match:
        major = int(match.group(1))
        minor = int(match.group(2)) if match.group(2) else 0
        patch = int(match.group(3)) if match.group(3) else 0
        return (1, major, minor, patch)
    return (0, 0, 0, 0)


def load(catalog_dir: Path, *, product: Literal["redmine", "redmica"]) -> list[RepoGroup]:
    """`catalog_dir`配下の`list-all.json`を読み、`repositories[]`のうち
    `cli_option == f"--{product}"`の要素だけを対象に、各要素を1つの`RepoGroup`として返す
    （複数要素があっても統合しない。`"error"`キーを持つ要素は除外する）。
    `list.json`は存在しても読まない。ファイル不在時は空リストを返す。
    """
    file_path = Path(catalog_dir) / "list-all.json"
    if not file_path.exists():
        return []

    with open(file_path, encoding="utf-8") as f:
        data = json.load(f)

    cli_option = f"--{product}"
    groups: list[RepoGroup] = []
    for repository in data.get("repositories", []):
        if repository.get("cli_option") != cli_option:
            continue
        if "error" in repository:
            continue
        images = repository.get("images", [])
        tags = [image.split(":", 1)[1] for image in images]

        has_latest = "latest" in tags
        semver_tags = [t for t in tags if t != "latest" and _SEMVER_PATTERN.match(t)]
        nonsemver_tags = [t for t in tags if t != "latest" and not _SEMVER_PATTERN.match(t)]
        semver_tags.sort(key=_version_sort_key, reverse=True)
        nonsemver_tags.sort(key=_version_sort_key, reverse=True)

        groups.append(
            RepoGroup(
                repo=repository["repo"],
                has_latest=has_latest,
                semver_tags=semver_tags,
                nonsemver_tags=nonsemver_tags,
            )
        )
    return groups
