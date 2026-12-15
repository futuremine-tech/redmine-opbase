"""opbase_auth.config（auth.confの読み込み）の単体テスト

根拠: 1I-DESIGN-pam-authentication.md 3節「設定ファイル」・5.1節
対応要件: OPB-REQ-F0630
"""
from __future__ import annotations

from pathlib import Path

from opbase_auth import config


def test_load_returns_default_when_file_missing(tmp_path: Path) -> None:
    """[OPB-REQ-F0630] auth.confが無い場合は既定のグループ（opbase-admin）を使う"""
    settings = config.load(tmp_path / "missing.conf")
    assert settings.allowed_group == "opbase-admin"


def test_load_reads_allowed_group(tmp_path: Path) -> None:
    """[OPB-REQ-F0630] OPBASE_AUTH_ALLOWED_GROUPで許可グループを変更できる"""
    path = tmp_path / "auth.conf"
    path.write_text("OPBASE_AUTH_ALLOWED_GROUP=wheel\n", encoding="utf-8")
    assert config.load(path).allowed_group == "wheel"


def test_load_treats_empty_value_as_default(tmp_path: Path) -> None:
    """[OPB-REQ-F0630] 値が空の場合は既定値を使う"""
    path = tmp_path / "auth.conf"
    path.write_text("OPBASE_AUTH_ALLOWED_GROUP=\n", encoding="utf-8")
    assert config.load(path).allowed_group == "opbase-admin"


def test_load_ignores_comments_blank_lines_and_unknown_keys(tmp_path: Path) -> None:
    """[OPB-REQ-F0630] コメント行・空行・未知のキーは無視し、前後の空白は取り除く"""
    path = tmp_path / "auth.conf"
    path.write_text(
        "# コメント\n\nUNKNOWN_KEY=foo\n  OPBASE_AUTH_ALLOWED_GROUP = ops  \n",
        encoding="utf-8",
    )
    assert config.load(path).allowed_group == "ops"


def test_socket_path_is_fixed() -> None:
    """[OPB-REQ-F0632] 待ち受けソケットはbackendの既定値と同じパス"""
    assert config.SOCKET_PATH == Path("/run/opbase-auth/auth.sock")
