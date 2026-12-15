"""opbase_auth.authorizer（ログイン可否の判定）の単体テスト

PAM・pwd・grpは外部I/O（OSのアカウントデータベース）のため引数で差し替える。判定の順序・
入力値検証・グループ所属判定のロジックは実物を使う。

根拠: 1I-DESIGN-pam-authentication.md 3節「入力値検証」・5.2節
対応要件: OPB-REQ-F0630
"""
from __future__ import annotations

import grp
import pwd
from unittest.mock import MagicMock

import pytest

from opbase_auth import authorizer

GROUP = "opbase-admin"
GROUP_GID = 2000


def _passwd(name: str, gid: int = 1000) -> pwd.struct_passwd:
    return pwd.struct_passwd((name, "x", 1000, gid, "", f"/home/{name}", "/bin/bash"))


def _group(name: str = GROUP, gid: int = GROUP_GID, members: list[str] | None = None) -> grp.struct_group:
    return grp.struct_group((name, "x", gid, members or []))


def _deps(
    *,
    pam_ok: bool = True,
    pam_message: str | None = None,
    primary_gid: int = 1000,
    members: list[str] | None = None,
    group_exists: bool = True,
    user_in_passwd: bool = True,
):
    pam_authenticate = MagicMock(return_value=(pam_ok, pam_message))

    def getpwnam(name: str) -> pwd.struct_passwd:
        if not user_in_passwd:
            raise KeyError(name)
        return _passwd(name, primary_gid)

    def getgrnam(name: str) -> grp.struct_group:
        if not group_exists:
            raise KeyError(name)
        return _group(name, GROUP_GID, members)

    getgrnam_mock = MagicMock(side_effect=getgrnam)
    return pam_authenticate, getpwnam, getgrnam_mock


def _decide(username: str, password: str, deps) -> authorizer.Decision:
    pam_authenticate, getpwnam, getgrnam = deps
    return authorizer.decide(
        username,
        password,
        GROUP,
        pam_authenticate=pam_authenticate,
        getpwnam=getpwnam,
        getgrnam=getgrnam,
    )


# ---- 正常系 ----


def test_allowed_when_pam_ok_and_member_of_supplementary_group() -> None:
    """[OPB-REQ-F0630] PAMが成功し、補助グループとして許可グループに所属していれば許可する"""
    deps = _deps(members=["alice"])
    decision = _decide("alice", "secret", deps)
    assert decision == authorizer.Decision(allowed=True)
    deps[0].assert_called_once_with("alice", "secret")


def test_allowed_when_allowed_group_is_primary_group() -> None:
    """[OPB-REQ-F0630] プライマリグループが許可グループの場合も許可する"""
    deps = _deps(primary_gid=GROUP_GID, members=[])
    assert _decide("alice", "secret", deps).allowed is True


def test_allowed_by_supplementary_group_even_if_user_missing_from_passwd() -> None:
    """[OPB-REQ-F0630] getpwnamで引けない場合もプライマリ判定を飛ばし、補助グループで判定する"""
    deps = _deps(members=["alice"], user_in_passwd=False)
    assert _decide("alice", "secret", deps).allowed is True


# ---- 異常系 ----


def test_denied_when_pam_fails() -> None:
    """[OPB-REQ-F0630] PAM（パスワード誤り・アカウントロック等）が失敗したら拒否する"""
    deps = _deps(pam_ok=False, pam_message="Authentication failure", members=["alice"])
    decision = _decide("alice", "wrong", deps)
    assert decision.allowed is False
    assert decision.reason == "pam_failed"
    assert decision.pam_message == "Authentication failure"


def test_denied_when_not_in_group() -> None:
    """[OPB-REQ-F0630] PAMが成功しても許可グループに所属していなければ拒否する"""
    deps = _deps(members=["bob"])
    decision = _decide("alice", "secret", deps)
    assert decision.allowed is False
    assert decision.reason == "not_in_group"


def test_denied_when_group_missing() -> None:
    """[OPB-REQ-F0630] 許可グループが存在しない場合は全員を拒否する"""
    deps = _deps(group_exists=False)
    decision = _decide("alice", "secret", deps)
    assert decision.allowed is False
    assert decision.reason == "group_missing"


def test_pam_is_called_before_group_check_even_if_group_missing() -> None:
    """[OPB-REQ-F0630] グループの存在確認はPAMの前に行わない（応答時間から設定を推測させない）"""
    deps = _deps(group_exists=False)
    _decide("alice", "secret", deps)
    deps[0].assert_called_once_with("alice", "secret")


def test_group_is_not_consulted_when_pam_fails() -> None:
    """[OPB-REQ-F0630] PAMが失敗した時点で拒否し、グループ判定は行わない"""
    deps = _deps(pam_ok=False, group_exists=False)
    decision = _decide("alice", "wrong", deps)
    assert decision.reason == "pam_failed"
    deps[2].assert_not_called()


@pytest.mark.parametrize(
    "username",
    ["", "-alice", ".alice", "a" * 33, "al ice", "alice\n", "ali:ce", "ali/ce", "アリス"],
)
def test_invalid_username_is_denied_without_calling_pam(username: str) -> None:
    """[OPB-REQ-F0630] 形式に合わないユーザー名はPAMを呼ばずに拒否する"""
    deps = _deps(members=[username])
    decision = _decide(username, "secret", deps)
    assert decision.allowed is False
    assert decision.reason == "invalid_input"
    deps[0].assert_not_called()


def test_empty_password_is_denied_without_calling_pam() -> None:
    """[OPB-REQ-F0630] 空のパスワードはPAMを呼ばずに拒否する"""
    deps = _deps(members=["alice"])
    decision = _decide("alice", "", deps)
    assert decision.reason == "invalid_input"
    deps[0].assert_not_called()


# ---- 境界値 ----


@pytest.mark.parametrize("username", ["a", "_x", "a.b-c_d", "A1", "a" * 32])
def test_valid_username_boundaries_reach_pam(username: str) -> None:
    """[OPB-REQ-F0630] 1文字・32文字・記号（. - _）を含むユーザー名は受け付ける"""
    deps = _deps(members=[username])
    assert _decide(username, "secret", deps).allowed is True
    deps[0].assert_called_once()


@pytest.mark.parametrize(
    ("password", "accepted"),
    [
        ("p" * 1024, True),
        ("p" * 1025, False),
        ("あ" * 341, True),  # 1023バイト
        ("あ" * 342, False),  # 1026バイト
    ],
)
def test_password_length_limit_is_counted_in_utf8_bytes(password: str, accepted: bool) -> None:
    """[OPB-REQ-F0630] パスワードはUTF-8で1024バイトまで受け付ける"""
    deps = _deps(members=["alice"])
    decision = _decide("alice", password, deps)
    assert decision.allowed is accepted
    if not accepted:
        assert decision.reason == "invalid_input"
        deps[0].assert_not_called()


# ---- PAM呼び出し ----


def test_pam_authenticate_uses_opbase_service_without_resetcreds(monkeypatch) -> None:
    """[OPB-REQ-F0630] PAMサービス名opbaseで、resetcreds=Falseで呼び出す（authenticate＋acct_mgmt）"""
    fake = MagicMock()
    fake.authenticate.return_value = False
    fake.reason = "Authentication failure"
    monkeypatch.setattr(authorizer.pam, "pam", MagicMock(return_value=fake))

    assert authorizer._pam_authenticate("alice", "secret") == (False, "Authentication failure")
    fake.authenticate.assert_called_once_with(
        "alice", "secret", service="opbase", resetcreds=False
    )


def test_pam_authenticate_returns_true_on_success(monkeypatch) -> None:
    """[OPB-REQ-F0630] PAMが成功した場合は(True, reason)を返す"""
    fake = MagicMock()
    fake.authenticate.return_value = True
    fake.reason = "Success"
    monkeypatch.setattr(authorizer.pam, "pam", MagicMock(return_value=fake))
    assert authorizer._pam_authenticate("alice", "secret") == (True, "Success")
