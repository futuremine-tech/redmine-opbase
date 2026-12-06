"""RDC(`redmine-docker-workspace`)呼び出し(RdcRunner)

`activate-workspace-tool.sh`をsourceしてから`redmine-docker-workspace info --json`を
subprocess実行し、標準出力をJSONパースして返す。RDCを外部CLIとして疎結合に扱い、RDC側の
内部実装変更の影響を受けないようにする(20-DESIGN-INTERNAL.md「#### RdcRunner」参照)。

対応要件: (11-DESIGN-registry-and-opbase-agent.md 1節)

---

インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」#### rdc_runner.py
（opbase-agent側、既存拡張）」参照）で新設した関数群。

対応要件: OPB-REQ-F0013, F0610, F0703, F0705, F0706, F0708, F0709
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

#: ディスク空き容量のしきい値。10GiBの固定値（2026-09-01変更、00-REQUIREMENTS.md
#: 「未解決・今後の検討事項」参照）。実装当初の暫定値5GiBはホストの空き容量として
#: 危機的な水準で低すぎるとの指摘により見直した。既存`OPBASE_THRESHOLD_*`群のような
#: 可変設定は設けない。
_DISK_SPACE_THRESHOLD_BYTES = 10 * 1024**3

#: SolidQueueプラグインの取得元（2026-08-29決定、design_log.md参照）。固定値。
_SOLIDQUEUE_PLUGIN_URL = "https://github.com/nishidayuya/redmine_solid_queue#v1.0.0"

#: auto本体（lib/rdc/auto_service.bash）が失敗時に標準エラー出力へ出す決まった書式。
_AUTO_FAILED_STEP_PATTERN = re.compile(r"^auto: failed at step '(.+)'$")

#: auto実行順（add-pluginはプラグイン含める指定時のみ）。2026-09-02修正: RDC本体側で
#: add-pluginの実行順序がgenerateの前から後へ変更されたため、表示順も追従した。
_AUTO_STEP_ORDER = [
    "init",
    "generate",
    "add-plugin",
    "prepare-db",
    "docker compose build",
    "migrate",
    "docker compose up -d",
    "check",
]


class RdcRunnerError(RuntimeError):
    """RDCコマンドが非ゼロ終了した場合に送出する例外"""


def run_info(workspace_path: str) -> dict:
    """workspace_pathで`redmine-docker-workspace info --json`を実行しJSONを返す"""
    command = (
        f"cd {workspace_path} && "
        "source ./activate-workspace-tool.sh && "
        "redmine-docker-workspace info --json"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        capture_output=True,
    )
    if result.returncode != 0:
        stderr = (result.stderr or b"").decode("utf-8", errors="replace")
        raise RdcRunnerError(
            f"redmine-docker-workspace info --json failed "
            f"(workspace_path={workspace_path}, exit={result.returncode}): {stderr}"
        )
    return json.loads(result.stdout)


def get_disk_usage(workspace_path: str) -> dict:
    """OPB-REQ-F0801: ワークスペース・DBボリュームのディスク使用量と、ワークスペースが
    載っているファイルシステムの総容量・使用量・空き容量を返す。
    1E-DESIGN-instance-detail-display.md参照。"""
    workspace_bytes = _du_bytes(workspace_path)

    volume_name = f"{Path(workspace_path).name}_db_data"
    db_volume_bytes = None
    inspect_result = subprocess.run(
        ["docker", "volume", "inspect", volume_name, "--format", "{{.Mountpoint}}"],
        capture_output=True,
    )
    if inspect_result.returncode == 0:
        mountpoint = (inspect_result.stdout or b"").decode("utf-8", errors="replace").strip()
        if mountpoint:
            db_volume_bytes = _du_bytes(mountpoint)

    disk_usage = shutil.disk_usage(workspace_path)

    return {
        "workspace_bytes": workspace_bytes,
        "db_volume_bytes": db_volume_bytes,
        "disk_total_bytes": disk_usage.total,
        "disk_used_bytes": disk_usage.used,
        "disk_avail_bytes": disk_usage.free,
    }


def _du_bytes(path: str) -> int:
    result = subprocess.run(["du", "-sb", path], capture_output=True)
    if result.returncode != 0:
        return 0
    output = (result.stdout or b"").decode("utf-8", errors="replace")
    return int(output.split()[0])


def get_container_name(workspace_path: str, service: str) -> str | None:
    """OPB-REQ-F0802: 指定serviceのコンテナ名を稼働状態を問わず取得する。
    1E-DESIGN-instance-detail-display.md参照。"""
    project = Path(workspace_path).name
    result = subprocess.run(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--filter",
            f"label=com.docker.compose.service={service}",
            "--format",
            "{{.Names}}",
        ],
        capture_output=True,
    )
    if result.returncode != 0:
        return None
    output = (result.stdout or b"").decode("utf-8", errors="replace").strip()
    if not output:
        return None
    return output.splitlines()[0]


def _is_cleaned_workspace(ws_path: Path) -> bool:
    """RDCの`clean`はワークスペースディレクトリ自体を意図的に残し、再initできる状態として
    `.rdc_state`へ`clean_status=done`のみを書き込む（`clean_service.bash`参照）。この状態を
    判定する。"""
    state_file = ws_path / ".rdc_state"
    if not state_file.exists():
        return False
    try:
        return state_file.read_text(encoding="utf-8").strip() == "clean_status=done"
    except OSError:
        return False


def run_preflight_check(workspace_path: str, rdc_clone_path: str) -> dict:
    """新規作成の事前チェック(a)(d)(e)(f)(h)をまとめて行う。OPB-REQ-F0709

    `directory_available`は「作成先ディレクトリがまだ存在しない」、または「存在していても
    RDCのclean済み状態（再init可能）」であることを意味する（2026-09-01修正。旧ロジックは
    ディレクトリが存在しないことのみを条件としており、[OPB-REQ-F0706]の「クリア後に同じ
    内容で再度作成開始できる」と矛盾していた。RDCのcleanはディレクトリ自体を意図的に
    残す仕様のため）。
    """
    ws_path = Path(workspace_path)
    directory_available = not ws_path.exists() or _is_cleaned_workspace(ws_path)

    writable = False
    try:
        parent = ws_path.parent
        probe = parent / f".opbase_write_probe_{uuid.uuid4().hex}"
        probe.write_text("")
        probe.unlink()
        writable = True
    except OSError:
        writable = False

    rdc_clone_available = Path(rdc_clone_path).exists()

    disk_free_bytes = 0
    try:
        usage = shutil.disk_usage(ws_path.parent if ws_path.parent.exists() else "/")
        disk_free_bytes = usage.free
        disk_space_ok = usage.free >= _DISK_SPACE_THRESHOLD_BYTES
    except OSError:
        disk_space_ok = False

    docker_result = subprocess.run(["docker", "info"], capture_output=True)
    docker_daemon_ok = docker_result.returncode == 0

    return {
        "directory_available": directory_available,
        "writable": writable,
        "rdc_clone_available": rdc_clone_available,
        "disk_space_ok": disk_space_ok,
        "docker_daemon_ok": docker_daemon_ok,
        "disk_free_bytes": disk_free_bytes,
    }


async def run_auto(
    rdc_clone_path: str,
    workspace_path: str,
    *,
    base_image: str,
    relative_url_root: str,
    include_solidqueue_plugin: bool,
) -> tuple[asyncio.subprocess.Process, "deque[str]"]:
    """グローバルRDCクローンから`auto`を非ブロッキングに起動する。OPB-REQ-F0013, F0703

    `--redmine`/`--redmica`ではなく`--base-image <repo>:<tag>`を使う（2026-08-29再々訂正、
    RDCの自動リポジトリ振り分けを避けるため）。プロセスの終了は待たない（呼び出し元が
    ハンドルを保持する）。標準出力・標準エラー出力は`_drain_output()`で継続的にドレインし、
    直近200行を`output_tail`へ保持する（大量出力によるパイプブロック防止）。

    RDCの正確な起動方法（`bin/redmine-docker-workspace`が単体で環境非依存に動作するか）は
    実機未検証（20-DESIGN-INTERNAL.md「実装エージェントへの申し送り」参照）。
    """
    command = [
        f"{rdc_clone_path}/bin/redmine-docker-workspace",
        "auto",
        "--target",
        workspace_path,
        "--base-image",
        base_image,
        "--fresh-db",
        "--relative-url-root",
        relative_url_root,
    ]
    if include_solidqueue_plugin:
        command += ["--add-plugin", _SOLIDQUEUE_PLUGIN_URL]

    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    output_tail: "deque[str]" = deque(maxlen=200)
    asyncio.create_task(_drain_output(process, output_tail))
    return process, output_tail


async def _drain_output(process: asyncio.subprocess.Process, output_tail: "deque[str]") -> None:
    """標準出力・標準エラー出力を継続的に読み取りoutput_tailへ追記する。読み取らずに
    放置すると大量出力（docker compose build等）でOSパイプバッファが埋まりプロセスが
    ハングするため必須（2026-08-29追加）。"""

    async def _drain_stream(stream: asyncio.StreamReader | None) -> None:
        if stream is None:
            return
        while True:
            line = await stream.readline()
            if not line:
                return
            output_tail.append(line.decode("utf-8", errors="replace").rstrip("\n"))

    await asyncio.gather(_drain_stream(process.stdout), _drain_stream(process.stderr))


def parse_failed_step(output_tail: "deque[str]") -> str | None:
    """バッファされた出力から`auto: failed at step '<name>'`という行を探し、
    ステップ名を抽出する。OPB-REQ-F0708

    RDC本体（`lib/rdc/auto_service.bash`）の出力書式に依存する外部仕様。
    """
    for line in reversed(output_tail):
        match = _AUTO_FAILED_STEP_PATTERN.match(line)
        if match:
            return match.group(1)
    return None


def run_status(workspace_path: str) -> dict:
    """`redmine-docker-workspace status --json`を実行し、`steps`/`external`を含む
    JSONをそのまま返す。"""
    command = (
        f"cd {workspace_path} && "
        "source ./activate-workspace-tool.sh && "
        "redmine-docker-workspace status --json"
    )
    result = subprocess.run(["bash", "-c", command], capture_output=True)
    if result.returncode != 0:
        stderr = (result.stderr or b"").decode("utf-8", errors="replace")
        raise RdcRunnerError(
            f"redmine-docker-workspace status --json failed "
            f"(workspace_path={workspace_path}, exit={result.returncode}): {stderr}"
        )
    return json.loads(result.stdout)


def map_to_progress_steps(
    status_json: dict, *, include_solidqueue_plugin: bool, process_alive: bool
) -> list[dict]:
    """`status --json`の`steps`/`external`を、`auto`の実行順に並べた
    `[{"name": str, "state": "done"|"in_progress"|"pending"}]`へ変換する。
    OPB-REQ-F0013, F0703

    `add-plugin`は`status --json`で追跡されないため、`prepare-db`がdoneになるまでは
    `pending`のまま（`prepare-db`側に実行中判定の代表点を置く）、`prepare-db`がdoneに
    なった時点でまとめて`done`とする（2026-09-02修正: RDC側でadd-pluginがgenerateの後・
    prepare-dbの前に実行されるようになったため、`generate`→`prepare-db`へ変更した）。
    """
    steps_status = status_json.get("steps", {})
    external_status = status_json.get("external", {})

    done_by_name = {
        "init": steps_status.get("init") == "done",
        "generate": steps_status.get("generate") == "done",
        "prepare-db": steps_status.get("prepare-db") == "done",
        "docker compose build": external_status.get("compose_build") == "done",
        "migrate": steps_status.get("migrate") == "done",
        "docker compose up -d": external_status.get("compose_up") == "done",
        "check": steps_status.get("check") == "done",
    }
    # add-pluginはprepare-dbと同時に確定する（status --jsonで追跡不可能なため。2026-09-02修正:
    # RDC側でadd-pluginがgenerateの後・prepare-dbの前に実行されるようになったため、完了判定の
    # 代理をgenerate→prepare-dbへ変更した）
    done_by_name["add-plugin"] = done_by_name["prepare-db"]

    step_order = _AUTO_STEP_ORDER if include_solidqueue_plugin else [
        name for name in _AUTO_STEP_ORDER if name != "add-plugin"
    ]

    result: list[dict] = []
    in_progress_assigned = False
    for name in step_order:
        if done_by_name[name]:
            state = "done"
        elif name == "add-plugin":
            # status --jsonで追跡不可能なため、実行中マーカーは付与しない（常にdoneか
            # pendingのいずれか）。実行中判定の代表点はgenerate側に立つ。
            state = "pending"
        elif process_alive and not in_progress_assigned:
            state = "in_progress"
            in_progress_assigned = True
        else:
            state = "pending"
        result.append({"name": name, "state": state})
    return result


#: ワークスペース内に失敗時の技術的出力を書き出すファイル名。OPB-REQ-F0708
_FAILURE_LOG_FILENAME = "opbase-failure.log"


def run_discard(workspace_path: str) -> None:
    """OPB-REQ-F0706（2026-09-04再改訂、0C-REQUIREMENTS-CHANGE-discard-force-delete.md
    参照）: 稼働中コンテナを停止したうえでワークスペースディレクトリ自体を削除する。

    RDCの`clean`は呼ばない。`clean`は`plugins/`・`dbdump/`・`files/`・`log/`・
    `themes/`・`tmp/`・`verification/`を削除せず残す仕様であり、`docker compose build`が
    `plugins/`をまるごとbind-mountするため、残置されたプラグインが今回の指定に
    関わらず後続の作成へ混入する不具合が実機確認で判明したため。

    `docker compose down`の失敗は無視して続行する（対象ディレクトリが既に無い等の
    ケースで警告のみとする、既存のscripts/delete-workspace.shと同じ方針）。
    ディレクトリ削除自体が失敗した場合のみRdcRunnerErrorを送出する。"""
    command = f"cd {workspace_path} && docker compose down"
    subprocess.run(["bash", "-c", command], capture_output=True)
    try:
        shutil.rmtree(workspace_path)
    except OSError as exc:
        raise RdcRunnerError(
            f"failed to remove workspace directory {workspace_path}: {exc}"
        ) from exc


def start_containers(workspace_path: str) -> None:
    """OPB-REQ-F0805: `cd {workspace_path} && docker compose up -d`。run_discard()と異なり
    失敗を無視せず、run_info()と同じ型で非ゼロ終了時にRdcRunnerErrorを送出する
    （1F-DESIGN-instance-operations.md参照）。"""
    command = f"cd {workspace_path} && docker compose up -d"
    result = subprocess.run(["bash", "-c", command], capture_output=True)
    if result.returncode != 0:
        stderr = (result.stderr or b"").decode("utf-8", errors="replace")
        raise RdcRunnerError(
            f"docker compose up -d failed (workspace_path={workspace_path}, "
            f"exit={result.returncode}): {stderr}"
        )


def stop_containers(workspace_path: str) -> None:
    """OPB-REQ-F0805: `cd {workspace_path} && docker compose stop`。同上。"""
    command = f"cd {workspace_path} && docker compose stop"
    result = subprocess.run(["bash", "-c", command], capture_output=True)
    if result.returncode != 0:
        stderr = (result.stderr or b"").decode("utf-8", errors="replace")
        raise RdcRunnerError(
            f"docker compose stop failed (workspace_path={workspace_path}, "
            f"exit={result.returncode}): {stderr}"
        )


def write_failure_log(workspace_path: str, *, operation: str, detail: str) -> None:
    """OPB-REQ-F0708: ワークスペース内ファイル（`redmine-docker-workspace.log`とは別）へ
    技術的な出力を追記する（追記モード、タイムスタンプ・操作種別を含む）。書き込み失敗は
    ベストエフォートのため握りつぶす（失敗を利用者へ伝える主経路ではないため）。"""
    path = Path(workspace_path) / _FAILURE_LOG_FILENAME
    timestamp = datetime.now(timezone.utc).isoformat()
    entry = f"[{timestamp}] operation={operation}\n{detail}\n\n"
    try:
        with path.open("a", encoding="utf-8") as f:
            f.write(entry)
    except OSError:
        pass


def parse_redmine_bind_port(redmine_bind: str) -> int:
    """Proxyハブ機能（1D-DESIGN-proxyhub.md「3. 機能設計（#18）」）: `redmine_bind`
    （`"127.0.0.1:38080"`のような`host:port`文字列）からポート番号のみを抜き出す。
    ホスト部分は常に`127.0.0.1`固定という前提（#19で決定済み）のため呼び出し元へは返さない。"""
    host, sep, port_str = redmine_bind.rpartition(":")
    if not sep or not host or not port_str.isdigit():
        raise RdcRunnerError(f"malformed redmine_bind: {redmine_bind!r}")
    return int(port_str)
