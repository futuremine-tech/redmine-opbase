"""SessionStore の単体テスト（1I-DESIGN-pam-authentication.md 5.8節）

対応要件: OPB-REQ-F0303, OPB-REQ-F0304, OPB-REQ-F0305
"""
from __future__ import annotations

from opbase.auth.session import SessionStore


def test_issue_then_verify_succeeds() -> None:
    """OPB-REQ-F0303: issueで発行したcookie値がverifyで正しく検証できる"""
    store = SessionStore()
    session_id, cookie_value = store.issue("alice")
    session = store.verify(cookie_value)
    assert session is not None
    assert session.session_id == session_id
    assert session.username == "alice"


def test_session_has_no_delegation_attributes() -> None:
    """OPB-REQ-F0304, F0407: セッションは認証元（primary/fallback・インスタンス表示名）を持たない"""
    store = SessionStore()
    _, cookie_value = store.issue("alice")
    session = store.verify(cookie_value)
    assert session is not None
    assert not hasattr(session, "source")
    assert not hasattr(session, "delegated_display_name")


def test_verify_after_revoke_returns_none() -> None:
    """OPB-REQ-F0305: revoke後は同一cookie値のverifyがNoneを返す"""
    store = SessionStore()
    session_id, cookie_value = store.issue("alice")
    store.revoke(session_id)
    assert store.verify(cookie_value) is None


def test_verify_rejects_tampered_cookie() -> None:
    """改ざんされた署名値はverifyがNoneを返す

    署名末尾の1文字（base64の不完全な最終グループでパディングビットのみを保持する文字）を
    変更すると、デコード結果が変わらず改ざんを検知できない場合がある。末尾から2文字目は常に
    完全なbase64グループに含まれ、変更すれば必ず別のバイト列にデコードされるため、こちらを使う。
    """
    store = SessionStore()
    _, cookie_value = store.issue("alice")
    tampered = (
        cookie_value[:-2]
        + ("0" if cookie_value[-2] != "0" else "1")
        + cookie_value[-1]
    )
    assert store.verify(tampered) is None
