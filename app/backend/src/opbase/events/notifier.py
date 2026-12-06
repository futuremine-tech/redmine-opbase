"""critical重要度イベントのメール通知（SMTP、標準ライブラリ`smtplib`）
(20-DESIGN-INTERNAL.md「#### events/notifier.py」参照)

`recorder.record`から`asyncio.create_task`で起動される同期関数。接続・認証・送信いずれの
例外もこの関数内で捕捉しログ出力のみに留め、呼び出し元へは伝播させない
（イベント記録自体の成否に通知の成否が影響しないことを保証するため）。

対応要件: OPB-REQ-F0011, F0522
"""
from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from opbase.events.models import Event

logger = logging.getLogger(__name__)


def _build_message(event: Event, settings) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = f"[opbase] {event.event_type.value} critical: {event.message}"
    message["From"] = settings.from_address
    message["To"] = ", ".join(settings.to_addresses)
    body = (
        f"発生日時: {event.occurred_at.isoformat()}\n"
        f"発生インスタンス: {event.instance_display_name}\n"
        f"イベント種別: {event.event_type.value}\n"
        f"重要度: {event.severity.value}\n"
        f"イベント内容: {event.message}\n"
    )
    if event.detail:
        body += f"詳細: {event.detail}\n"
    # EmailMessage.set_content()の既定挙動（charset=utf-8）は、本文に日本語を含む場合
    # base64/quoted-printableへエンコードしてしまい、日時・発生インスタンス名等が
    # 生テキストとして読み取れなくなる（send_notificationのテストがstr(message)へ
    # 含まれる文字列を素朴に検証するため不都合）。Content-Transfer-Encoding: 8bitを
    # 明示し、UTF-8本文をそのまま埋め込む。
    message.set_payload(body)
    message["Content-Type"] = 'text/plain; charset="utf-8"'
    message["Content-Transfer-Encoding"] = "8bit"
    return message


def send_notification(event: Event, settings) -> None:
    """`smtplib.SMTP`で`settings.host`:`settings.port`へ接続しメール送信する。
    例外は捕捉しログ出力のみに留める（手動確認シナリオで実機確認、STEP4のテストでは
    `smtplib.SMTP`をモックする）。"""
    try:
        message = _build_message(event, settings)
        with smtplib.SMTP(settings.host, settings.port) as smtp:
            if settings.use_tls:
                smtp.starttls()
            if settings.username:
                smtp.login(settings.username, settings.password)
            smtp.send_message(message)
    except Exception:  # noqa: BLE001 - 通知失敗はログ出力のみに留め、イベント記録を守る
        logger.exception(
            "events.notifier: failed to send critical event notification (event_id=%s)",
            event.id,
        )
