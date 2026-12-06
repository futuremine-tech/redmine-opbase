"""システムログ（journalctl）・Redmineログ（inode+オフセット）読み取り・プロセス生存確認
(20-DESIGN-INTERNAL.md「#### log_reader.py（opbase-agent側）」参照)

対応要件: OPB-REQ-F0009, F0606, F0609
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field

DEFAULT_LIMIT = 200
LOOKBACK_WINDOW = "5 minutes ago"

# 候補行の一次抽出（14-DESIGN-event-monitoring.md「候補行の一次抽出」節）: 広く拾う役割に
# 留め、厳密な分類（denylist適用・認証失敗シグネチャ分類）はbackend側（log_detector.py）が
# 担う。Rubyロガーの標準形式（"<LEVEL_CHAR>, [...] <LEVEL_NAME> -- : message"）を踏まえ、
# 行頭が"E, "/"F, "（ERROR/FATALレベル）、"Exception"を含む、"Completed 5xx"（Rails応答
# 完了ログ）に一致する行を候補として残す（2026-08-26追加、実機確認でこのフィルタが
# 一切実装されておらず、通常のINFOレベルログ・アクセスログまですべてイベント化されて
# いたバグの修正）。
# 【2026-08-26追加、実機確認で判明した不足の修正】
# - "Failed login"（Redmine本体への直接ログイン失敗、実機確認の結果WARNレベル
#   "W, [...] WARN -- : Failed login for '<user>' from <ip> at <timestamp> UTC"で
#   出力されることが判明。ERROR/FATALレベルの対象外だがF0520実現のため明示的に候補
#   へ含める。backend側のAUTH_FAILURE_SIGNATURESでauthイベントへ分類する）。
# - 名前空間付き例外クラス名+"("（RailsのFATAL例外ログは1行目が
#   "F, [...] FATAL -- : [uuid]"（本文なし）で、実際の例外内容
#   "ExceptionClassName (message):"は次の行（リクエストUUIDタグのみ、^[EF], には
#   一致しない）に出力されることが実機で確認できたため、この形式を明示的に候補へ
#   含める）。
_CANDIDATE_PATTERN = re.compile(
    r"^[EF], |Exception|Completed 5\d\d|Failed login|\b[A-Z][A-Za-z]*(?:::[A-Z][A-Za-z]*)+\s*\("
)


def _filter_candidate_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if _CANDIDATE_PATTERN.search(line)]


# 二要素認証の再入力(=コード誤り)検知(2026-08-26追加、ユーザー指示。design_log
# 2026-08-26エントリ参照)。実機ログでは明示的な失敗マーカーが無く、単発行の正規表現
# 一致では判定できない。同一リクエストUUID([uuid]タグ)内で
# "Processing by AccountController#twofa"(コード送信POST、`#twofa_confirm`という
# 別アクションと区別するため否定先読みで除外)行と
# "Redirected to .../account/twofa/confirm"(確認画面へ差し戻された=コード誤り)行の
# 両方が観測された場合のみ、コード誤りと判定できる(実機確認済み)。ロックアウトとなる
# 3回目はリダイレクト先がback_url(ログインフォームのback_urlパラメータ、成功時と同じ)に
# なり単独では判定不能なため対象外とする(ユーザー指示、意図的な既知の限界)。相関は同一
# 読み取りバッチ内で完結するため(該当する2行は同一リクエスト内で発生し、次サイクルへ
# またがることはない)cross-cycle状態は不要。
# バックエンド側(app/backend/src/opbase/events/log_detector.py
# `TWOFA_FAILURE_SIGNATURES`)と手動で同期させる固定プレフィックス。実際のRedmineログ
# には出現しない文字列であることが必須。
TWOFA_RETRY_MARKER_PREFIX = "[opbase-synthetic-twofa-retry]"

_TWOFA_PROCESSING_PATTERN = re.compile(
    r"\[([0-9a-fA-F-]+)\] Processing by AccountController#twofa(?!_)"
)
_TWOFA_RETRY_REDIRECT_PATTERN = re.compile(
    r"\[([0-9a-fA-F-]+)\] Redirected to \S*/account/twofa/confirm\b"
)


def _synthesize_twofa_failure_markers(raw_lines: list[str]) -> list[str]:
    processing_uuids: set[str] = set()
    redirect_uuids: set[str] = set()
    for line in raw_lines:
        match = _TWOFA_PROCESSING_PATTERN.search(line)
        if match:
            processing_uuids.add(match.group(1))
            continue
        match = _TWOFA_RETRY_REDIRECT_PATTERN.search(line)
        if match:
            redirect_uuids.add(match.group(1))

    return [
        f"{TWOFA_RETRY_MARKER_PREFIX} request={uuid}"
        for uuid in sorted(processing_uuids & redirect_uuids)
    ]


@dataclass
class SystemLogResult:
    cursor: str | None
    lines: list[str] = field(default_factory=list)
    truncated: bool = False
    cursor_invalid: bool = False


@dataclass
class RedmineLogResult:
    inode: str | None
    offset: int
    lines: list[str] = field(default_factory=list)
    truncated: bool = False
    log_gap: bool = False


def _run_journalctl(args: str) -> subprocess.CompletedProcess:
    # rdc_runner.pyと同じ流儀（`bash -c`経由）でコマンドを実行する。journalctlの
    # `-p warning..emerg`のようなオプション+値のペアをシェル経由の単語分割へ委ねることで、
    # 実行時の引数構成をコマンド文字列としてそのまま組み立てられる。
    return subprocess.run(["bash", "-c", f"journalctl {args}"], capture_output=True)


def _parse_journal_lines(stdout: bytes) -> list[str]:
    text = stdout.decode("utf-8", errors="replace")
    return [line for line in text.splitlines() if line.strip()]


def _extract_cursor(lines: list[str]) -> str | None:
    """journalctl `-o json`出力の最終行から`__CURSOR`フィールドを抽出する。"""
    if not lines:
        return None
    import json as _json

    try:
        last = _json.loads(lines[-1])
    except ValueError:
        return None
    return last.get("__CURSOR")


# カーネルの複数行スタックトレースはjournalctl上で1行ずつ別エントリになり、優先度
# フィルタ（-p warning..emerg）だけでは要約行（例: "warn_alloc: ..."）と断片行
# （<TASK>、Call Trace:、"symbol+0xNN/0xNN"形式の呼び出しフレーム）を区別できない
# （実機確認: 両者とも同一PRIORITY値で記録される）。断片行はどのカーネル警告/panicでも
# 単独では意味を持たない構造的ノイズであり環境非依存のため、運用者調整のdenylistでは
# なく組み込みの候補行抽出として除外する（2026-08-26追加、ユーザー提案）。
_KERNEL_TRACE_FRAGMENT_PATTERN = re.compile(
    r"^\S+:\s*(\?\s*)?(<TASK>|Call Trace:|[\w.]+\+0x[0-9a-f]+/0x[0-9a-f]+)\s*$"
)


def _filter_system_log_candidates(lines: list[str]) -> list[str]:
    return [line for line in lines if not _KERNEL_TRACE_FRAGMENT_PATTERN.match(line)]


def _extract_readable_messages(raw_lines: list[str]) -> list[str]:
    """journalctl `-o json`出力の各行から、表示・denylistマッチングに使う読める形式の
    メッセージ（"<SYSLOG_IDENTIFIER>: <MESSAGE>"、識別子が無ければMESSAGEのみ）を
    組み立てる（2026-08-26追加、実機確認で判明した「生JSON全体がそのままイベント化
    されていた」バグの修正）。パース失敗行はそのまま素通しする（想定外フォーマットで
    情報を落とさないため）。"""
    import json as _json

    messages: list[str] = []
    for raw in raw_lines:
        try:
            entry = _json.loads(raw)
        except ValueError:
            messages.append(raw)
            continue
        message = entry.get("MESSAGE", "")
        identifier = entry.get("SYSLOG_IDENTIFIER") or entry.get("_COMM") or entry.get("_SYSTEMD_UNIT")
        messages.append(f"{identifier}: {message}" if identifier else str(message))
    return messages


def read_system_log(cursor: str | None, limit: int = DEFAULT_LIMIT) -> SystemLogResult:
    """journalctl経由でシステムログを取得する。`cursor`未指定時は`--since`（直近5分）で
    代替する。journalctlがカーソル無効を報告した場合も同様に`--since`へフォールバックし
    `cursor_invalid=True`を返す。"""
    if cursor is not None:
        result = _run_journalctl(
            f"--after-cursor={cursor} -p warning..emerg -o json --no-pager -n {limit}"
        )
        stderr_text = (result.stderr or b"").decode("utf-8", errors="replace")
        cursor_invalid = result.returncode != 0 and "cursor" in stderr_text.lower()
        if not cursor_invalid and result.returncode == 0:
            lines = _parse_journal_lines(result.stdout)
            new_cursor = _extract_cursor(lines) or cursor
            return SystemLogResult(
                cursor=new_cursor,
                lines=_filter_system_log_candidates(_extract_readable_messages(lines)),
                truncated=len(lines) >= limit,
            )
        # カーソル無効（vacuum等で失われた）場合は直近5分から再開する
        cursor_invalid = True

    result = _run_journalctl(
        f'--since "{LOOKBACK_WINDOW}" -p warning..emerg -o json --no-pager -n {limit}'
    )
    lines = _parse_journal_lines(result.stdout)
    new_cursor = _extract_cursor(lines)
    return SystemLogResult(
        cursor=new_cursor,
        lines=_filter_system_log_candidates(_extract_readable_messages(lines)),
        truncated=len(lines) >= limit,
        cursor_invalid=cursor is not None,
    )


def _read_lines_from_offset(path: str, offset: int, limit: int) -> tuple[list[str], int, bool]:
    """`path`をoffsetから読み、最大limit行を返す。戻り値: (lines, new_offset, truncated)"""
    lines: list[str] = []
    with open(path, "rb") as f:
        f.seek(offset)
        current_offset = offset
        while len(lines) < limit:
            line_start = f.tell()
            raw = f.readline()
            if not raw:
                break
            if not raw.endswith(b"\n"):
                # 末尾の不完全な行（書き込み中）は次回サイクルへ持ち越す
                f.seek(line_start)
                break
            lines.append(raw.decode("utf-8", errors="replace").rstrip("\n"))
            current_offset = f.tell()
        truncated = len(lines) >= limit
    return lines, current_offset, truncated


def read_redmine_log(
    log_path: str, inode: str | None, offset: int, limit: int = DEFAULT_LIMIT
) -> RedmineLogResult:
    """inode+オフセット方式でRedmineログ（production.log）を読む。ローテート検知時は
    `.1`ファイルからの復旧読み取りを試み、復旧不能時は`log_gap=True`を返す。

    過去ログを遡って読まない方針（2026-08-26追加、実機確認で判明した「既存インスタンス
    追加登録時に過去ログ全体が一気に流入する」バグの修正）: `inode`が`None`（このインス
    タンスを一度も監視していない）の場合、ファイル末尾を初期位置として監視を開始し、
    既存の蓄積分は対象としない（system_logの初回接続時「直近5分のみ」と同じ「過去を
    無限に遡らない」方針を踏襲）。この場合は`log_gap`を立てない（追跡の途切れではなく、
    単に監視を開始しただけのため）。`inode`が記録済みだが現在のファイル・`.1`いずれとも
    一致しない場合（ローテート検知したが復旧不能）も、opbase長期停止時等に新ファイル側へ
    相応の蓄積があり得るため同様に末尾から再開するが、こちらは追跡が途切れた事実として
    `log_gap=True`を返す。"""
    if not os.path.exists(log_path):
        return RedmineLogResult(inode=inode, offset=offset, lines=[], truncated=False, log_gap=False)

    current_inode = str(os.stat(log_path).st_ino)

    if inode is None:
        file_size = os.path.getsize(log_path)
        return RedmineLogResult(inode=current_inode, offset=file_size, lines=[], truncated=False, log_gap=False)

    if current_inode == inode:
        lines, new_offset, truncated = _read_lines_from_offset(log_path, offset, limit)
        candidates = _filter_candidate_lines(lines) + _synthesize_twofa_failure_markers(lines)
        return RedmineLogResult(
            inode=current_inode, offset=new_offset, lines=candidates, truncated=truncated
        )

    # inode不一致（ローテート発生の可能性）
    rotated_path = f"{log_path}.1"
    if os.path.exists(rotated_path) and str(os.stat(rotated_path).st_ino) == inode:
        # .1ファイルの残りを読み切ってから、新ファイルを先頭から読む
        rotated_lines, _rotated_offset, _rotated_truncated = _read_lines_from_offset(
            rotated_path, offset, limit
        )
        remaining_limit = limit - len(rotated_lines)
        if remaining_limit > 0:
            new_lines, new_offset, truncated = _read_lines_from_offset(log_path, 0, remaining_limit)
        else:
            new_lines, new_offset, truncated = [], 0, True
        combined = rotated_lines + new_lines
        candidates = _filter_candidate_lines(combined) + _synthesize_twofa_failure_markers(combined)
        return RedmineLogResult(
            inode=current_inode,
            offset=new_offset,
            lines=candidates,
            truncated=truncated or len(rotated_lines) >= limit,
            log_gap=False,
        )

    # .1が無い、またはinode不一致（copy-truncate方式や複数回ローテート等、復旧不能）。
    # 追跡していたインスタンスを見失ったケースのため、過去分は読まず末尾から再開しつつ、
    # 追跡が途切れた事実はlog_gapとして記録する。
    file_size = os.path.getsize(log_path)
    return RedmineLogResult(inode=current_inode, offset=file_size, lines=[], truncated=False, log_gap=True)


def check_processes(names: list[str]) -> dict[str, bool]:
    """各プロセス名について`pgrep -x <name>`を実行し、終了コード0（存在）なら
    `True`、非ゼロ（不在）なら`False`とした辞書を返す。"""
    result: dict[str, bool] = {}
    for name in names:
        completed = subprocess.run(["pgrep", "-x", name], capture_output=True)
        result[name] = completed.returncode == 0
    return result
