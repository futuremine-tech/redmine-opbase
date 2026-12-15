"""TargetRegistry: opbase-targets.d/ の読み込み・検証・enrichment結果の書き戻し
(20-DESIGN-INTERNAL.md「内部設計（追加）」節参照)

`opbase.config` と同じ「クラスを持たずモジュール自体を単位とする」スタイルを踏襲する。
`load_all` はYAMLの寛容なパースのみを行い、必須項目欠落時もここでは例外を送出しない。
必須項目の検証は `validate` に一本化する（責務分離）。登録が0件でも検証は通過する。
既存のYAMLに残った廃止済みのキー（`auth_delegation`・`locality`等）は、pydanticの既定の
動作により無視して読み込む。

`url`は利用者が自身のブラウザからそのRedmineへアクセスする際に使うURLをそのまま入力する
必須項目で、`resolve_url()`はそれをそのまま返す（RDCの`info --json`が返す`redmine_bind`は
Redmineホスト自身から見たbindアドレスで、opbaseコンテナから到達可能なアドレスへ機械的に
変換できないため）。

`write_back`はレジストリファイルの利用者記述コメント・キー順序を保持するため、`ruamel.yaml`の
round-tripモードを使用する（OPB-REQ-F0605。`load_all`は書き込みを行わないため`PyYAML`の
`safe_load`のままでよい）。

対応要件: OPB-REQ-F0002, OPB-REQ-F0005, OPB-REQ-F0602, OPB-REQ-F0605
"""
from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel
from ruamel.yaml import YAML

_write_back_yaml = YAML()
_write_back_yaml.preserve_quotes = True


class RegistryValidationError(ValueError):
    """レジストリ検証エラー（必須項目欠落）。OPB-REQ-F0005"""


class TargetEntry(BaseModel):
    """`opbase-targets.d/*.yml` 1ファイル分のエントリ。

    `url`は利用者が自身のブラウザからアクセスする際のURLをそのまま入力する必須項目
    （OPB-REQ-F0005）。`image`・`target_image_tag`はopbase-agentからの自動取得
    （enrichment）で補完される項目のため、登録時点ではNoneを許容する。file_pathは
    内部管理用（書き戻し先の絶対パス）。
    """

    display_name: str | None = None
    host_id: str | None = None
    description: str | None = None
    workspace_path: str | None = None
    url: str | None = None
    image: str | None = None
    target_image_tag: str | None = None
    product: str | None = None
    redmine_version: str | None = None
    file_path: Path | None = None


def load_all(dir_path: Path) -> list[TargetEntry]:
    """`dir_path` 配下の全YAMLファイルを読み込みパースする。必須項目の検証は行わない
    （validate()の責務、責務分離の設計判断）。"""
    entries: list[TargetEntry] = []
    for yml_path in sorted(Path(dir_path).glob("*.yml")):
        with open(yml_path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        entries.append(TargetEntry(**data, file_path=yml_path))
    return entries


def validate(entries: list[TargetEntry]) -> None:
    """OPB-REQ-F0005 を検証する。違反時は理由を明示した RegistryValidationError を
    送出する。登録0件は正常とする。"""
    for entry in entries:
        missing = [
            field_name
            for field_name, value in (
                ("display_name", entry.display_name),
                ("host_id", entry.host_id),
                ("workspace_path", entry.workspace_path),
                ("url", entry.url),
            )
            if value is None
        ]
        if missing:
            raise RegistryValidationError(
                f"{entry.file_path}: missing required field(s): {', '.join(missing)} "
                "(OPB-REQ-F0005)"
            )


def write_back(
    entry: TargetEntry,
    *,
    image: str,
    target_image_tag: str,
    product: str | None = None,
    redmine_version: str | None = None,
) -> None:
    """enrichment結果(image/target_image_tag/product/redmine_version)をYAMLファイルへ
    書き戻す（OPB-REQ-F0602）。`url`は利用者入力の必須項目のため、opbase側からは書き戻さない。
    他の項目（表示名等）はファイルの既存内容をそのまま保持する。`ruamel.yaml`の
    round-tripモードを使用し、利用者が記述したコメント・キー順序を保持する（OPB-REQ-F0605）。"""
    if entry.file_path is None:
        raise ValueError("entry.file_path is not set; cannot write back")

    with open(entry.file_path, encoding="utf-8") as f:
        data = _write_back_yaml.load(f)
    if data is None:
        data = {}

    data["image"] = image
    data["target_image_tag"] = target_image_tag
    data["product"] = product
    data["redmine_version"] = redmine_version

    with open(entry.file_path, "w", encoding="utf-8") as f:
        _write_back_yaml.dump(data, f)


def create_entry(
    targets_dir: Path,
    *,
    display_name: str,
    host_id: str,
    workspace_path: str,
    url: str,
    description: str | None = None,
) -> TargetEntry:
    """インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）で新設。
    `targets_dir`配下へ新規YAMLファイルを作成する。ファイル名は`workspace_path`の末尾
    ディレクトリ名から生成する。`image`/`target_image_tag`/`product`/`redmine_version`は
    作成時点では設定せず、既存のenrichment機構が後から自動的に補完する。

    対応要件: OPB-REQ-F0702, F0707
    """
    file_path = Path(targets_dir) / f"{Path(workspace_path).name}.yml"

    data: dict = {}
    data["display_name"] = display_name
    data["host_id"] = host_id
    data["description"] = description
    data["workspace_path"] = workspace_path
    data["url"] = url
    data["image"] = None
    data["target_image_tag"] = None
    data["product"] = None
    data["redmine_version"] = None

    with open(file_path, "w", encoding="utf-8") as f:
        _write_back_yaml.dump(data, f)

    return TargetEntry(
        display_name=display_name,
        host_id=host_id,
        description=description,
        workspace_path=workspace_path,
        url=url,
        file_path=file_path,
    )


def remove_entry(entry: TargetEntry) -> None:
    """インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）で新設。
    `entry.file_path`が指すファイルを削除する。OPB-REQ-F0706"""
    if entry.file_path is None:
        raise ValueError("entry.file_path is not set; cannot remove")
    entry.file_path.unlink()


def resolve_url(entry: TargetEntry) -> str | None:
    """`entry.url`（利用者が自身のブラウザから見た値）をそのまま返す。死活監視・
    ヘルスチェックの接続先に使う。opbaseコンテナはブラウザと同じ経路で外向きに到達できる
    ため変換は不要。"""
    return entry.url
