"""log_reader.py (opbase_agent側) の単体テスト
(20-DESIGN-INTERNAL.md「#### log_reader.py（opbase-agent側）」参照)

【インターフェース前提（STEP4実装者はレビューのこと）】

    def read_system_log(cursor: str | None, limit: int = 200) -> SystemLogResult: ...
    def read_redmine_log(
        log_path: str, inode: str | None, offset: int, limit: int = 200,
    ) -> RedmineLogResult: ...
    def check_processes(names: list[str]) -> dict[str, bool]: ...

journalctl呼び出しはsubprocessモック方式（agent/tests/test_rdc_runner.pyと同じ流儀）で
検証する。`read_redmine_log`のinode追跡・ローテート復旧は「実装エージェントへの申し送り」
（20-DESIGN-INTERNAL.md）の明示的な指示に従い、実ファイルシステム上に一時ファイルを作成し
`os.rename`で実際にローテートを再現して検証する（モックでinode値を偽装しない）。
`check_processes`は実`pgrep`コマンドがテスト実行環境に存在するとは限らないため、
test_rdc_runner.pyと同じsubprocessモック方式を採用した（タスク指示上「モックも許容」との
指定に基づく判断）。

対応要件: OPB-REQ-F0009, F0606, F0609
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

from opbase_agent import log_reader


def make_completed(*, returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> Mock:
    completed = Mock()
    completed.returncode = returncode
    completed.stdout = stdout
    completed.stderr = stderr
    return completed


# ---- read_system_log ----


def test_read_system_log_includes_after_cursor_priority_and_limit(monkeypatch) -> None:
    """OPB-REQ-F0606: journalctlの呼び出しに--after-cursor・-p warning..emerg・-n 200が
    含まれる（subprocessモック、呼び出し引数で検証）"""
    run_mock = Mock(return_value=make_completed(stdout=b""))
    monkeypatch.setattr(subprocess, "run", run_mock)

    log_reader.read_system_log("s=abc123", limit=200)

    called_command = str(run_mock.call_args)
    assert "--after-cursor=s=abc123" in called_command
    assert "-p warning..emerg" in called_command
    assert "-n 200" in called_command


def test_read_system_log_uses_since_when_cursor_is_none(monkeypatch) -> None:
    """OPB-REQ-F0606: cursor未指定時は--since（直近5分相当）で呼び出される"""
    run_mock = Mock(return_value=make_completed(stdout=b""))
    monkeypatch.setattr(subprocess, "run", run_mock)

    log_reader.read_system_log(None)

    called_command = str(run_mock.call_args)
    assert "--since" in called_command
    assert "5 minutes ago" in called_command


def test_read_system_log_falls_back_to_since_when_cursor_invalid(monkeypatch) -> None:
    """OPB-REQ-F0606: journalctlがカーソル無効を報告した場合、cursor_invalid=Trueを返し
    --sinceにフォールバックする"""
    invalid_cursor_result = make_completed(
        returncode=1, stderr=b"Failed to seek to cursor: Invalid argument"
    )
    fallback_result = make_completed(stdout=b"")
    run_mock = Mock(side_effect=[invalid_cursor_result, fallback_result])
    monkeypatch.setattr(subprocess, "run", run_mock)

    result = log_reader.read_system_log("s=stale-cursor")

    assert result.cursor_invalid is True
    assert run_mock.call_count == 2
    second_call_command = str(run_mock.call_args_list[1])
    assert "--since" in second_call_command


def _journal_json_line(*, message: str, identifier: str = "systemd-udevd", cursor: str = "s=abc") -> str:
    import json as _json

    return _json.dumps({"MESSAGE": message, "SYSLOG_IDENTIFIER": identifier, "__CURSOR": cursor})


def test_read_system_log_extracts_readable_message_not_raw_json(monkeypatch) -> None:
    """OPB-REQ-F0606: 実機確認で判明したバグの回帰テスト（2026-08-26）: system_logの
    linesにjournalctlの生JSON全体（__CURSOR等のメタデータ込み）がそのまま入っており、
    表示上読みにくく、denylistでのパターンマッチも困難だった。SYSLOG_IDENTIFIERと
    MESSAGEフィールドから読める形式（"<identifier>: <message>"）を組み立てて返すこと。"""
    stdout = "\n".join(
        [
            _journal_json_line(
                message="Could not generate persistent MAC address for veth36a63f2: No such file or directory",
                identifier="systemd-udevd",
                cursor="s=1",
            ),
            _journal_json_line(message="Accepted publickey for admin", identifier="sshd", cursor="s=2"),
        ]
    ).encode("utf-8")
    monkeypatch.setattr(subprocess, "run", Mock(return_value=make_completed(stdout=stdout)))

    result = log_reader.read_system_log("s=abc123")

    assert result.lines == [
        "systemd-udevd: Could not generate persistent MAC address for veth36a63f2: No such file or directory",
        "sshd: Accepted publickey for admin",
    ]
    # __CURSOR等の生JSON構造がlinesへ漏れ出していないことを確認する
    assert all("__CURSOR" not in line for line in result.lines)


def test_read_system_log_falls_back_to_message_only_when_identifier_missing(monkeypatch) -> None:
    """OPB-REQ-F0606: SYSLOG_IDENTIFIERが無いエントリは、メッセージ本文のみを返す"""
    import json as _json

    stdout = _json.dumps({"MESSAGE": "kernel message without identifier", "__CURSOR": "s=1"}).encode("utf-8")
    monkeypatch.setattr(subprocess, "run", Mock(return_value=make_completed(stdout=stdout)))

    result = log_reader.read_system_log("s=abc123")

    assert result.lines == ["kernel message without identifier"]


def test_read_system_log_cursor_extraction_still_works_after_message_extraction(monkeypatch) -> None:
    """OPB-REQ-F0606: メッセージ抽出後も、最終行の__CURSORが正しく返される（回帰確認）"""
    stdout = "\n".join(
        [
            _journal_json_line(message="first", cursor="s=1"),
            _journal_json_line(message="second", cursor="s=2-final"),
        ]
    ).encode("utf-8")
    monkeypatch.setattr(subprocess, "run", Mock(return_value=make_completed(stdout=stdout)))

    result = log_reader.read_system_log("s=abc123")

    assert result.cursor == "s=2-final"


def test_read_system_log_filters_out_kernel_stack_trace_fragments(monkeypatch) -> None:
    """OPB-REQ-F0606: 実機確認で判明したノイズの回帰テスト（2026-08-26）: カーネルの
    複数行スタックトレースはjournalctl上で1行ずつ別エントリになり、優先度フィルタだけ
    では要約行と断片行（<TASK>、Call Trace:、シンボル+オフセット形式の呼び出しフレーム）
    を区別できない。断片行は候補から除外し、要約行（warn_alloc等）は候補として残すこと
    （ユーザー提案: denylist任せにせず、この種の構造的ノイズは組み込みの候補行抽出で
    機械的に除外する）。"""
    stdout = "\n".join(
        [
            _journal_json_line(message="warn_alloc: 1 callbacks suppressed", identifier="kernel", cursor="s=1"),
            _journal_json_line(
                message="page allocation failure: order:7, mode:0xdc0", identifier="kernel", cursor="s=2"
            ),
            _journal_json_line(message="Call Trace:", identifier="kernel", cursor="s=3"),
            _journal_json_line(message=" <TASK>", identifier="kernel", cursor="s=4"),
            _journal_json_line(message=" dump_stack_lvl+0x70/0x90", identifier="kernel", cursor="s=5"),
            _journal_json_line(message=" ? __pfx_kthread+0x10/0x10", identifier="kernel", cursor="s=6"),
            _journal_json_line(
                message="Accepted publickey for admin", identifier="sshd", cursor="s=7"
            ),
        ]
    ).encode("utf-8")
    monkeypatch.setattr(subprocess, "run", Mock(return_value=make_completed(stdout=stdout)))

    result = log_reader.read_system_log("s=abc123")

    assert result.lines == [
        "kernel: warn_alloc: 1 callbacks suppressed",
        "kernel: page allocation failure: order:7, mode:0xdc0",
        "sshd: Accepted publickey for admin",
    ]


# ---- read_redmine_log ----


# 以下のテストではオフセット追跡・ローテート検知・件数上限の各メカニズムを検証する
# （候補行フィルタ自体の検証は後述の別セクション参照）。フィルタ追加後もこれらの
# メカニズムはフィルタ前の生の行数に基づいて動作する必要があるため、テストの行内容は
# 候補行フィルタを通過する形式（"E, " プレフィックス、RubyロガーのERROR行相当）に
# 揃えている（2026-08-26追加、実機確認で判明した「フィルタ未実装」バグの修正に伴う変更）。


def test_read_redmine_log_reads_from_offset_when_inode_matches(tmp_path: Path) -> None:
    """OPB-REQ-F0606: inode一致時は指定offsetから読み進める"""
    log_path = tmp_path / "production.log"
    log_path.write_text("E, line1\nE, line2\nE, line3\n", encoding="utf-8")
    inode = str(os.stat(log_path).st_ino)
    offset_after_line1 = len("E, line1\n")

    result = log_reader.read_redmine_log(str(log_path), inode, offset_after_line1)

    assert result.lines == ["E, line2", "E, line3"]
    assert result.log_gap is False


def test_read_redmine_log_recovers_via_dot1_file_on_rotation(tmp_path: Path) -> None:
    """OPB-REQ-F0606: inode不一致＋.1ファイルのinodeが記録済みinodeと一致する場合、
    .1の残り→新ファイルの順に読む（logrotateのrename方式を実ファイルシステム上で再現、
    「実装エージェントへの申し送り」20-DESIGN-INTERNAL.md参照）"""
    log_path = tmp_path / "production.log"
    log_path.write_text("E, old1\nE, old2\nE, old3\n", encoding="utf-8")
    old_inode = str(os.stat(log_path).st_ino)
    offset_after_old1 = len("E, old1\n")

    rotated_path = tmp_path / "production.log.1"
    os.rename(log_path, rotated_path)
    log_path.write_text("E, new1\nE, new2\n", encoding="utf-8")

    result = log_reader.read_redmine_log(str(log_path), old_inode, offset_after_old1)

    assert result.lines == ["E, old2", "E, old3", "E, new1", "E, new2"]
    assert result.log_gap is False


def test_read_redmine_log_reports_log_gap_when_dot1_missing_or_inode_mismatch(
    tmp_path: Path,
) -> None:
    """OPB-REQ-F0606: .1が無い/inode不一致の場合、新ファイルの**末尾**から監視を再開し
    （2026-08-26改訂: 実機確認でopbase長期停止時等に新ファイル側にも大量の未読分が
    蓄積し得ることが判明したため、過去分は読まない方針へ変更。「初回監視」ケースとの
    一貫性も踏まえる）、log_gap=Trueを返す（追跡が途切れた事実は運用者へ伝える）"""
    log_path = tmp_path / "production.log"
    log_path.write_text("E, brand-new-content\n", encoding="utf-8")
    file_size = log_path.stat().st_size

    # 記録済みinodeが現在のファイル・.1ファイルいずれとも一致しない状況を再現する
    # （.1ファイル自体を作成しない、copy-truncate方式等の復旧不能ケース）
    result = log_reader.read_redmine_log(str(log_path), "stale-inode-does-not-exist", 100)

    assert result.log_gap is True
    assert result.lines == []
    assert result.offset == file_size


def test_read_redmine_log_first_ever_check_starts_from_end_without_log_gap(
    tmp_path: Path,
) -> None:
    """OPB-REQ-F0606: 一度も監視していないインスタンス（inode=None、カーソル未記録）は、
    既存の蓄積分を対象とせずファイル末尾から監視を開始する（2026-08-26追加、実機確認で
    判明した「既存インスタンス追加登録時に過去ログが大量に流入する」バグの修正。
    system_logの初回接続時「直近5分のみ」と同じ「過去を遡らない」方針をRedmineログにも
    適用したもの）。この場合は「追跡が途切れた」わけではないため、log_gapは立てない
    （立てるとログローテート未対応の誤警告になる、ユーザー確認済み方針）。"""
    log_path = tmp_path / "production.log"
    log_path.write_text(
        "E, [ts #1] ERROR -- : old error from months ago, should not be replayed\n" * 100,
        encoding="utf-8",
    )
    file_size = log_path.stat().st_size

    result = log_reader.read_redmine_log(str(log_path), None, 0)

    assert result.lines == []
    assert result.log_gap is False
    assert result.offset == file_size
    assert result.inode == str(os.stat(log_path).st_ino)


def test_read_redmine_log_truncates_at_200_lines_and_advances_offset_partially(
    tmp_path: Path,
) -> None:
    """OPB-REQ-F0606: 200行を超える新規行がある場合、200行に制限しtruncated=Trueを返す
    （offsetは実際に返した分のみ進む。行数の上限・オフセット計算はフィルタ前の生の行数に
    基づく）"""
    log_path = tmp_path / "production.log"
    lines = [f"E, line{i}\n" for i in range(250)]
    log_path.write_text("".join(lines), encoding="utf-8")
    inode = str(os.stat(log_path).st_ino)

    result = log_reader.read_redmine_log(str(log_path), inode, 0, limit=200)

    assert len(result.lines) == 200
    assert result.truncated is True
    consumed_bytes = sum(len(line) for line in lines[:200])
    assert result.offset == consumed_bytes


# ---- 候補行フィルタ（広く検知する一次抽出、2026-08-26追加） ----
#
# 実機確認で判明したバグの回帰テスト: read_redmine_logが候補行の一次抽出
# （14-DESIGN-event-monitoring.md「候補行の一次抽出」節: ERROR/FATAL/Exception/
# Completed 5xx等）を一切行っておらず、denylistに一致しない限りすべての新規行
# （INFOレベルのマイグレーションログ・通常のアクセスログ等）がそのままイベント化されて
# いた。Rubyロガーの標準形式（`<LEVEL_CHAR>, [...] <LEVEL_NAME> -- : message`）を
# 踏まえ、行頭が"E, "または"F, "（ERROR/FATALレベル）、"Exception"を含む、
# "Completed 5xx"に一致する行のみを候補として残す。


def test_read_redmine_log_filters_out_info_level_lines(tmp_path: Path) -> None:
    """OPB-REQ-F0606: 通常のINFOレベルログ（マイグレーション・アクセスログ等）は
    候補行として返さない"""
    log_path = tmp_path / "production.log"
    log_path.write_text(
        'I, [2026-08-12T03:54:55.351560 #11]  INFO -- : Migrating to CreateWebhooks\n'
        'I, [2026-08-22T18:23:50.221741 #1]  INFO -- : Started GET "/redmica" for 172.29.0.6\n'
        'Completed 200 OK in 12ms\n',
        encoding="utf-8",
    )
    inode = str(os.stat(log_path).st_ino)

    result = log_reader.read_redmine_log(str(log_path), inode, 0)

    assert result.lines == []


def test_read_redmine_log_keeps_error_and_fatal_level_lines(tmp_path: Path) -> None:
    """OPB-REQ-F0606: E,/F,（ERROR/FATALレベル）で始まる行は候補として残す"""
    log_path = tmp_path / "production.log"
    log_path.write_text(
        "E, [2026-08-12T03:54:55.351560 #11]  ERROR -- : something went wrong\n"
        "F, [2026-08-12T03:54:55.351560 #11]  FATAL -- : unrecoverable error\n",
        encoding="utf-8",
    )
    inode = str(os.stat(log_path).st_ino)

    result = log_reader.read_redmine_log(str(log_path), inode, 0)

    assert len(result.lines) == 2


def test_read_redmine_log_keeps_lines_mentioning_exception(tmp_path: Path) -> None:
    """OPB-REQ-F0606: バックトレース等、レベル文字で始まらなくても"Exception"を
    含む行、または名前空間付き例外クラス名+"("の形式（2026-08-26追加、実機確認で
    判明したFATAL継続行の形式）に一致する行は候補として残す"""
    log_path = tmp_path / "production.log"
    log_path.write_text(
        "ActiveRecord::RecordNotFound (Couldn't find Issue): app/controllers/issues_controller.rb\n"
        "  NoMethodError (undefined method): SomeException raised here\n",
        encoding="utf-8",
    )
    inode = str(os.stat(log_path).st_ino)

    result = log_reader.read_redmine_log(str(log_path), inode, 0)

    # 1行目は"ClassName ("形式、2行目は"Exception"を含む形式、いずれも候補として残る
    assert len(result.lines) == 2
    assert "ActiveRecord::RecordNotFound" in result.lines[0]
    assert "SomeException" in result.lines[1]


def test_read_redmine_log_keeps_completed_5xx_lines(tmp_path: Path) -> None:
    """OPB-REQ-F0606: "Completed 5xx"（Rails 5xx応答完了ログ）を含む行は候補として残す"""
    log_path = tmp_path / "production.log"
    log_path.write_text(
        "Completed 500 Internal Server Error in 120ms (ActiveRecord::StatementInvalid)\n"
        "Completed 200 OK in 12ms\n",
        encoding="utf-8",
    )
    inode = str(os.stat(log_path).st_ino)

    result = log_reader.read_redmine_log(str(log_path), inode, 0)

    assert len(result.lines) == 1
    assert "Completed 500" in result.lines[0]


def test_read_redmine_log_keeps_failed_login_lines_even_at_warn_level(tmp_path: Path) -> None:
    """OPB-REQ-F0606, F0520: 実機確認で判明した不足の回帰テスト（2026-08-26）:
    Redmine本体への直接ログイン失敗は"W, ... WARN -- : Failed login for ..."という
    WARNレベル（^[EF], には一致しない）で出力されることが実機で確認できた。
    "Failed login"を含む行は、WARNレベルであっても候補として残すこと（F0520実現）。"""
    log_path = tmp_path / "production.log"
    log_path.write_text(
        "W, [2026-08-25T17:03:52.935808 #1]  WARN -- : "
        "[067ad882-4cf6-451a-8d90-f7e49ee80786] Failed login for 'admin' "
        "from 172.28.160.1 at 2026-08-25 17:03:52 UTC\n"
        "W, [2026-08-25T17:03:52.935808 #1]  WARN -- : unrelated warning, not a login failure\n",
        encoding="utf-8",
    )
    inode = str(os.stat(log_path).st_ino)

    result = log_reader.read_redmine_log(str(log_path), inode, 0)

    assert len(result.lines) == 1
    assert "Failed login for 'admin'" in result.lines[0]


def test_read_redmine_log_keeps_exception_class_and_message_continuation_lines(tmp_path: Path) -> None:
    """OPB-REQ-F0606: 実機確認で判明した不足の回帰テスト（2026-08-26）: RailsのFATAL
    例外ログは、1行目が"F, [...] FATAL -- : [uuid]"（本文なし）、実際の例外内容
    （"ExceptionClassName (message):"の形式）は次の行（リクエストUUIDタグのみ、
    ^[EF], には一致しない）に出力されることが実機で確認できた。名前空間付き例外
    クラス名+"("の形式（Railsの例外ログの標準的な出力形式）に一致する行は、
    レベル文字で始まらなくても候補として残すこと。"""
    log_path = tmp_path / "production.log"
    log_path.write_text(
        "F, [2026-08-25T17:03:53.092604 #1] FATAL -- : [11f68653-2c80-4f53-b070-2d9b4d3374cc]\n"
        '[11f68653-2c80-4f53-b070-2d9b4d3374cc] ActionController::RoutingError '
        '(No route matches [GET] "/assets/plugin_assets/view_customize/view_customize.css"):\n'
        "[11f68653-2c80-4f53-b070-2d9b4d3374cc] normal continuation text without a class name\n",
        encoding="utf-8",
    )
    inode = str(os.stat(log_path).st_ino)

    result = log_reader.read_redmine_log(str(log_path), inode, 0)

    matching = [line for line in result.lines if "ActionController::RoutingError" in line]
    assert len(matching) == 1


# ---- 二要素認証再試行の合成マーカー（2026-08-26追加） ----
#
# ユーザー指示（design_log 2026-08-26エントリ参照）: 2要素認証コードの誤入力（1〜2回目）
# を検知する。3回目（ロックアウト）はRedirected to先が成功時と同じ`back_url`になり
# ログ単独では判定不能なため対象外とする（実機ログで確認済み）。誤入力の場合のみ
# `Redirected to .../account/twofa/confirm`へ戻される点が確定した判別点であり、これは
# 初回ログイン成功直後の2FAコード入力画面への遷移（`POST /login` -> 同じ
# `.../account/twofa/confirm`）とはリクエストUUIDが異なる（`POST /account/twofa`の
# `Processing by AccountController#twofa`行と同じUUID）ため誤検知しない。


def test_read_redmine_log_synthesizes_twofa_retry_marker_from_real_log_sequence(
    tmp_path: Path,
) -> None:
    """OPB-REQ-F0520: 実機で採取した2要素認証再試行の実ログ（同一リクエストUUID内で
    `Processing by AccountController#twofa` -> `Redirected to .../account/twofa/confirm`）
    から、backend側で分類可能な合成マーカー行`[opbase-synthetic-twofa-retry] ...`を
    1件生成しcandidate行へ含めること。"""
    log_path = tmp_path / "production.log"
    log_path.write_text(
        'I, [2026-08-25T17:30:44.216215 #1]  INFO -- : [e33e20b1-b69e-4719-959d-bdb7e5ad522b] '
        'Started POST "/redmine7//account/twofa" for 172.28.160.1 at 2026-08-25 17:30:44 +0000\n'
        "I, [2026-08-25T17:30:44.219543 #1]  INFO -- : [e33e20b1-b69e-4719-959d-bdb7e5ad522b] "
        "Processing by AccountController#twofa as HTML\n"
        "I, [2026-08-25T17:30:44.238341 #1]  INFO -- : [e33e20b1-b69e-4719-959d-bdb7e5ad522b]   "
        "Current user: anonymous\n"
        "I, [2026-08-25T17:30:44.306673 #1]  INFO -- : [e33e20b1-b69e-4719-959d-bdb7e5ad522b] "
        "Redirected to http://192.168.1.27/redmine7/account/twofa/confirm\n"
        "I, [2026-08-25T17:30:44.307729 #1]  INFO -- : [e33e20b1-b69e-4719-959d-bdb7e5ad522b] "
        "Completed 302 Found in 87ms\n",
        encoding="utf-8",
    )
    inode = str(os.stat(log_path).st_ino)

    result = log_reader.read_redmine_log(str(log_path), inode, 0)

    markers = [line for line in result.lines if line.startswith("[opbase-synthetic-twofa-retry]")]
    assert len(markers) == 1


def test_read_redmine_log_does_not_synthesize_marker_for_initial_login_twofa_redirect(
    tmp_path: Path,
) -> None:
    """OPB-REQ-F0520: パスワード認証成功直後の2FAコード入力画面への遷移
    （`POST /login` -> `Redirected to .../account/twofa/confirm`）は再試行の失敗ではない
    ため、合成マーカーを生成しないこと（`Processing by AccountController#login`のUUIDと
    `Processing by AccountController#twofa`のUUIDは異なるため誤検知しない）。"""
    log_path = tmp_path / "production.log"
    log_path.write_text(
        'I, [2026-08-25T17:30:39.255603 #1]  INFO -- : [55f435c0-5101-4483-98e2-01496da64631] '
        'Started POST "/redmine7//login" for 172.28.160.1 at 2026-08-25 17:30:39 +0000\n'
        "I, [2026-08-25T17:30:39.258115 #1]  INFO -- : [55f435c0-5101-4483-98e2-01496da64631] "
        "Processing by AccountController#login as HTML\n"
        "I, [2026-08-25T17:30:39.302660 #1]  INFO -- : [55f435c0-5101-4483-98e2-01496da64631] "
        "Redirected to http://192.168.1.27/redmine7/account/twofa/confirm\n",
        encoding="utf-8",
    )
    inode = str(os.stat(log_path).st_ino)

    result = log_reader.read_redmine_log(str(log_path), inode, 0)

    markers = [line for line in result.lines if line.startswith("[opbase-synthetic-twofa-retry]")]
    assert len(markers) == 0


def test_read_redmine_log_does_not_synthesize_marker_for_lockout_redirect_to_root(
    tmp_path: Path,
) -> None:
    """OPB-REQ-F0520: 3回目（ロックアウト）は`Redirected to`先がback_url（アプリの
    ルート）になり成功時と区別できないため対象外（ユーザー指示。design_log 2026-08-26
    エントリ参照）。`Processing by AccountController#twofa`と同一UUID内でも、リダイレクト
    先が`/account/twofa/confirm`以外の場合はマーカーを生成しないこと。"""
    log_path = tmp_path / "production.log"
    log_path.write_text(
        'I, [2026-08-25T17:30:49.432405 #1]  INFO -- : [4d84831a-e73a-47fc-831a-d5a317a71511] '
        'Started POST "/redmine7//account/twofa" for 172.28.160.1 at 2026-08-25 17:30:49 +0000\n'
        "I, [2026-08-25T17:30:49.434763 #1]  INFO -- : [4d84831a-e73a-47fc-831a-d5a317a71511] "
        "Processing by AccountController#twofa as HTML\n"
        "I, [2026-08-25T17:30:49.496115 #1]  INFO -- : [4d84831a-e73a-47fc-831a-d5a317a71511] "
        "Redirected to http://192.168.1.27/redmine7/\n",
        encoding="utf-8",
    )
    inode = str(os.stat(log_path).st_ino)

    result = log_reader.read_redmine_log(str(log_path), inode, 0)

    markers = [line for line in result.lines if line.startswith("[opbase-synthetic-twofa-retry]")]
    assert len(markers) == 0


def test_read_redmine_log_does_not_synthesize_marker_for_twofa_confirm_page_render(
    tmp_path: Path,
) -> None:
    """OPB-REQ-F0520: `AccountController#twofa_confirm`（確認画面自体の表示、GET）は
    `#twofa`（コード送信、POST）とは異なるアクションのため、誤ってマーカー化しないこと
    （`#twofa`に対する否定先読みの回帰確認）。"""
    log_path = tmp_path / "production.log"
    log_path.write_text(
        'I, [2026-08-25T17:30:39.319838 #1]  INFO -- : [5d9e58ca-7b66-4c10-af3d-08bd4eb1ca4c] '
        'Started GET "/redmine7//account/twofa/confirm" for 172.28.160.1 at 2026-08-25 17:30:39 +0000\n'
        "I, [2026-08-25T17:30:39.321777 #1]  INFO -- : [5d9e58ca-7b66-4c10-af3d-08bd4eb1ca4c] "
        "Processing by AccountController#twofa_confirm as HTML\n"
        "I, [2026-08-25T17:30:39.407728 #1]  INFO -- : [5d9e58ca-7b66-4c10-af3d-08bd4eb1ca4c] "
        "Completed 200 OK in 85ms\n",
        encoding="utf-8",
    )
    inode = str(os.stat(log_path).st_ino)

    result = log_reader.read_redmine_log(str(log_path), inode, 0)

    markers = [line for line in result.lines if line.startswith("[opbase-synthetic-twofa-retry]")]
    assert len(markers) == 0


# ---- check_processes ----


def test_check_processes_returns_true_for_existing_process(monkeypatch) -> None:
    """OPB-REQ-F0609: pgrep -xが終了コード0の場合、該当プロセス名にTrueを返す
    （実pgrepには依存せずsubprocessをモックする、test_rdc_runner.pyと同じ流儀）"""
    run_mock = Mock(return_value=make_completed(returncode=0, stdout=b"1234\n"))
    monkeypatch.setattr(subprocess, "run", run_mock)

    result = log_reader.check_processes(["dockerd"])

    assert result == {"dockerd": True}


def test_check_processes_returns_false_for_nonexistent_process(monkeypatch) -> None:
    """OPB-REQ-F0609: pgrep -xが非ゼロ終了の場合、該当プロセス名にFalseを返す"""
    run_mock = Mock(return_value=make_completed(returncode=1, stdout=b""))
    monkeypatch.setattr(subprocess, "run", run_mock)

    result = log_reader.check_processes(["nonexistent-process-xyz"])

    assert result == {"nonexistent-process-xyz": False}


def test_check_processes_judges_each_name_independently(monkeypatch) -> None:
    """OPB-REQ-F0609: 複数プロセス名を渡した場合、それぞれ独立して判定される"""
    run_mock = Mock(
        side_effect=[
            make_completed(returncode=0, stdout=b"1\n"),
            make_completed(returncode=1, stdout=b""),
        ]
    )
    monkeypatch.setattr(subprocess, "run", run_mock)

    result = log_reader.check_processes(["dockerd", "sshd"])

    assert result == {"dockerd": True, "sshd": False}
    assert run_mock.call_count == 2
    first_call_command = str(run_mock.call_args_list[0])
    assert "dockerd" in first_call_command
    assert "pgrep" in first_call_command
