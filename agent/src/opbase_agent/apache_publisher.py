"""ApachePublisher: Proxyハブ公開設定ファイルの生成・削除・構文検証・reload

1D-DESIGN-proxyhub.md、20-DESIGN-INTERNAL.md「内部設計（追加9）」参照。

opbase-agentが、自ホストのApacheに対してRedmineインスタンス1件分の公開設定
（`ProxyPass`/`ProxyPassReverse`）ファイルを生成・削除し、構文検証後にreload(graceful)で
反映する。書き込み・削除の対象は`settings.apache_publish_dir`配下の、インスタンスごとに
1つの設定ファイルに限る。構文検証・reloadのいずれかに失敗した場合は、反映前の状態へ
ロールバックする（[OPB-REQ-F0624]）。

対応要件: OPB-REQ-F0622, F0624, F0712, F0714
"""
from __future__ import annotations

import re
import shlex
import subprocess
import uuid
from pathlib import Path

from opbase_agent.config import AgentSettings

_MANAGED_MARKER = "# Managed by opbase. Do not edit manually."

_SEGMENT = r"[A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?"
_RELATIVE_URL_ROOT_RE = re.compile(rf"^(?:/{_SEGMENT})+$")

_MIN_PORT = 1
_MAX_PORT = 65535


class PublishError(RuntimeError):
    """入力値の検証・構文検証・reloadのいずれかに失敗した場合に送出する例外"""


def publish(settings: AgentSettings, *, relative_url_root: str, redmine_bind: int) -> None:
    """OPB-REQ-F0712: 指定インスタンスの公開設定ファイルを生成し、構文検証後に
    reload(graceful)で反映する。失敗した場合、ファイルは反映前の状態に戻る。"""
    target = _resolve_target(settings, relative_url_root)
    _validate_redmine_bind(redmine_bind)

    previous_content = _read_if_managed_or_raise(target)
    content = _render_config(relative_url_root, redmine_bind)
    target.write_text(content, encoding="utf-8")

    _reload_or_rollback(settings, target, previous_content)


_INCLUDED_FILE_RE = re.compile(r"(/\S+\.conf)\b")
_PROXY_PASS_RE = re.compile(r"^\s*ProxyPass\s+(\S+)", re.MULTILINE)
_PROXY_PASS_FULL_RE = re.compile(r"^\s*ProxyPass\s+(\S+)\s+(\S+)", re.MULTILINE)


def check_preflight(settings: AgentSettings, *, relative_url_root: str) -> dict:
    """OPB-REQ-F0709(i): 公開設定の自動化を行う場合のみ、書き込み先ディレクトリの
    書き込み可否と、Apacheが読み込んでいる設定全体に対する公開パスの重複を確認する。
    1D-DESIGN-proxyhub.md「5.4 事前チェック(i)の追加」参照。"""
    if settings.apache_publish_dir is None:
        return {}

    result: dict = {"apache_publish_dir_writable": _check_writable(settings.apache_publish_dir)}

    files = _list_included_apache_files(settings)
    if files is None:
        result["apache_publish_check_ok"] = False
        return result
    result["apache_publish_check_ok"] = True

    conflict_file = _find_conflicting_file(files, relative_url_root)
    result["apache_publish_no_conflict"] = conflict_file is None
    result["apache_publish_conflict_file"] = conflict_file
    return result


def _check_writable(publish_dir: str) -> bool:
    try:
        probe = Path(publish_dir) / f".opbase_preflight_probe_{uuid.uuid4().hex}"
        probe.write_text("")
        probe.unlink()
        return True
    except OSError:
        return False


def _list_included_apache_files(settings: AgentSettings) -> list[Path] | None:
    result = subprocess.run(shlex.split(settings.apache_includes_cmd), capture_output=True)
    if result.returncode != 0:
        return None
    output = (result.stdout or b"").decode("utf-8", errors="replace") + (
        result.stderr or b""
    ).decode("utf-8", errors="replace")
    paths = []
    for match in _INCLUDED_FILE_RE.finditer(output):
        path = Path(match.group(1))
        if path not in paths:
            paths.append(path)
    return paths or None


def _overlaps(existing_path: str, candidate: str) -> bool:
    # ユーザー承認済み: Apacheの ProxyPass は文字列の前方一致でマッチするため、
    # 完全一致でなくても前方一致なら実際に干渉しうる（安全側の判定）。
    return existing_path.startswith(candidate) or candidate.startswith(existing_path)


def _find_conflicting_file(files: list[Path], relative_url_root: str) -> str | None:
    for path in files:
        if not path.exists():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for match in _PROXY_PASS_RE.finditer(content):
            if _overlaps(match.group(1), relative_url_root):
                return str(path)
    return None

def check_status(settings: AgentSettings, *, relative_url_root: str, redmine_bind: int) -> dict:
    """OPB-REQ-F0803: 既存インスタンスの公開設定状態を読み取り専用で確認する
    （書き込み・構文検証・reloadは行わない）。1E-DESIGN-instance-detail-display.md参照。

    `apache_publish_dir`配下にファイルが存在する時点で「opbaseの管理対象ディレクトリ内」と
    見なし、opbaseが生成したファイルと完全一致するか（管理マーカーの有無）ではなく、
    ProxyPassの行き先が現在の設定（relative_url_root・redmine_bind）と実質的に一致するかで
    正常/異常を判定する。手作業で用意されたファイルでも、ディレクトリ・末尾スラッシュ等の
    表記差を無視して実際の転送先が正しければ「正常」として扱う（実機確認で判明した要件、
    design_log.md参照）。"""
    if settings.apache_publish_dir is None:
        return {"status": "unconfigured"}

    target = _resolve_target(settings, relative_url_root)
    if not target.exists():
        return {"status": "unconfigured"}

    content = target.read_text(encoding="utf-8")
    if _proxy_pass_matches(content, relative_url_root, redmine_bind):
        return {"status": "normal"}
    return {"status": "abnormal"}


def _proxy_pass_matches(content: str, relative_url_root: str, redmine_bind: int) -> bool:
    match = _PROXY_PASS_FULL_RE.search(content)
    if match is None:
        return False
    path, destination = match.group(1), match.group(2)
    expected_destination = f"http://127.0.0.1:{redmine_bind}{relative_url_root}"
    return (
        path.rstrip("/") == relative_url_root.rstrip("/")
        and destination.rstrip("/") == expected_destination.rstrip("/")
    )


def unpublish(settings: AgentSettings, *, relative_url_root: str) -> None:
    """OPB-REQ-F0714: 指定インスタンスの公開設定ファイルを削除し、構文検証後に
    reload(graceful)で反映する。ファイルが存在しない場合は何もしない（冪等性）。"""
    target = _resolve_target(settings, relative_url_root)

    if not target.exists():
        return

    previous_content = _read_if_managed_or_raise(target)
    target.unlink()

    _reload_or_rollback(settings, target, previous_content)


def _resolve_target(settings: AgentSettings, relative_url_root: str) -> Path:
    if settings.apache_publish_dir is None:
        raise PublishError("apache_publish_dir is not configured")
    tail = _validate_relative_url_root(relative_url_root)

    base = Path(settings.apache_publish_dir).resolve()
    target = (base / f"{tail}.conf").resolve()
    if target.parent != base:
        raise PublishError(f"resolved path escapes apache_publish_dir: {target}")
    return target


def _validate_relative_url_root(relative_url_root: str) -> str:
    if not _RELATIVE_URL_ROOT_RE.match(relative_url_root):
        raise PublishError(f"invalid relative_url_root: {relative_url_root!r}")
    return relative_url_root.rsplit("/", 1)[-1]


def _validate_redmine_bind(redmine_bind: int) -> None:
    if not isinstance(redmine_bind, int):
        raise PublishError(f"redmine_bind must be an integer: {redmine_bind!r}")
    if not (_MIN_PORT <= redmine_bind <= _MAX_PORT):
        raise PublishError(f"redmine_bind out of range: {redmine_bind!r}")


def _read_if_managed_or_raise(target: Path) -> str | None:
    """targetが存在しなければNoneを返す。存在する場合、管理マーカーが無ければ
    opbase管理外のファイルとして一切変更せずPublishErrorを送出する。"""
    if not target.exists():
        return None
    content = target.read_text(encoding="utf-8")
    if not content.startswith(_MANAGED_MARKER):
        raise PublishError(f"existing file is not managed by opbase: {target}")
    return content


def _render_config(relative_url_root: str, redmine_bind: int) -> str:
    destination = f"http://127.0.0.1:{redmine_bind}{relative_url_root}"
    return (
        f"{_MANAGED_MARKER}\n"
        f"ProxyPass {relative_url_root} {destination}\n"
        f"ProxyPassReverse {relative_url_root} {destination}\n"
    )


def _reload_or_rollback(
    settings: AgentSettings, target: Path, previous_content: str | None
) -> None:
    ok, stderr = _run_command(settings.apache_configtest_cmd)
    if not ok:
        _rollback(target, previous_content)
        raise PublishError(f"apache configtest failed: {stderr}")

    ok, stderr = _run_command(settings.apache_reload_cmd)
    if not ok:
        _rollback(target, previous_content)
        raise PublishError(f"apache reload failed: {stderr}")


def _rollback(target: Path, previous_content: str | None) -> None:
    if previous_content is None:
        target.unlink(missing_ok=True)
    else:
        target.write_text(previous_content, encoding="utf-8")


def _run_command(command: str) -> tuple[bool, str]:
    result = subprocess.run(shlex.split(command), capture_output=True)
    if result.returncode == 0:
        return True, ""
    stderr = (result.stderr or b"").decode("utf-8", errors="replace")
    return False, stderr
