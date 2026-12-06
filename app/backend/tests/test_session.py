"""SessionStore の単体テスト

Session.source が "master"/"sub" から "primary"/"fallback" へ変更されたことに追随する
（develop/docs/20-DESIGN-INTERNAL.md 内部設計（追加）節参照）。

ヘッダ領域の認証情報表示・アプリケーションタイトル設定・認証警告イベント拡張
（19-DESIGN-header-and-auth-events.md参照、OPB-REQ-F0307）: `issue()`へ
`delegated_display_name`（認証代行に使用したインスタンスの表示名）を追加した。
`Session.delegated_display_name`として保持し、`/api/auth/me`が参照する。

対応要件: OPB-REQ-F0303, OPB-REQ-F0305, OPB-REQ-F0307
"""
from __future__ import annotations

from opbase.auth.session import SessionStore


def test_issue_then_verify_succeeds() -> None:
    """OPB-REQ-F0303: issueで発行したcookie値がverifyで正しく検証できる"""
    store = SessionStore()
    session_id, cookie_value = store.issue("admin_user", "primary", "primary-redmine")
    session = store.verify(cookie_value)
    assert session is not None
    assert session.session_id == session_id
    assert session.username == "admin_user"
    assert session.source == "primary"


def test_issue_accepts_fallback_source() -> None:
    """OPB-REQ-F0304: 認証元がfallbackの場合もsourceへ正しく記録される"""
    store = SessionStore()
    _, cookie_value = store.issue("admin_user", "fallback", "fallback-redmine")
    session = store.verify(cookie_value)
    assert session is not None
    assert session.source == "fallback"


def test_issue_stores_delegated_display_name() -> None:
    """OPB-REQ-F0307: issueへ渡したdelegated_display_nameがSession経由で参照できる"""
    store = SessionStore()
    _, cookie_value = store.issue("admin_user", "primary", "本番Redmine")
    session = store.verify(cookie_value)
    assert session is not None
    assert session.delegated_display_name == "本番Redmine"


def test_verify_after_revoke_returns_none() -> None:
    """OPB-REQ-F0305: revoke後は同一cookie値のverifyがNoneを返す"""
    store = SessionStore()
    session_id, cookie_value = store.issue("admin_user", "primary", "primary-redmine")
    store.revoke(session_id)
    assert store.verify(cookie_value) is None


def test_verify_rejects_tampered_cookie() -> None:
    """改ざんされた署名値はverifyがNoneを返す

    署名末尾の1文字（base64の不完全な最終グループでパディングビットのみを
    保持する文字）を変更すると、デコード結果が変わらず改ざん未検知になる
    ことがある（OPB #7）。末尾から2文字目は常に完全なbase64グループに
    含まれ、変更すれば必ず別のバイト列にデコードされるため、こちらを使う。
    """
    store = SessionStore()
    _, cookie_value = store.issue("admin_user", "primary", "primary-redmine")
    tampered = (
        cookie_value[:-2]
        + ("0" if cookie_value[-2] != "0" else "1")
        + cookie_value[-1]
    )
    assert store.verify(tampered) is None
