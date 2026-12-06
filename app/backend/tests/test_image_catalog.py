"""ImageCatalog (opbase.targets.image_catalog) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】

17-DESIGN-version-selection-filter.md参照（2026-09-03改訂、[OPB-REQ-F0013]全面改訂）。
opbaseは`list-all.json`のみを読み、RDC側の`--list`/`--list-all`の区別・内部のバージョン
しきい値ロジックには依存しない。取得したタグを`latest`・裸のセマンティックバージョン
（`^\\d+\\.\\d+\\.\\d+$`）・非セマンティックバージョン（OSサフィックス付き・浮動タグ等）の
3種に分類する。

    @dataclass(frozen=True)
    class RepoGroup:
        repo: str
        has_latest: bool
        semver_tags: list[str]      # 降順ソート済み、"latest"を含まない
        nonsemver_tags: list[str]   # 降順ソート済み、"latest"・semver_tagsを含まない

    def load(catalog_dir: Path, *, product: Literal["redmine", "redmica"]) -> list[RepoGroup]: ...
        # 常に`list-all.json`のみを読む（`list.json`は存在しても無視する）。
        # repositories[]のうちcli_option == f"--{product}"の要素だけを対象に、各要素を
        # 1つのRepoGroupとして返す（複数要素があっても統合しない。"error"キーを持つ要素は
        # 除外する）。ファイル不在時は空リストを返す。

対応要件: OPB-REQ-F0013
"""
from __future__ import annotations

from pathlib import Path

from opbase.targets.image_catalog import RepoGroup, load


class TestLoadFiltersByProduct:
    def test_load_redmine_excludes_redmica_repositories(
        self, provisioning_catalog_dir: Path
    ) -> None:
        """OPB-REQ-F0013: load(product="redmine")はcli_option=="--redmine"の要素のみを
        対象とし、"--redmica"の要素を含まない"""
        groups = load(provisioning_catalog_dir, product="redmine")
        repos = {g.repo for g in groups}
        assert "redmica/redmica" not in repos
        assert "futuremine/redmica" not in repos

    def test_load_redmica_excludes_redmine_repositories(
        self, provisioning_catalog_dir: Path
    ) -> None:
        """OPB-REQ-F0013: load(product="redmica")は"--redmine"の要素を含まない"""
        groups = load(provisioning_catalog_dir, product="redmica")
        repos = {g.repo for g in groups}
        assert "library/redmine" not in repos
        assert "futuremine/redmine" not in repos


class TestLoadPreservesMultipleRepoGroups:
    def test_same_product_multiple_repos_not_merged(
        self, provisioning_catalog_dir: Path
    ) -> None:
        """OPB-REQ-F0013: 同一製品で複数のrepositories要素（library/redmine・
        futuremine/redmine）がある場合、統合されず別々のRepoGroupとして返る"""
        groups = load(provisioning_catalog_dir, product="redmine")
        repos = [g.repo for g in groups]
        assert "library/redmine" in repos
        assert "futuremine/redmine" in repos
        assert len(groups) == 2


class TestLoadExtractsTagsFromFullImageRef:
    def test_tags_contain_only_tag_part_not_repo_prefix(
        self, provisioning_catalog_dir: Path
    ) -> None:
        """OPB-REQ-F0013: images（"library/redmine:6.1.4"形式）からタグ部分のみが
        抽出される"""
        groups = load(provisioning_catalog_dir, product="redmine")
        library_redmine = next(g for g in groups if g.repo == "library/redmine")
        assert "6.1.4" in library_redmine.semver_tags
        assert "library/redmine:6.1.4" not in library_redmine.semver_tags


class TestLoadExcludesErrorElements:
    def test_error_repository_excluded_from_result(
        self, provisioning_catalog_dir: Path
    ) -> None:
        """OPB-REQ-F0013: "error"キーを持つrepositories要素は結果から除外される
        （list-all.jsonのredmica/redmicaがfetch_failed）"""
        groups = load(provisioning_catalog_dir, product="redmica")
        repos = [g.repo for g in groups]
        assert "redmica/redmica" not in repos
        # error要素以外（futuremine/redmica）は通常通り含まれる
        assert "futuremine/redmica" in repos


class TestLoadAlwaysUsesListAllJson:
    """OPB-REQ-F0013（2026-09-03全面改訂）: opbaseは`list-all.json`のみを読み、
    `list.json`は存在しても一切参照しない"""

    def test_latest_and_os_suffixed_tags_are_present(
        self, provisioning_catalog_dir: Path
    ) -> None:
        """list-all.json由来のlatest・OS別サフィックス付きタグが取得できる
        （list.jsonにはこれらが含まれないため、list-all.jsonが読まれている証拠になる）"""
        groups = load(provisioning_catalog_dir, product="redmine")
        library_redmine = next(g for g in groups if g.repo == "library/redmine")
        assert library_redmine.has_latest is True
        assert "6.1.4-bookworm" in library_redmine.nonsemver_tags

    def test_list_json_alone_is_ignored(self, tmp_path: Path) -> None:
        """list.jsonのみ存在しlist-all.jsonが無い場合、load()はlist.jsonを読まず
        空リストを返す（list.json自体が参照されないことの直接証明）"""
        (tmp_path / "list.json").write_text(
            '{"repositories": [{"cli_option": "--redmine", "repo": "library/redmine", '
            '"label": "x", "images": ["library/redmine:6.1.4"]}]}',
            encoding="utf-8",
        )
        groups = load(tmp_path, product="redmine")
        assert groups == []


class TestLoadReturnsEmptyWhenFileMissing:
    def test_returns_empty_list_when_list_all_json_missing(self, tmp_path: Path) -> None:
        """OPB-REQ-F0013: list-all.jsonが存在しない場合、空リストを返す（例外を送出しない）"""
        groups = load(tmp_path, product="redmine")
        assert groups == []


class TestTagClassification:
    """OPB-REQ-F0013: タグを`latest`/裸のセマンティックバージョン
    （`^\\d+\\.\\d+\\.\\d+$`）/非セマンティックバージョンの3種に分類する"""

    def test_bare_semver_tags_go_to_semver_tags(self, provisioning_catalog_dir: Path) -> None:
        groups = load(provisioning_catalog_dir, product="redmine")
        library_redmine = next(g for g in groups if g.repo == "library/redmine")
        assert set(library_redmine.semver_tags) == {"6.1.4", "6.1.3", "5.1.2"}

    def test_os_suffixed_and_floating_tags_go_to_nonsemver_tags(
        self, provisioning_catalog_dir: Path
    ) -> None:
        groups = load(provisioning_catalog_dir, product="redmine")
        futuremine_redmine = next(g for g in groups if g.repo == "futuremine/redmine")
        # "7.0.1-bookworm"・"7.0.1-trixie"（OSサフィックス付き）・"7"（浮動タグ）は
        # いずれも非セマンティックバージョン
        assert set(futuremine_redmine.nonsemver_tags) == {
            "7.0.1-bookworm",
            "7.0.1-trixie",
            "7",
        }
        assert set(futuremine_redmine.semver_tags) == {"7.0.1", "7.0.0"}

    def test_latest_is_extracted_into_has_latest_flag_not_tag_lists(
        self, provisioning_catalog_dir: Path
    ) -> None:
        groups = load(provisioning_catalog_dir, product="redmine")
        library_redmine = next(g for g in groups if g.repo == "library/redmine")
        assert library_redmine.has_latest is True
        assert "latest" not in library_redmine.semver_tags
        assert "latest" not in library_redmine.nonsemver_tags

    def test_has_latest_false_when_repo_has_no_latest_tag(
        self, provisioning_catalog_dir: Path
    ) -> None:
        groups = load(provisioning_catalog_dir, product="redmine")
        futuremine_redmine = next(g for g in groups if g.repo == "futuremine/redmine")
        assert futuremine_redmine.has_latest is False


class TestTagSortOrder:
    """OPB-REQ-F0013: `semver_tags`/`nonsemver_tags`はそれぞれ独立にバージョン番号の
    降順でソートされる。バージョン番号を先頭から抽出できないタグは末尾に来る。"""

    def test_semver_tags_sorted_descending_by_version(
        self, provisioning_catalog_dir: Path
    ) -> None:
        groups = load(provisioning_catalog_dir, product="redmine")
        library_redmine = next(g for g in groups if g.repo == "library/redmine")
        assert library_redmine.semver_tags == ["6.1.4", "6.1.3", "5.1.2"]

    def test_unparseable_nonsemver_tags_sink_to_bottom(
        self, provisioning_catalog_dir: Path
    ) -> None:
        """バージョン番号を先頭から抽出できないタグ（"alpine"）はnonsemver_tagsの末尾に来る"""
        groups = load(provisioning_catalog_dir, product="redmine")
        library_redmine = next(g for g in groups if g.repo == "library/redmine")
        assert library_redmine.nonsemver_tags[-1] == "alpine"
        assert set(library_redmine.nonsemver_tags[:-1]) == {
            "6.1.4-bookworm",
            "6.1.4-alpine",
        }
