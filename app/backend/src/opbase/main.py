"""AppFactory: FastAPI app構築、サブパスMount、ルーター登録 (20-DESIGN-INTERNAL.md参照)

grafana_base_url / state_path / targets_dir は opbase.cnf 由来の Settings とは別に、
依存性注入(DI)で明示的な引数として受け取る。既定値は本番のdocker-compose内部値。テストは
これらの引数を差し替えることで、実grafanaコンテナ・実named volume・実opbase-targets.d/に
依存せず結合テストできる（20-DESIGN-INTERNAL.md「設計判断」参照）。

`targets_dir` 配下のレジストリは起動時に読み込み・検証する（必須項目欠落は例外送出、
OPB-REQ-F0005。登録0件でも起動できる）。URLが未確定のエントリがあっても、それを
理由にapp自体の起動を失敗させることはない。`StateCacheService`は
FastAPIのlifespan（起動時）にバックグラウンドタスクとして開始し、URL未確定エントリの
enrichmentリトライと稼働状態キャッシュ更新を無期限に継続する
（20-DESIGN-INTERNAL.md「決定事項（追加分）」参照）。

ログイン判定は`auth_socket_path`（既定はホストからバインドマウントしたUDS）上の認証
コンポーネントへ委譲し、その疎通もlifespanで定期確認する（1I-DESIGN-pam-authentication.md）。

対応要件: OPB-REQ-F0005, OPB-REQ-F0308, OPB-REQ-F0633, OPB-REQ-F0103, OPB-REQ-F0104, OPB-REQ-F0503, OPB-REQ-F0601, OPB-REQ-F0602
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from opbase.auth.routes import create_router as create_auth_router
from opbase.auth.health_monitor import AuthHealthMonitor
from opbase.auth.service import AuthService
from opbase.auth.session import SessionStore
from opbase.config import Settings
from opbase.events import grafana_dashboard, retention
from opbase.events import routes as events_routes
from opbase.events import store as events_store
from opbase.events.auth_anomaly import LoginFailureTracker
from opbase.events.ignore_patterns import IgnorePatternStore
from opbase.provision.state import ProvisionStateStore
from opbase.proxy.grafana_proxy import create_router as create_grafana_proxy_router
from opbase.static import mount_static_assets, serve_index
from opbase.targets.agent_hub import AgentHub
from opbase.targets.agent_routes import create_router as create_agent_router
from opbase.targets.api_routes import create_router as create_targets_router
from opbase.targets.host_metrics_cache import HostMetricsCache
from opbase.targets.host_metrics_routes import create_router as create_host_metrics_router
from opbase.targets.instance_operation_routes import create_router as create_instance_operation_router
from opbase.targets.instance_operation_service import InstanceOperationService
from opbase.targets.job_slot import JobSlot
from opbase.targets.operations_routes import create_router as create_operations_router
from opbase.targets.plugin_reflect_routes import create_router as create_plugin_reflect_router
from opbase.targets.plugin_reflect_service import PluginReflectService
from opbase.targets.plugin_reservation_store import PluginReservationStore
from opbase.targets.provisioning_routes import create_router as create_provisioning_router
from opbase.targets.provisioning_service import ProvisioningService
from opbase.targets.registry import load_all, validate
from opbase.targets.state_cache import StateCacheService

logger = logging.getLogger(__name__)

DEFAULT_GRAFANA_BASE_URL = "http://grafana:3000"
DEFAULT_STATE_PATH = "/var/lib/opbase/state/grafana-provision.json"
DEFAULT_TARGETS_DIR = "/opbase-targets.d"
DEFAULT_PROMETHEUS_BASE_URL = "http://prometheus:9090"
# インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）で追加。
# docker-compose.ymlの`./opbase-image-catalog:/opbase-image-catalog:ro`マウントに対応する
# コンテナ内パス（`DEFAULT_TARGETS_DIR`と同じ命名・既定値パターン）。
DEFAULT_CATALOG_DIR = "/opbase-image-catalog"
# 運用イベント監視機能（20-DESIGN-INTERNAL.md「内部設計（追加5）」）拡張分。
# events.dbは既存opbase-stateボリューム（state_path=grafana-provision.jsonと同じ配置）を再利用する。
DEFAULT_EVENTS_DB_PATH = "/var/lib/opbase/state/events.db"
DEFAULT_IGNORE_PATTERNS_PATH = "/opbase-event-ignore-patterns.yml"
# テンプレート（git管理）・生成物（host-metrics.json）はいずれも同じ書き込み可能bind mount
# （docker-compose.ymlの`./grafana/dashboards:/opbase-grafana-dashboards`）配下に置かれる
# （14-DESIGN-event-monitoring.md「Grafanaダッシュボード」節参照。Dockerfileのビルド
# コンテキストは`./app`のみでリポジトリ直下の`grafana/`を含まないため、bind mount経由での
# テンプレート参照が必要）。
DEFAULT_GRAFANA_DASHBOARD_TEMPLATE_PATH = "/opbase-grafana-dashboards/host-metrics.json.template"
DEFAULT_GRAFANA_DASHBOARD_OUTPUT_PATH = "/opbase-grafana-dashboards/host-metrics.json"
# 認証コンポーネント（opbase-auth）の待ち受けソケット（1I-DESIGN-pam-authentication.md参照）
DEFAULT_AUTH_SOCKET_PATH = "/run/opbase-auth/auth.sock"


def create_inner_app(
    settings: Settings,
    grafana_base_url: str = DEFAULT_GRAFANA_BASE_URL,
    state_path: str = DEFAULT_STATE_PATH,
    targets_dir: str = DEFAULT_TARGETS_DIR,
    prometheus_base_url: str = DEFAULT_PROMETHEUS_BASE_URL,
    events_db_path: str = DEFAULT_EVENTS_DB_PATH,
    ignore_patterns_path: str = DEFAULT_IGNORE_PATTERNS_PATH,
    grafana_dashboard_template_path: str = DEFAULT_GRAFANA_DASHBOARD_TEMPLATE_PATH,
    grafana_dashboard_output_path: str = DEFAULT_GRAFANA_DASHBOARD_OUTPUT_PATH,
    catalog_dir: str = DEFAULT_CATALOG_DIR,
    auth_socket_path: str = DEFAULT_AUTH_SOCKET_PATH,
) -> FastAPI:
    entries = load_all(Path(targets_dir))
    validate(entries)

    session_store = SessionStore()
    state_store = ProvisionStateStore(state_path)
    agent_hub = AgentHub()
    host_metrics_cache = HostMetricsCache()

    # 運用イベント監視機能: events.dbの初期化・denylistの読み込み・Grafanaダッシュボードの
    # 生成はいずれもI/Oを伴うため、ボリューム未マウント等の環境（テスト環境含む）でも
    # アプリ自体の起動を妨げないよう例外を捕捉しログ出力のみに留める（既存の
    # StateCacheService.run_forever等と同じ「appプロセスは動作し続ける」資力方針を踏襲）。
    try:
        events_store.init_db(events_db_path)
    except Exception:  # noqa: BLE001 - events.db初期化失敗はログのみに留めapp起動は継続する
        logger.exception("events.store: failed to initialize events.db at %s", events_db_path)

    ignore_pattern_store = IgnorePatternStore()
    try:
        ignore_pattern_store.load(ignore_patterns_path)
    except Exception:  # noqa: BLE001 - denylist読み込み失敗はログのみに留めapp起動は継続する
        logger.exception("events.ignore_patterns: failed to load %s", ignore_patterns_path)

    try:
        grafana_dashboard.render(
            grafana_dashboard_template_path, grafana_dashboard_output_path, settings.thresholds
        )
    except Exception:  # noqa: BLE001 - ダッシュボード生成失敗はログのみに留めapp起動は継続する
        logger.exception(
            "events.grafana_dashboard: failed to render %s", grafana_dashboard_output_path
        )

    # OPB-REQ-F0519: opbase自身のログイン失敗を検知するLoginFailureTrackerを配線する。
    login_failure_tracker = LoginFailureTracker(
        threshold=settings.thresholds.login_failure_threshold,
        window_seconds=settings.thresholds.login_failure_window_seconds,
    )
    # ログイン判定はホスト側の認証コンポーネント（opbase-auth）へ委譲する
    # （1I-DESIGN-pam-authentication.md 5.11節、OPB-REQ-F0308）
    auth_service = AuthService(
        auth_socket_path,
        session_store,
        login_failure_tracker=login_failure_tracker,
        events_store=events_store,
        notifier_settings=settings.smtp,
    )
    auth_health_monitor = AuthHealthMonitor(auth_socket_path, events_store)  # OPB-REQ-F0633
    state_cache = StateCacheService(
        entries,
        agent_hub,
        prometheus_base_url=prometheus_base_url,
        host_metrics_cache=host_metrics_cache,
        events_store=events_store,
        ignore_pattern_store=ignore_pattern_store,
        monitored_processes=settings.monitored_processes,
        thresholds=settings.thresholds,
        notifier_settings=settings.smtp,
    )
    # 新規作成とプラグインの反映が共有する「システム全体で同時に1件まで」のジョブスロット
    # （1G-DESIGN-plugin-management.md 5.1節）
    job_slot = JobSlot()
    provisioning_service = ProvisioningService(
        agent_hub, entries, Path(targets_dir), host_metrics_cache, job_slot=job_slot
    )
    instance_operation_service = InstanceOperationService()
    plugin_reservations = PluginReservationStore()
    plugin_reflect_service = PluginReflectService(
        agent_hub,
        entries,
        state_cache,
        host_metrics_cache,
        job_slot,
        instance_operation_service,
        plugin_reservations,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # 起動直後の最初のサイクルから即座にenrichmentを試みる（run_forever内で
        # run_cycle_once -> sleepの順で回るため、初回はローカルagent向けの短い猶予として
        # 機能する）。以後appプロセスが動作している限り無期限に継続する（OPB-REQ-F0602）。
        task = asyncio.create_task(state_cache.run_forever())
        # 運用イベント監視機能（OPB-REQ-F0007）: イベント保持期間クリーンアップを
        # 起動時1回＋以後24時間ごとに実行する。
        retention_task = asyncio.create_task(
            retention.run_forever(settings.event_retention_days, events_store)
        )
        auth_health_task = asyncio.create_task(auth_health_monitor.run_forever())
        try:
            yield
        finally:
            task.cancel()
            retention_task.cancel()
            auth_health_task.cancel()

    app = FastAPI(lifespan=lifespan)

    app.include_router(create_auth_router(auth_service, session_store))
    app.include_router(
        create_grafana_proxy_router(
            session_store, state_store, grafana_base_url, settings.relative_url_root
        )
    )
    app.include_router(create_agent_router(agent_hub, settings.agent_shared_secret))
    app.include_router(create_targets_router(session_store, state_cache, entries, agent_hub))
    app.include_router(create_host_metrics_router(host_metrics_cache))
    app.include_router(events_routes.create_router(session_store))
    app.include_router(
        create_provisioning_router(session_store, provisioning_service, Path(catalog_dir))
    )
    app.include_router(
        create_operations_router(session_store, provisioning_service, plugin_reflect_service)
    )
    app.include_router(
        create_instance_operation_router(
            session_store, entries, agent_hub, state_cache, instance_operation_service
        )
    )
    app.include_router(
        create_plugin_reflect_router(
            session_store, entries, state_cache, plugin_reservations, plugin_reflect_service
        )
    )

    mount_static_assets(app)

    @app.get("/{full_path:path}")
    async def index(full_path: str):  # noqa: ARG001
        return serve_index(settings.relative_url_root, settings.app_title)

    # OPBASE_RELATIVE_URL_ROOT設定時にcreate_app()がouter_appへも同じルータを登録できる
    # よう、host_metrics_cacheをapp.stateへ保持しておく（実機確認で判明、design_log
    # 2026-08-23エントリ参照）。
    app.state.host_metrics_cache = host_metrics_cache

    return app


def create_app(
    settings: Settings,
    grafana_base_url: str = DEFAULT_GRAFANA_BASE_URL,
    state_path: str = DEFAULT_STATE_PATH,
    targets_dir: str = DEFAULT_TARGETS_DIR,
    prometheus_base_url: str = DEFAULT_PROMETHEUS_BASE_URL,
    catalog_dir: str = DEFAULT_CATALOG_DIR,
    auth_socket_path: str = DEFAULT_AUTH_SOCKET_PATH,
) -> FastAPI:
    inner_app = create_inner_app(
        settings,
        grafana_base_url,
        state_path,
        targets_dir,
        prometheus_base_url,
        catalog_dir=catalog_dir,
        auth_socket_path=auth_socket_path,
    )
    if settings.relative_url_root:
        # StarletteのMountはASGIの"lifespan"プロトコルをサブアプリへ伝播しない
        # （uvicornは最上位のASGIアプリにしかlifespan startup/shutdownを送らない）。
        # inner_appのlifespan（state_cache.run_forever()の起動）を放置すると、
        # OPBASE_RELATIVE_URL_ROOT設定時にenrichment・稼働状態更新が永久に動かなくなる
        # （実機確認で判明、design_log参照）。inner_appに設定済みの
        # lifespan_contextをouter_appへもそのまま渡すことで、どちらが最上位アプリとして
        # ASGIサーバから呼ばれても同じ起動処理が実行されるようにする。
        outer_app = FastAPI(lifespan=inner_app.router.lifespan_context)
        outer_app.mount(settings.relative_url_root, inner_app)
        # /internal/host-metrics はPrometheusがdockerネットワーク内部から固定パス
        # （app:8080/internal/host-metrics）へscrapeする想定のendpointであり、ブラウザ向け
        # 公開パス規約（OPBASE_RELATIVE_URL_ROOT）の対象外とする。Mountされたinner_app配下
        # だけに存在すると、サブパス設定時にPrometheusのscrapeが常に404になる
        # （実機確認で判明したバグ、design_log 2026-08-23エントリ参照）。
        outer_app.include_router(create_host_metrics_router(inner_app.state.host_metrics_cache))
        return outer_app
    return inner_app
