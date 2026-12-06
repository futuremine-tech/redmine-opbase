"""EnrichmentService: 1エントリ分のイメージ情報取得＋TargetRegistryへの書き戻し
(20-DESIGN-INTERNAL.md参照)

state_cache の継続ループから呼び出される。

`url`は利用者が入力する必須項目へ変更したため（実装時の訂正、registry.pyのモジュール
docstring参照）、本サービスがenrichmentの対象とするのは`image`・`target_image_tag`・
`product`・`redmine_version`（20-DESIGN-INTERNAL.md「内部設計（追加3）」節で追加）の
4項目である。

完了判定は`_is_fully_enriched`（4項目すべてが取得済みか）で行う（2026-08-23の実装時の
訂正・design_log参照）。従来は`entry.image is not None`のみで判定しており、productフィールド
追加時に既存enrichment済みエントリへ反映されない不具合があった。1件でもNoneのフィールドが
あれば「取得未完了」とみなし、agentへ問い合わせて4項目すべてを最新のRDC情報で書き戻す。

対応要件: OPB-REQ-F0503, OPB-REQ-F0602
"""
from __future__ import annotations

from opbase.targets import registry
from opbase.targets.agent_hub import AgentHub, AgentInfoResult
from opbase.targets.registry import TargetEntry


def _is_fully_enriched(entry: TargetEntry) -> bool:
    """image/target_image_tag/product/redmine_versionの4フィールドすべてが取得済みか
    どうかを判定する。1件でもNoneなら未完了として扱う。"""
    return all(
        v is not None
        for v in (entry.image, entry.target_image_tag, entry.product, entry.redmine_version)
    )


async def enrich_one(
    entry: TargetEntry,
    agent_hub: AgentHub,
    info_result: AgentInfoResult | None = None,
) -> bool:
    """4フィールドすべてが既に設定済みならagentへ問い合わせず`True`を返す（べき等）。
    未完了なら `agent_hub.request_info` を呼び（`info_result` が既に渡されていればそれを
    使い、同一サイクル内での二重問い合わせを避ける）、成功時は `registry.write_back` を
    呼んで `True` を返す。失敗時（未接続・タイムアウト・agent側エラー）は書き戻しを行わず
    `False` を返す。"""
    if _is_fully_enriched(entry):
        return True

    if info_result is None:
        info_result = await agent_hub.request_info(entry.host_id, entry.workspace_path)

    if not info_result.ok or info_result.data is None:
        return False

    data = info_result.data
    image = data.get("image")
    # RDC本体のinfo --jsonキー名変更（2026-09-02、target_image_tag→base_image_tag）に追従。
    # opbase自身の内部フィールド名・レジストリYAMLのキー名target_image_tagは変更しない
    # （design_log参照）。
    target_image_tag = data.get("base_image_tag")
    product = data.get("product")
    redmine_version = data.get("redmine_version")

    registry.write_back(
        entry,
        image=image,
        target_image_tag=target_image_tag,
        product=product,
        redmine_version=redmine_version,
    )

    # StateCacheServiceが同一プロセス内で保持するエントリ一覧へ、書き戻し結果を
    # 次サイクルまで待たず即時反映する（TargetEntryは非frozenのpydanticモデル）。
    entry.image = image
    entry.target_image_tag = target_image_tag
    entry.product = product
    entry.redmine_version = redmine_version
    return True
