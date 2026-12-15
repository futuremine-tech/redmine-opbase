"""認証コンポーネント（opbase-auth）へのUnixドメインソケット経由のHTTP呼び出し
(1I-DESIGN-pam-authentication.md 5.6節参照)

認証コンポーネントの判定（`allowed`/`denied`）と、接続障害（`unreachable`）を区別して返す。
200以外の応答・JSON不正・`result`の値が想定外の応答は、判定を得られなかったものとして
`unreachable`に含める（`denied`と取り違えて失敗回数に数えないため）。

対応要件: OPB-REQ-F0306, F0308, F0309, F0631, F0632, F0633
"""
from __future__ import annotations

import errno
import logging
from dataclasses import dataclass
from typing import Literal

import httpx

logger = logging.getLogger(__name__)

AuthStatus = Literal["allowed", "denied", "unreachable"]

AUTHENTICATE_CONNECT_TIMEOUT_SECONDS = 2.0
# PAMは認証失敗時に数秒の遅延を入れるため、読み取りは長めに待つ
AUTHENTICATE_READ_TIMEOUT_SECONDS = 10.0
HEALTH_TIMEOUT_SECONDS = 3.0

# UDS経由のためホスト名は使われないが、httpxはURLとして解釈できる値を必要とする
_BASE_URL = "http://opbase-auth"


@dataclass(frozen=True)
class AuthOutcome:
    status: AuthStatus


def _client(socket_path: str, timeout: httpx.Timeout) -> httpx.AsyncClient:
    transport = httpx.AsyncHTTPTransport(uds=socket_path)
    return httpx.AsyncClient(transport=transport, base_url=_BASE_URL, timeout=timeout)


async def authenticate(socket_path: str, username: str, password: str) -> AuthOutcome:
    timeout = httpx.Timeout(
        connect=AUTHENTICATE_CONNECT_TIMEOUT_SECONDS,
        read=AUTHENTICATE_READ_TIMEOUT_SECONDS,
        write=AUTHENTICATE_CONNECT_TIMEOUT_SECONDS,
        pool=AUTHENTICATE_CONNECT_TIMEOUT_SECONDS,
    )
    try:
        async with _client(socket_path, timeout) as client:
            response = await client.post(
                "/authenticate", json={"username": username, "password": password}
            )
    except httpx.HTTPError as exc:
        logger.warning("auth component unreachable: %s", _describe(exc))
        return AuthOutcome("unreachable")

    if response.status_code != 200:
        logger.warning("auth component returned unexpected status %s", response.status_code)
        return AuthOutcome("unreachable")
    try:
        body = response.json()
    except ValueError:
        logger.warning("auth component returned invalid JSON")
        return AuthOutcome("unreachable")
    result = body.get("result") if isinstance(body, dict) else None
    if result == "allowed":
        return AuthOutcome("allowed")
    if result == "denied":
        return AuthOutcome("denied")
    logger.warning("auth component returned unexpected result %r", result)
    return AuthOutcome("unreachable")


# 疎通監視の監視エラーに示す理由（1I-DESIGN-pam-authentication.md 1. C）。運用者が次の対処を
# 判断できるよう、原因の分類と対処のヒントを示す。例外の内容はdetailとして別に返す。
REASON_SOCKET_MISSING = (
    "認証コンポーネントの待ち受けが見つかりません。opbase-authが起動しているか確認してください"
)
REASON_CONNECTION_REFUSED = (
    "認証コンポーネントが接続を受け付けていません。opbase-authの状態を確認してください"
)
REASON_PERMISSION_DENIED = (
    "認証コンポーネントへの接続が許可されていません。ソケットの権限を確認してください"
)
REASON_TIMEOUT = "認証コンポーネントから一定時間内に応答がありません"
REASON_OTHER = "認証コンポーネントへの接続中にエラーが発生しました"

_REASON_BY_ERRNO = {
    errno.ENOENT: REASON_SOCKET_MISSING,
    errno.ECONNREFUSED: REASON_CONNECTION_REFUSED,
    errno.EACCES: REASON_PERMISSION_DENIED,
    errno.EPERM: REASON_PERMISSION_DENIED,
}


@dataclass(frozen=True)
class HealthStatus:
    ok: bool
    reason: str | None = None
    detail: str | None = None


async def check_health(socket_path: str) -> HealthStatus:
    try:
        async with _client(socket_path, httpx.Timeout(HEALTH_TIMEOUT_SECONDS)) as client:
            response = await client.get("/health")
    except httpx.HTTPError as exc:
        return HealthStatus(ok=False, reason=_classify(exc), detail=_describe(exc))
    if response.status_code != 200:
        return HealthStatus(
            ok=False,
            reason=f"認証コンポーネントから想定外の応答がありました（HTTP {response.status_code}）",
            detail=f"HTTP {response.status_code}",
        )
    return HealthStatus(ok=True)


def _classify(exc: BaseException) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return REASON_TIMEOUT
    error_number = _find_errno(exc)
    return _REASON_BY_ERRNO.get(error_number, REASON_OTHER) if error_number else REASON_OTHER


def _find_errno(exc: BaseException) -> int | None:
    """httpxの例外は下位の`OSError`を`__cause__`・`__context__`に持つため、それをたどって
    errnoを探す（見つからなければNone）。"""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, OSError) and current.errno is not None:
            return current.errno
        current = current.__cause__ or current.__context__
    return None


def _describe(exc: BaseException) -> str:
    """例外を1行の理由に要約する（ソケット未作成・タイムアウト等を見分けられる程度）"""
    message = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__
