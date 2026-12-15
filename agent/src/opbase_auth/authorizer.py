"""ログイン可否の判定（1I-DESIGN-pam-authentication.md 3節「入力値検証」・5.2節）

入力値検証 → PAM（authenticate＋acct_mgmt） → 許可グループへの所属判定の順に評価する。
グループの存在確認はPAMの前に行わない（存在しないグループでもPAMの失敗遅延を同じく発生させ、
応答時間の差から設定内容を推測されないようにする）。

対応要件: OPB-REQ-F0630
"""
from __future__ import annotations

import grp
import pwd
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import pam

DenyReason = Literal["invalid_input", "pam_failed", "group_missing", "not_in_group"]

PAM_SERVICE = "opbase"
MAX_PASSWORD_BYTES = 1024
# 先頭は英数字か`_`（`-`・`.`で始まる名前はコマンドのオプション・隠しファイルと紛れるため拒否）
_USERNAME_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}")


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: DenyReason | None = None
    pam_message: str | None = None


def _pam_authenticate(username: str, password: str) -> tuple[bool, str | None]:
    """PAMでの認証。python-pamの`authenticate`はpam_authenticateに続けてpam_acct_mgmt
    （アカウントの期限切れ・ロック等の確認）も行う。"""
    handle = pam.pam()
    ok = handle.authenticate(username, password, service=PAM_SERVICE, resetcreds=False)
    return bool(ok), handle.reason


def _valid_input(username: str, password: str) -> bool:
    if not isinstance(username, str) or not isinstance(password, str):
        return False
    if _USERNAME_PATTERN.fullmatch(username) is None:
        return False
    if not password:
        return False
    try:
        encoded = password.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return len(encoded) <= MAX_PASSWORD_BYTES


def decide(
    username: str,
    password: str,
    allowed_group: str,
    *,
    pam_authenticate: Callable[[str, str], tuple[bool, str | None]] = _pam_authenticate,
    getpwnam: Callable[[str], pwd.struct_passwd] = pwd.getpwnam,
    getgrnam: Callable[[str], grp.struct_group] = grp.getgrnam,
) -> Decision:
    if not _valid_input(username, password):
        return Decision(allowed=False, reason="invalid_input")

    ok, pam_message = pam_authenticate(username, password)
    if not ok:
        return Decision(allowed=False, reason="pam_failed", pam_message=pam_message)

    try:
        group = getgrnam(allowed_group)
    except KeyError:
        return Decision(allowed=False, reason="group_missing")

    if username in group.gr_mem:
        return Decision(allowed=True)
    try:
        if getpwnam(username).pw_gid == group.gr_gid:
            return Decision(allowed=True)
    except KeyError:
        pass
    return Decision(allowed=False, reason="not_in_group")
