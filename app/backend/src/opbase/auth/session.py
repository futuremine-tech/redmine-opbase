"""SessionStore: 署名cookieの発行・検証・失効 (20-DESIGN-INTERNAL.md参照)

Session.source は "master"/"sub" から "primary"/"fallback" へ変更した
（レジストリ再構成、20-DESIGN-INTERNAL.md「内部設計（追加）」節参照）。

`delegated_display_name`（19-DESIGN-header-and-auth-events.md参照、OPB-REQ-F0307）:
認証代行に使用したインスタンスの表示名。ヘッダ領域の「ID: ... authed by ...」表示に使う。

対応要件: OPB-REQ-F0303, OPB-REQ-F0305, OPB-REQ-F0307
"""
from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from itsdangerous import BadSignature, Signer


@dataclass(frozen=True)
class Session:
    session_id: str
    username: str
    source: Literal["primary", "fallback"]
    issued_at: datetime
    delegated_display_name: str  # OPB-REQ-F0307


class SessionStore:
    def __init__(self) -> None:
        self._signer = Signer(secrets.token_urlsafe(32))
        self._sessions: dict[str, Session] = {}

    def issue(
        self,
        username: str,
        source: Literal["primary", "fallback"],
        delegated_display_name: str,
    ) -> tuple[str, str]:
        session_id = str(uuid.uuid4())
        self._sessions[session_id] = Session(
            session_id=session_id,
            username=username,
            source=source,
            issued_at=datetime.now(timezone.utc),
            delegated_display_name=delegated_display_name,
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
