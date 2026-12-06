"""TargetRegistry (opbase.targets.registry) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】
20-DESIGN-INTERNAL.md 内部設計（追加）節の `TargetRegistry` はモジュール構成表で
「配置: app/backend/src/opbase/targets/registry.py」「公開関数: load_all/validate/write_back」
と記載されており、既存の `opbase.config`（クラスを持たず関数のみのモジュール）と同じ
スタイルを踏襲する。すなわち `TargetRegistry` は具象クラスではなく、モジュール
`opbase.targets.registry` そのものを指す。

このファイルで前提とする公開シンボル:

    class TargetEntry(pydantic.BaseModel):
        display_name: str | None
        host_id: str | None
        description: str | None = None
        workspace_path: str | None
        url: str | None = None
        image: str | None = None
        target_image_tag: str | None = None
        auth_delegation: Literal["primary", "fallback"] | None = None
        file_path: Path | None = None   # 内部管理。書き戻し対象ファイルの絶対パス

    class RegistryValidationError(ValueError): ...

    def load_all(dir_path: Path) -> list[TargetEntry]: ...
    def validate(entries: list[TargetEntry]) -> None: ...
    def write_back(entry: TargetEntry, *, image: str, target_image_tag: str) -> None: ...
    def resolve_auth_url(entry: TargetEntry) -> str | None: ...

    # インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」#### targets/registry.py
    # （既存拡張）」参照。STEP3着手時に判明した記載漏れを解消し確定したシグネチャ、
    # design_log.md 2026-08-29 18:25エントリ参照）
    def create_entry(
        targets_dir: Path,
        *,
        display_name: str,
        host_id: str,
        workspace_path: str,
        url: str,
        description: str | None = None,
    ) -> TargetEntry: ...
    def remove_entry(entry: TargetEntry) -> None: ...

設計判断の要点（create_entry/remove_entry、2026-08-29追加）:
- ファイル名は`workspace_path`の末尾ディレクトリ名から生成する
  （例: `workspace_path="/opt/redmine-workspaces/redmine-foo"`なら`redmine-foo.yml`）。
- `image`・`target_image_tag`・`product`・`redmine_version`は作成時点では設定せず`None`の
  ままとする（既存のenrichment機構が後から自動的に補完するため）。
- `auth_delegation`は`_write_back_yaml`（ruamel round-trip）のドキュメントオブジェクトへ
  明示的に`None`を代入し、空値キー（`auth_delegation:`）として書き出す（キー省略ではない）。

設計判断の要点（人間レビュー用に明記、実装時に訂正。design_log 2026-08-20エントリ参照）:
- `load_all` と `validate` は責務を分離する。`load_all` はYAMLの寛容なパースのみを行い、
  必須項目（表示名・ホスト識別子・ワークスペースパス・URL）が欠けていてもここでは
  例外を送出しない（そのため TargetEntry の各フィールドは Optional として定義する）。
  必須項目検証・primary/fallback件数検証は `validate` に一本化する
  （20-DESIGN-INTERNAL.md「#### TargetRegistry」の関数分割に対応）。
- `validate` は違反を検出したら `RegistryValidationError`（理由を含むメッセージ）を送出する。
  複数ファイルにまたがる違反（primary 0件 / primary・fallback 2件以上）はエントリ一覧全体を見て
  判定する。
- **`url`は自動取得項目ではなく必須入力項目**（実機確認で判明した設計訂正）。RDCの
  `info --json`が返す`redmine_bind`はRedmineホスト自身から見たbindアドレス（多くの場合
  `127.0.0.1`バインド）であり、opbaseコンテナから機械的に到達可能なアドレスへ変換する手段が
  無いため、`url`は利用者が自身のブラウザからアクセスする際のURLをそのまま入力する必須項目
  へ変更した（`validate`の必須検証対象に含める）。`image`・`target_image_tag`のみ
  opbase-agent経由の自動取得（enrichment）対象として残る。
- `resolve_auth_url`は、`entry.url`（ブラウザから見た値）をそのまま返す（2026-09-01、
  `locality`廃止に伴い`host.docker.internal`書き換えロジックを削除、
  `16-DESIGN-locality-removal.md`参照）。

対応要件: OPB-REQ-F0001, OPB-REQ-F0004, OPB-REQ-F0005, OPB-REQ-F0301, OPB-REQ-F0602
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from opbase.targets.registry import (
    RegistryValidationError,
    create_entry,
    load_all,
    remove_entry,
    resolve_auth_url,
    validate,
    write_back,
)


def write_yaml(path: Path, data: dict) -> Path:
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True)
    return path


VALID_PRIMARY = {
    "display_name": "本番Redmine",
    "host_id": "redmine-host-1",
    "workspace_path": "/opt/redmine-workspaces/primary",
    "url": "https://primary.example.com",
    "auth_delegation": "primary",
}

VALID_FALLBACK = {
    "display_name": "予備Redmine",
    "host_id": "redmine-host-2",
    "workspace_path": "/opt/redmine-workspaces/fallback",
    "url": "https://fallback.example.com",
    "auth_delegation": "fallback",
}


class TestLoadAll:
    def test_load_all_reads_every_yaml_file_in_directory(self, tmp_path: Path) -> None:
        write_yaml(tmp_path / "primary.yml", VALID_PRIMARY)
        write_yaml(tmp_path / "fallback.yml", VALID_FALLBACK)

        entries = load_all(tmp_path)

        assert len(entries) == 2
        by_host = {e.host_id: e for e in entries}
        assert by_host["redmine-host-1"].display_name == "本番Redmine"
        assert by_host["redmine-host-1"].auth_delegation == "primary"
        assert by_host["redmine-host-2"].auth_delegation == "fallback"

    def test_load_all_sets_file_path_for_write_back(self, tmp_path: Path) -> None:
        yml_path = write_yaml(tmp_path / "primary.yml", VALID_PRIMARY)
        entries = load_all(tmp_path)
        assert entries[0].file_path == yml_path

    def test_load_all_does_not_raise_for_missing_required_fields(self, tmp_path: Path) -> None:
        """必須項目の検証は validate() の責務であり、load_all() 単体では例外にしない"""
        incomplete = {"display_name": "不完全なインスタンス"}
        write_yaml(tmp_path / "incomplete.yml", incomplete)
        entries = load_all(tmp_path)
        assert len(entries) == 1
        assert entries[0].host_id is None

    def test_load_all_ignores_leftover_locality_key_in_legacy_yaml(
        self, tmp_path: Path
    ) -> None:
        """09-REQUIREMENTS-CHANGE-locality-removal.md「スコープ外」節: 既存の
        opbase-targets.d/*.yml実データに廃止済みの`locality:`行が残っていても、
        pydanticの既定動作（未知キーは無視）により読み込み・検証とも失敗しないこと
        （実データの移行は不要という設計判断の裏付け。2026-09-01追加、
        16-DESIGN-locality-removal.md参照）"""
        legacy_data = dict(VALID_PRIMARY)
        legacy_data["locality"] = "local"  # 廃止済みだが利用者環境に残り得るキー
        write_yaml(tmp_path / "primary.yml", legacy_data)

        entries = load_all(tmp_path)
        assert len(entries) == 1
        assert entries[0].host_id == VALID_PRIMARY["host_id"]
        validate(entries)  # 例外を送出しないこと


class TestValidate:
    def test_validate_raises_when_display_name_missing(self, tmp_path: Path) -> None:
        """OPB-REQ-F0005: 表示名欠落で例外"""
        data = dict(VALID_PRIMARY)
        del data["display_name"]
        write_yaml(tmp_path / "primary.yml", data)
        entries = load_all(tmp_path)
        with pytest.raises(RegistryValidationError):
            validate(entries)

    def test_validate_raises_when_host_id_missing(self, tmp_path: Path) -> None:
        """OPB-REQ-F0005: ホスト識別子欠落で例外"""
        data = dict(VALID_PRIMARY)
        del data["host_id"]
        write_yaml(tmp_path / "primary.yml", data)
        entries = load_all(tmp_path)
        with pytest.raises(RegistryValidationError):
            validate(entries)

    def test_validate_raises_when_workspace_path_missing(self, tmp_path: Path) -> None:
        """OPB-REQ-F0005: ワークスペースパス欠落で例外"""
        data = dict(VALID_PRIMARY)
        del data["workspace_path"]
        write_yaml(tmp_path / "primary.yml", data)
        entries = load_all(tmp_path)
        with pytest.raises(RegistryValidationError):
            validate(entries)

    def test_validate_raises_when_url_missing(self, tmp_path: Path) -> None:
        """OPB-REQ-F0005: URL欠落で例外（実装時の訂正により必須項目化）"""
        data = dict(VALID_PRIMARY)
        del data["url"]
        write_yaml(tmp_path / "primary.yml", data)
        entries = load_all(tmp_path)
        with pytest.raises(RegistryValidationError):
            validate(entries)

    def test_validate_allows_missing_description(self, tmp_path: Path) -> None:
        """OPB-REQ-F0005: 説明（Description）欠落は許容される（任意項目）"""
        data = dict(VALID_PRIMARY)
        assert "description" not in data
        write_yaml(tmp_path / "primary.yml", data)
        entries = load_all(tmp_path)
        validate(entries)  # 例外を送出しないこと

    def test_validate_raises_when_no_primary(self, tmp_path: Path) -> None:
        """OPB-REQ-F0001: 認証委譲フラグprimaryが0件で例外"""
        data = dict(VALID_FALLBACK)
        write_yaml(tmp_path / "fallback.yml", data)
        entries = load_all(tmp_path)
        with pytest.raises(RegistryValidationError):
            validate(entries)

    def test_validate_raises_when_two_primary(self, tmp_path: Path) -> None:
        """OPB-REQ-F0004: primaryが2件以上で例外"""
        data1 = dict(VALID_PRIMARY)
        data2 = dict(VALID_PRIMARY)
        data2["host_id"] = "redmine-host-9"
        write_yaml(tmp_path / "primary1.yml", data1)
        write_yaml(tmp_path / "primary2.yml", data2)
        entries = load_all(tmp_path)
        with pytest.raises(RegistryValidationError):
            validate(entries)

    def test_validate_raises_when_two_fallback(self, tmp_path: Path) -> None:
        """OPB-REQ-F0004: fallbackが2件以上で例外"""
        primary = dict(VALID_PRIMARY)
        fallback1 = dict(VALID_FALLBACK)
        fallback2 = dict(VALID_FALLBACK)
        fallback2["host_id"] = "redmine-host-9"
        write_yaml(tmp_path / "primary.yml", primary)
        write_yaml(tmp_path / "fallback1.yml", fallback1)
        write_yaml(tmp_path / "fallback2.yml", fallback2)
        entries = load_all(tmp_path)
        with pytest.raises(RegistryValidationError):
            validate(entries)

    def test_validate_passes_for_valid_registry_fixture(
        self, opbase_targets_valid_dir: Path
    ) -> None:
        """tests/fixtures/opbase_targets_valid/ 一式（primary1件・fallback1件・
        image/target_image_tag未確定の追加インスタンス1件）が検証を通過すること"""
        entries = load_all(opbase_targets_valid_dir)
        validate(entries)  # 例外を送出しないこと
        assert len(entries) == 3


class TestWriteBack:
    def test_write_back_persists_image_and_tag_to_file(self, tmp_path: Path) -> None:
        """OPB-REQ-F0602: enrichment結果(image/target_image_tag)をYAMLへ書き戻す。
        urlは利用者入力の必須項目のためwrite_backの対象外（実装時の訂正）"""
        data = dict(VALID_PRIMARY)
        yml_path = write_yaml(tmp_path / "primary.yml", data)
        entries = load_all(tmp_path)
        entry = entries[0]

        write_back(
            entry,
            image="futuremine/redmine:6.0.3",
            target_image_tag="6.0.3",
        )

        with open(yml_path, encoding="utf-8") as f:
            written = yaml.safe_load(f)
        assert written["image"] == "futuremine/redmine:6.0.3"
        assert written["target_image_tag"] == "6.0.3"
        # 書き戻し後もurl・他の必須項目は利用者入力のまま保持されていること
        assert written["url"] == VALID_PRIMARY["url"]
        assert written["display_name"] == VALID_PRIMARY["display_name"]
        assert written["host_id"] == VALID_PRIMARY["host_id"]

    def test_write_back_persists_product_and_redmine_version(self, tmp_path: Path) -> None:
        """OPB-REQ-F0503, F0602: enrichment結果のproduct・redmine_versionもYAMLへ書き戻す
        （2026-08-23追加、20-DESIGN-INTERNAL.md「内部設計（追加3）」）"""
        data = dict(VALID_PRIMARY)
        yml_path = write_yaml(tmp_path / "primary.yml", data)
        entries = load_all(tmp_path)
        entry = entries[0]

        write_back(
            entry,
            image="futuremine/redmine:7.0.0",
            target_image_tag="7.0.0",
            product="redmine",
            redmine_version="7.0.0",
        )

        with open(yml_path, encoding="utf-8") as f:
            written = yaml.safe_load(f)
        assert written["product"] == "redmine"
        assert written["redmine_version"] == "7.0.0"

    def test_write_back_preserves_comments_and_key_order(self, tmp_path: Path) -> None:
        """OPB-REQ-F0605（2026-08-23新設）: write_backは、利用者が記述したコメント（#行）と
        既存キーの並び順を保持すること。従来はyaml.safe_load/safe_dumpによる実装のため、
        書き戻しのたびにコメント・キー順序が失われていた（実機で発覚、design_log参照）"""
        yml_path = tmp_path / "primary.yml"
        yml_path.write_text(
            "# opbase レジストリ エントリ（サンプル）\n"
            "#\n"
            "# このコメントはenrichmentの書き戻し後も保持されること\n"
            "display_name: 本番Redmine\n"
            "host_id: redmine-host-1\n"
            "workspace_path: /opt/redmine-workspaces/primary\n"
            "url: https://primary.example.com\n"
            "auth_delegation: primary\n",
            encoding="utf-8",
        )
        entries = load_all(tmp_path)
        entry = entries[0]

        write_back(
            entry,
            image="futuremine/redmine:6.0.3",
            target_image_tag="6.0.3",
        )

        written_text = yml_path.read_text(encoding="utf-8")
        assert "# opbase レジストリ エントリ（サンプル）" in written_text
        assert "# このコメントはenrichmentの書き戻し後も保持されること" in written_text
        # 既存キーの並び順（display_name -> host_id -> workspace_path -> ...）が維持されていること
        assert written_text.index("display_name") < written_text.index("host_id")
        assert written_text.index("host_id") < written_text.index("workspace_path")


class TestResolveAuthUrl:
    def _entry(self, tmp_path: Path, *, url: str) -> object:
        data = dict(VALID_PRIMARY)
        data["url"] = url
        write_yaml(tmp_path / "primary.yml", data)
        return load_all(tmp_path)[0]

    def test_returns_entry_url_unchanged(self, tmp_path: Path) -> None:
        """OPB-REQ-F0301: entry.url（利用者から見たURL）をそのまま返す
        （2026-09-01、`locality`廃止に伴いhost.docker.internal書き換えを削除、
        `16-DESIGN-locality-removal.md`参照）"""
        entry = self._entry(tmp_path, url="https://remote.example.com/redmine")
        assert resolve_auth_url(entry) == "https://remote.example.com/redmine"


class TestCreateEntry:
    """インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）で新設。
    対応要件: OPB-REQ-F0702, F0706, F0707"""

    def test_create_entry_creates_new_yaml_file(self, tmp_path: Path) -> None:
        """OPB-REQ-F0707: targets_dir配下へ新規YAMLファイルを作成する。
        ファイル名はworkspace_pathの末尾ディレクトリ名から生成される"""
        entry = create_entry(
            tmp_path,
            display_name="新規Redmine",
            host_id="redmine-host-3",
            workspace_path="/opt/redmine-workspaces/redmine-foo",
            url="http://redmine-host-3.example.com/redmine-foo",
        )

        expected_path = tmp_path / "redmine-foo.yml"
        assert expected_path.exists()
        assert entry.file_path == expected_path

    def test_create_entry_writes_auth_delegation_as_empty_key(self, tmp_path: Path) -> None:
        """OPB-REQ-F0707: auth_delegationはキー省略・コメントアウトではなく、
        明示的な空値キー（auth_delegation:）として書き出される"""
        create_entry(
            tmp_path,
            display_name="新規Redmine",
            host_id="redmine-host-3",
            workspace_path="/opt/redmine-workspaces/redmine-foo",
            url="http://redmine-host-3.example.com/redmine-foo",
        )

        written_text = (tmp_path / "redmine-foo.yml").read_text(encoding="utf-8")
        assert "auth_delegation:" in written_text
        with open(tmp_path / "redmine-foo.yml", encoding="utf-8") as f:
            written = yaml.safe_load(f)
        assert "auth_delegation" in written
        assert written["auth_delegation"] is None
        # 2026-09-01: `locality`廃止に伴い新規作成YAMLへ書き出されないこと
        # （16-DESIGN-locality-removal.md参照）
        assert "locality" not in written

    def test_create_entry_persists_input_fields(self, tmp_path: Path) -> None:
        """OPB-REQ-F0702: display_name/host_id/workspace_path/url/descriptionが
        そのまま書き出される"""
        entry = create_entry(
            tmp_path,
            display_name="新規Redmine",
            host_id="redmine-host-3",
            workspace_path="/opt/redmine-workspaces/redmine-foo",
            url="http://redmine-host-3.example.com/redmine-foo",
            description="テスト用インスタンス",
        )

        assert entry.display_name == "新規Redmine"
        assert entry.host_id == "redmine-host-3"
        assert entry.workspace_path == "/opt/redmine-workspaces/redmine-foo"
        assert entry.url == "http://redmine-host-3.example.com/redmine-foo"
        assert entry.description == "テスト用インスタンス"

    def test_create_entry_leaves_enrichment_fields_none(self, tmp_path: Path) -> None:
        """OPB-REQ-F0702: image/target_image_tag/product/redmine_versionは作成時点では
        設定しない（既存のenrichment機構が後から自動的に補完するため、決め打ちしない）"""
        entry = create_entry(
            tmp_path,
            display_name="新規Redmine",
            host_id="redmine-host-3",
            workspace_path="/opt/redmine-workspaces/redmine-foo",
            url="http://redmine-host-3.example.com/redmine-foo",
        )

        assert entry.image is None
        assert entry.target_image_tag is None
        assert entry.product is None
        assert entry.redmine_version is None

    def test_create_entry_result_is_loadable_by_load_all(self, tmp_path: Path) -> None:
        """OPB-REQ-F0707: create_entry()が書き出したファイルはload_all()で
        そのまま読み込める（新規作成即座反映の前提となる往復整合性）"""
        create_entry(
            tmp_path,
            display_name="新規Redmine",
            host_id="redmine-host-3",
            workspace_path="/opt/redmine-workspaces/redmine-foo",
            url="http://redmine-host-3.example.com/redmine-foo",
        )

        entries = load_all(tmp_path)
        assert len(entries) == 1
        assert entries[0].host_id == "redmine-host-3"

    def test_create_entry_result_is_visible_via_shared_list_reference(
        self, tmp_path: Path
    ) -> None:
        """OPB-REQ-F0707: create_entry()が返すTargetEntryをentries.append()すると、
        同一リストを参照する別オブジェクトからも見える（entriesがRedmineAuthService・
        StateCacheService・GET /api/targetsへ同一オブジェクト参照として渡されている前提の
        検証。2026-08-29追加、セルフチェックで判明した記載漏れの解消）"""
        entries: list[TargetEntry] = []

        class FakeConsumer:
            """entriesを同一オブジェクト参照として受け取る別サービス相当のダブル"""

            def __init__(self, shared_entries: list[TargetEntry]) -> None:
                self._entries = shared_entries

            def host_ids(self) -> list[str | None]:
                return [e.host_id for e in self._entries]

        consumer = FakeConsumer(entries)
        assert consumer.host_ids() == []

        entry = create_entry(
            tmp_path,
            display_name="新規Redmine",
            host_id="redmine-host-3",
            workspace_path="/opt/redmine-workspaces/redmine-foo",
            url="http://redmine-host-3.example.com/redmine-foo",
        )
        entries.append(entry)

        assert consumer.host_ids() == ["redmine-host-3"]


class TestRemoveEntry:
    """インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）で新設。
    対応要件: OPB-REQ-F0706"""

    def test_remove_entry_deletes_file(self, tmp_path: Path) -> None:
        """OPB-REQ-F0706: entry.file_pathが指すファイルを削除する"""
        entry = create_entry(
            tmp_path,
            display_name="新規Redmine",
            host_id="redmine-host-3",
            workspace_path="/opt/redmine-workspaces/redmine-foo",
            url="http://redmine-host-3.example.com/redmine-foo",
        )
        assert entry.file_path.exists()

        remove_entry(entry)

        assert not entry.file_path.exists()

    def test_remove_entry_raises_when_file_path_is_none(self) -> None:
        """既存write_back()と同じ防御パターン: file_path未設定のエントリは削除できない"""
        from opbase.targets.registry import TargetEntry

        entry = TargetEntry(**VALID_PRIMARY)
        with pytest.raises(ValueError):
            remove_entry(entry)
