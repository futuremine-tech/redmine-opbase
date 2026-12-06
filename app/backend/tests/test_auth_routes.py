"""結合テスト: POST /api/auth/login 〜 GET /api/auth/me 〜 POST /api/auth/logout

アプリ全体（create_app）をFastAPI TestClientで駆動し、Redmineへの通信はrespxでモックする。

【インターフェース前提（STEP4実装者はレビューのこと）】
`opbase.main.create_app` / `create_inner_app` は、レジストリ移行に伴い、既存の
`grafana_base_url` / `state_path` と同じDIスタイルで新規引数 `targets_dir: str` を追加する
（既定値 `DEFAULT_TARGETS_DIR`、本番は`opbase-targets.d/`のbind mount先を指す）。内部で
`opbase.targets.registry.load_all(Path(targets_dir))` + `validate(...)` を実行し、
`RedmineAuthService` へ渡す（20-DESIGN-INTERNAL.mdの追加設計にはAppFactory自体の変更は
明記されていないため、既存の `grafana_base_url`/`state_path` DIパターンを踏襲した拡張として
本ファイルが仮定する。人間レビュー時に妥当性を確認すること）。

対応要件: OPB-REQ-F0301, OPB-REQ-F0302, OPB-REQ-F0303, OPB-REQ-F0305, OPB-REQ-F0306
"""
from __future__ import annotations

from pathlib import Path

import httpx
import respx
import yaml
from fastapi.testclient import TestClient

from opbase.config import Settings
from opbase.events import store as events_store
from opbase.events.thresholds import Thresholds
from opbase.main import create_app

PRIMARY_URL = "https://primary.example.com"
FALLBACK_URL = "https://fallback.example.com"


def write_targets_dir(
    tmp_path: Path, *, primary_url: str | None, fallback_url: str | None = None
) -> Path:
    targets_dir = tmp_path / "opbase-targets.d"
    targets_dir.mkdir()
    with open(targets_dir / "primary.yml", "w", encoding="utf-8") as f:
        yaml.safe_dump(
            {
                "display_name": "本番Redmine",
                "host_id": "redmine-host-1",
                "workspace_path": "/opt/redmine-workspaces/primary",
                "url": primary_url,
                "auth_delegation": "primary",
            },
            f,
        )
    if fallback_url is not None:
        with open(targets_dir / "fallback.yml", "w", encoding="utf-8") as f:
            yaml.safe_dump(
                {
                    "display_name": "予備Redmine",
                    "host_id": "redmine-host-2",
                    "workspace_path": "/opt/redmine-workspaces/fallback",
                    "url": fallback_url,
                    "auth_delegation": "fallback",
                },
                f,
            )
    return targets_dir


def make_client(tmp_path: Path, fallback_url: str | None = None) -> TestClient:
    settings = Settings(relative_url_root=None, agent_shared_secret="s3cr3t")
    targets_dir = write_targets_dir(tmp_path, primary_url=PRIMARY_URL, fallback_url=fallback_url)
    return TestClient(create_app(settings, targets_dir=str(targets_dir)))


@respx.mock
def test_login_success_with_admin_then_me_succeeds(
    tmp_path: Path, redmine_admin_response: dict
) -> None:
    """OPB-REQ-F0301, F0302: 正しい資格情報＋is_admin=trueで200とセッションcookieを返し、
    /api/auth/meが成功する"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    client = make_client(tmp_path)
    # OPB-REQ-F0523（2026-09-04追加）: ログイン成功時にauthイベントを記録するようになった
    # ため、events.dbを明示的に初期化する（test_repeated_login_failures_record_auth_event
    # と同じ理由。create_app()は本番既定パスのままevents_store.init_db()を呼び、テスト環境
    # では書き込めず失敗して黙って未初期化のままになるため）。
    events_store.init_db(str(tmp_path / "events.db"))
    login_response = client.post(
        "/api/auth/login", json={"username": "admin_user", "password": "password"}
    )
    assert login_response.status_code == 200
    # OPB-REQ-F0307（2026-09-04追加、19-DESIGN-header-and-auth-events.md参照）: 委譲先
    # インスタンスの表示名（write_targets_dirで登録した"本番Redmine"）がauthed_byに入る
    assert login_response.json().get("authed_by") == "本番Redmine"
    me_response = client.get("/api/auth/me")
    assert me_response.status_code == 200
    assert me_response.json().get("authed_by") == "本番Redmine"


@respx.mock
def test_login_rejected_when_not_admin(tmp_path: Path, redmine_non_admin_response: dict) -> None:
    """OPB-REQ-F0302: is_admin=falseの資格情報でログインが拒否される（資格情報自体は正しくても）"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_non_admin_response)
    )
    client = make_client(tmp_path)
    response = client.post(
        "/api/auth/login", json={"username": "normal_user", "password": "password"}
    )
    assert response.status_code == 401


@respx.mock
def test_login_falls_back_to_fallback_when_primary_unreachable(
    tmp_path: Path, redmine_admin_response: dict
) -> None:
    """OPB-REQ-F0301: primary疎通不可＋fallback登録ありでログインが成立する"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(side_effect=httpx.ConnectError("refused"))
    respx.get(f"{FALLBACK_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    client = make_client(tmp_path, fallback_url=FALLBACK_URL)
    events_store.init_db(str(tmp_path / "events.db"))  # OPB-REQ-F0523、上記コメント参照
    response = client.post(
        "/api/auth/login", json={"username": "admin_user", "password": "password"}
    )
    assert response.status_code == 200


@respx.mock
def test_login_fails_when_primary_unreachable_and_no_fallback_configured(tmp_path: Path) -> None:
    """OPB-REQ-F0301: primary疎通不可＋fallback未登録でログインが失敗する"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(side_effect=httpx.ConnectError("refused"))
    client = make_client(tmp_path, fallback_url=None)
    response = client.post(
        "/api/auth/login", json={"username": "admin_user", "password": "password"}
    )
    assert response.status_code >= 400
    assert response.json().get("error") == "AUTH_UNREACHABLE"


@respx.mock
def test_login_fails_with_auth_unreachable_when_both_down(tmp_path: Path) -> None:
    """OPB-REQ-F0306: primary・fallback疎通不可で、タイムアウト内にAUTH_UNREACHABLE
    （資格情報誤りとは異なるメッセージ）を返す"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(side_effect=httpx.ConnectError("refused"))
    respx.get(f"{FALLBACK_URL}/users/current.json").mock(side_effect=httpx.ConnectError("refused"))
    client = make_client(tmp_path, fallback_url=FALLBACK_URL)
    response = client.post(
        "/api/auth/login", json={"username": "admin_user", "password": "password"}
    )
    assert response.json().get("error") == "AUTH_UNREACHABLE"


@respx.mock
def test_logout_revokes_session(tmp_path: Path, redmine_admin_response: dict) -> None:
    """OPB-REQ-F0305: ログアウト後、同一セッションcookieでの/api/auth/meが401を返す"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    client = make_client(tmp_path)
    events_store.init_db(str(tmp_path / "events.db"))  # OPB-REQ-F0523、上部コメント参照
    client.post("/api/auth/login", json={"username": "admin_user", "password": "password"})
    logout_response = client.post("/api/auth/logout")
    assert logout_response.status_code == 200
    me_response = client.get("/api/auth/me")
    assert me_response.status_code == 401


@respx.mock
async def test_repeated_login_failures_record_auth_event(tmp_path: Path) -> None:
    """OPB-REQ-F0519: 実機確認で判明した回帰テスト（2026-08-26）: `create_inner_app`が
    `RedmineAuthService`へ`LoginFailureTracker`を配線していなかったため、しきい値回数
    連続でログインに失敗してもauthイベントが一切記録されていなかった。既定の
    login_failure_threshold（5回）ぶん失敗させ、`auth`イベントが記録されることを確認する。"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(return_value=httpx.Response(401))
    client = make_client(tmp_path)
    # create_app()はevents_db_pathを本番既定パスのまま呼ぶため（DIパラメータが無い）、
    # クライアント生成後にテスト用の一時DBへ明示的に向け直す（test_integration.pyの
    # autouseフィクスチャと同じ手法）。
    events_store.init_db(str(tmp_path / "events.db"))

    threshold = Thresholds().login_failure_threshold
    for _ in range(threshold):
        response = client.post(
            "/api/auth/login", json={"username": "admin_user", "password": "wrong-password"}
        )
        assert response.status_code == 401

    events = await events_store.query_events(None, None, "auth", None)
    assert len(events) >= 1


# ---- ヘッダ領域の認証情報表示・アプリケーションタイトル設定・認証警告イベント拡張
# （19-DESIGN-header-and-auth-events.md参照）拡張分 ----
#
# 対応要件: OPB-REQ-F0409, F0523


@respx.mock
async def test_login_success_records_info_auth_event(
    tmp_path: Path, redmine_admin_response: dict
) -> None:
    """OPB-REQ-F0523: ログイン成功時、認証警告種別・info重要度のイベントが記録される"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    client = make_client(tmp_path)
    events_store.init_db(str(tmp_path / "events.db"))

    response = client.post(
        "/api/auth/login", json={"username": "admin_user", "password": "password"}
    )
    assert response.status_code == 200

    events = await events_store.query_events(None, None, "auth", None)
    assert any(e.severity == "info" for e in events)


@respx.mock
async def test_logout_records_info_auth_event(
    tmp_path: Path, redmine_admin_response: dict
) -> None:
    """OPB-REQ-F0523: ログアウト時、認証警告種別・info重要度のイベントが記録される"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    client = make_client(tmp_path)
    events_store.init_db(str(tmp_path / "events.db"))
    client.post("/api/auth/login", json={"username": "admin_user", "password": "password"})

    logout_response = client.post("/api/auth/logout")

    assert logout_response.status_code == 200
    events = await events_store.query_events(None, None, "auth", None)
    info_events = [e for e in events if e.severity == "info"]
    # ログイン成功・ログアウトの両方でinfoイベントが記録される（合計2件以上）
    assert len(info_events) >= 2


@respx.mock
async def test_session_expired_endpoint_records_warning_without_login(
    tmp_path: Path,
) -> None:
    """OPB-REQ-F0409: POST /api/auth/session-expiredはログイン不要で204を返し、
    認証警告種別・warning重要度のイベントを記録する"""
    client = make_client(tmp_path)
    events_store.init_db(str(tmp_path / "events.db"))
    client.cookies.set("opbase_session", "stale-cookie-value-not-a-real-session")

    response = client.post("/api/auth/session-expired")

    assert response.status_code == 204
    events = await events_store.query_events(None, None, "auth", None)
    assert any(e.severity == "warning" for e in events)


def test_session_expired_endpoint_accepts_request_without_any_cookie(tmp_path: Path) -> None:
    """OPB-REQ-F0409: Cookieを一切持たない呼び出しでもエラーにならず204を返す
    （記録は行わない、19-DESIGN 2節参照）"""
    client = make_client(tmp_path)

    response = client.post("/api/auth/session-expired")

    assert response.status_code == 204
