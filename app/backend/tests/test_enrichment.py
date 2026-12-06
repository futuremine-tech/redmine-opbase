"""EnrichmentService (opbase.targets.enrichment) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】

    async def enrich_one(
        entry: TargetEntry,
        agent_hub: AgentHub,
        info_result: AgentInfoResult | None = None,
    ) -> bool: ...

- `info_result` は既定 None（従来どおり内部で `agent_hub.request_info()` を呼ぶ）。
  StateCacheService が同一サイクル内で1エントリにつき1回だけ `request_info` を呼び、
  その結果を enrich_one へ渡して問い合わせの二重化を避けられるようにするための拡張
  （20-DESIGN-INTERNAL.md「同一サイクル内で対象ホストへの問い合わせが1回にまとまる」回帰要件、
  design_log 2026-08-19 03:15 を参照）。tests/test_state_cache.py 側で利用する。
- **URLは自動取得対象外**（実装時の訂正、design_log 2026-08-20エントリ参照）。RDCの
  `redmine_bind`はRedmineホスト自身から見たbindアドレス（多くの場合`127.0.0.1`バインド）で
  あり、opbaseコンテナから機械的に到達可能なアドレスへ変換する手段が無いことが実機確認で
  判明したため、`url`は利用者が入力する必須項目へ変更した（registry.pyのモジュール
  docstring参照）。本サービスの対象は`image`・`target_image_tag`・`product`・
  `redmine_version`の4フィールド（20-DESIGN-INTERNAL.md「内部設計（追加3）」）。
- 成功時、`entry.image` / `entry.target_image_tag` / `entry.product` / `entry.redmine_version`
  をその場でミューテートする（TargetEntryは非frozenのpydanticモデルとする）。
  StateCacheServiceが同一プロセス内で保持するエントリ一覧に、書き戻し結果を次サイクルまで
  待たず即時反映するため。
- **べき等性のゲートは「4フィールドすべてが取得済みか」（`_is_fully_enriched`）**
  （2026-08-23の実装時の訂正・design_log参照。従来は`entry.image is not None`のみで
  判定しており、productフィールド追加時に既存enrichment済みエントリへ反映されない不具合が
  あった。1件でもNoneのフィールドがあれば「取得未完了」とみなし、agentへ問い合わせて
  4フィールドすべてを最新のRDC情報で書き戻す）。

対応要件: OPB-REQ-F0602
"""
from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest

from opbase.targets.agent_hub import AgentInfoResult
from opbase.targets.enrichment import enrich_one
from opbase.targets.registry import TargetEntry


def make_entry(
    image: str | None,
    product: str | None = None,
    target_image_tag: str | None = None,
    redmine_version: str | None = None,
) -> TargetEntry:
    return TargetEntry(
        display_name="検証用Redmine",
        host_id="redmine-host-3",
        description=None,
        workspace_path="/opt/redmine-workspaces/extra",
        url="https://extra.example.com",
        image=image,
        target_image_tag=target_image_tag,
        product=product,
        redmine_version=redmine_version,
        auth_delegation=None,
        file_path=None,
    )


async def test_enrich_one_success_writes_back_and_returns_true(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0602: agent接続済みでinfo取得成功時、image/target_image_tagを書き戻しTrueを返す。
    2026-09-02修正: RDC側のinfo --jsonキー名変更（target_image_tag→base_image_tag）に追従し、
    読み取り元キーはbase_image_tagだが、opbase自身の内部フィールド名target_image_tagは
    変更しない（design_log参照）。"""
    entry = make_entry(image=None)
    agent_hub = Mock()
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )
    write_back_mock = Mock()
    monkeypatch.setattr("opbase.targets.enrichment.registry.write_back", write_back_mock)

    result = await enrich_one(entry, agent_hub)

    assert result is True
    agent_hub.request_info.assert_awaited_once_with(entry.host_id, entry.workspace_path)
    assert write_back_mock.call_count == 1
    _, kwargs = write_back_mock.call_args
    assert kwargs["image"] == rdc_info_result["image"]
    assert kwargs["target_image_tag"] == rdc_info_result["base_image_tag"]
    assert kwargs["product"] == rdc_info_result["product"]
    assert kwargs["redmine_version"] == rdc_info_result["redmine_version"]
    assert "url" not in kwargs
    # 同一プロセス内で即時反映されること
    assert entry.image == rdc_info_result["image"]
    assert entry.target_image_tag == rdc_info_result["base_image_tag"]
    assert entry.product == rdc_info_result["product"]
    assert entry.redmine_version == rdc_info_result["redmine_version"]


async def test_enrich_one_skips_when_fully_enriched(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0602: image・target_image_tag・product・redmine_versionの4フィールドすべてが
    既に設定済みのエントリは、agentへ問い合わせずスキップする（べき等）"""
    entry = make_entry(
        image="futuremine/redmine:6.0.3",
        target_image_tag="6.0.3",
        product="redmine",
        redmine_version="6.0.3",
    )
    agent_hub = Mock()
    agent_hub.request_info = AsyncMock()
    write_back_mock = Mock()
    monkeypatch.setattr("opbase.targets.enrichment.registry.write_back", write_back_mock)

    result = await enrich_one(entry, agent_hub)

    assert result is True
    assert agent_hub.request_info.await_count == 0
    assert write_back_mock.call_count == 0


async def test_enrich_one_backfills_missing_field_for_partially_enriched_entry(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """回帰テスト（2026-08-23）: image・target_image_tagは既に設定済みだが、productと
    redmine_versionが未設定（productフィールド追加前にenrichmentされた既存エントリを想定）の
    場合でも、agentへ問い合わせて不足しているフィールドを補完する。従来は`entry.image`のみで
    判定していたため、このケースは永久にバックフィルされない不具合だった（実機で発覚、
    design_log参照）"""
    entry = make_entry(
        image="futuremine/redmine:6.0.3",
        target_image_tag="6.0.3",
        product=None,
        redmine_version=None,
    )
    agent_hub = Mock()
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )
    write_back_mock = Mock()
    monkeypatch.setattr("opbase.targets.enrichment.registry.write_back", write_back_mock)

    result = await enrich_one(entry, agent_hub)

    assert result is True
    agent_hub.request_info.assert_awaited_once_with(entry.host_id, entry.workspace_path)
    assert write_back_mock.call_count == 1
    assert entry.product == rdc_info_result["product"]
    assert entry.redmine_version == rdc_info_result["redmine_version"]


async def test_enrich_one_returns_false_when_agent_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0602: agent未接続の場合、書き戻しを行わずFalseを返す"""
    entry = make_entry(image=None)
    agent_hub = Mock()
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=False, error="not_connected")
    )
    write_back_mock = Mock()
    monkeypatch.setattr("opbase.targets.enrichment.registry.write_back", write_back_mock)

    result = await enrich_one(entry, agent_hub)

    assert result is False
    assert write_back_mock.call_count == 0
    assert entry.image is None


async def test_enrich_one_uses_precomputed_info_result_without_extra_query(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """StateCacheServiceとの二重問い合わせ回避連携: info_resultを渡した場合は
    request_infoを呼ばずそれを利用する"""
    entry = make_entry(image=None)
    agent_hub = Mock()
    agent_hub.request_info = AsyncMock()
    write_back_mock = Mock()
    monkeypatch.setattr("opbase.targets.enrichment.registry.write_back", write_back_mock)

    precomputed = AgentInfoResult(ok=True, data=rdc_info_result)
    result = await enrich_one(entry, agent_hub, info_result=precomputed)

    assert result is True
    assert agent_hub.request_info.await_count == 0
    assert write_back_mock.call_count == 1


async def test_enrich_one_writes_back_product_alongside_image_and_tag(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """20-DESIGN-INTERNAL.md 内部設計（追加2）: RDCのinfo --jsonが返すproductフィールド
    （"redmine"/"redmica"、ロゴ表示に使う）も、image/target_image_tagと同時に取得・書き戻される
    （OPB-REQ-F0602）"""
    entry = make_entry(image=None)
    assert entry.product is None
    agent_hub = Mock()
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )
    write_back_mock = Mock()
    monkeypatch.setattr("opbase.targets.enrichment.registry.write_back", write_back_mock)

    result = await enrich_one(entry, agent_hub)

    assert result is True
    _, kwargs = write_back_mock.call_args
    assert kwargs["product"] == rdc_info_result["product"] == "redmine"
    assert entry.product == "redmine"


async def test_enrich_one_writes_back_redmine_version_alongside_other_fields(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """20-DESIGN-INTERNAL.md 内部設計（追加3）: RDCのinfo --jsonが返すredmine_versionフィールド
    （実イメージから検出した実バージョン、バージョン列表示に使う）も、image/target_image_tagと
    同時に取得・書き戻される（OPB-REQ-F0503, F0602）"""
    entry = make_entry(image=None)
    assert entry.redmine_version is None
    agent_hub = Mock()
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )
    write_back_mock = Mock()
    monkeypatch.setattr("opbase.targets.enrichment.registry.write_back", write_back_mock)

    result = await enrich_one(entry, agent_hub)

    assert result is True
    _, kwargs = write_back_mock.call_args
    assert kwargs["redmine_version"] == rdc_info_result["redmine_version"]
    assert entry.redmine_version == rdc_info_result["redmine_version"]
