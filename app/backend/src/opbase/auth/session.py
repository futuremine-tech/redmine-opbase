"""SessionStore: 署名cookieの発行・検証・失効 (20-DESIGN-INTERNAL.md、
1I-DESIGN-pam-authentication.md 5.8節参照)

セッションはログインしたLinuxアカウント名のみを保持する。リクエストごとに認証コンポーネントへ
再検証せず、署名付きcookieの検証のみで認証済みとみなす。

対応要件: OPB-REQ-F0303, OPB-REQ-F0305
"""
from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from itsdangerous import BadSignature, Signer


@dataclass(frozen=True)
class Session:
    session_id: str
    username: str
    issued_at: datetime


class SessionStore:
    def __init__(self) -> None:
        self._signer = Signer(secrets.token_urlsafe(32))
        self._sessions: dict[str, Session] = {}

    def issue(self, username: str) -> tuple[str, str]:
        session_id = str(uuid.uuid4())
        self._sessions[session_id] = Session(
            session_id=session_id,
            username=username,
            issued_at=datetime.now(timezone.utc),
        )
        cookie_value = self._signer.sign(session_id).decode("utf-8")
        return session_id, cookie_value

    def verify(self, signed_cookie_value: str | None) -> Session | None:
        if not signed_cookie_value:
            return None
        try:
            session_id = self._signer.unsign(signed_cookie_value).decode("utf-8")
        except BadSignature:
            return None
        return self._sessions.get(session_id)

    def revoke(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
