"""opbase_agent.plugin_reflect の補助関数の単体テスト

- `run_command`・`terminate_process_group`: 実際のサブプロセスで、引数リストでの実行・
  出力の取得・プロセスグループ全体の停止を確かめる（4.4節・6.3節）
- `load_compose_info`・`detect_running`・`run_preflight`: dockerの実行（`run_command`）と
  ディスクの計測だけを置き換え、出力の解釈と判定（検証対象のロジック）は実際に実行する（4.2節・
  4.5節）

対応要件: OPB-REQ-F0811, F0814, F0815, F0816, F0819
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import sys
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import pytest

from opbase_agent import plugin_reflect, rdc_runner
from opbase_agent.plugin_reflect import (
    BACKUP_SPACE_MARGIN_BYTES,
    BackupError,
    ComposeInfo,
    backup_tag_for,
    detect_any_running,
    detect_running,
    load_compose_info,
    rdc_env,
    rdc_version_satisfies,
    run_command,
    run_preflight,
    terminate_process_group,
)

AGENT_DIR = Path(__file__).resolve().parent.parent


# ---- run_command / terminate_process_group（実際のサブプロセス） ----


async def test_run_command_returns_exit_code_and_collects_output(tmp_path: Path) -> None:
    """[OPB-REQ-F0820] 終了コードを返し、標準出力・標準エラー出力をoutput_tailへ流す"""
    tail: deque[str] = deque(maxlen=200)
    code = await run_command(
        [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"],
        cwd=tmp_path,
        env=None,
        output_tail=tail,
    )
    assert code == 3
    assert set(tail) == {"out", "err"}


async def test_run_command_does_not_interpret_shell_metacharacters(tmp_path: Path) -> None:
    """[OPB-REQ-F0811] 引数リストで実行し、シェルの特殊文字を解釈しない（6.3節）"""
    marker = tmp_path / "pwned"
    tail: deque[str] = deque(maxlen=200)
    code = await run_command(
        ["echo", f"x; touch {marker}", "$(id)"], cwd=tmp_path, env=None, output_tail=tail
    )
    assert code == 0
    assert list(tail) == [f"x; touch {marker} $(id)"]
    assert not marker.exists()


async def test_run_command_uses_cwd_and_env(tmp_path: Path) -> None:
    """[OPB-REQ-F0811] cwdとenvを子プロセスへ渡す"""
    tail: deque[str] = deque(maxlen=200)
    env = dict(os.environ, OPBASE_TEST_VALUE="hello")
    await run_command(
        [sys.executable, "-c", "import os; print(os.getcwd()); print(os.environ['OPBASE_TEST_VALUE'])"],
        cwd=tmp_path,
        env=env,
        output_tail=tail,
    )
    assert list(tail) == [str(tmp_path), "hello"]


async def test_run_command_starts_new_process_group_and_reports_spawn(tmp_path: Path) -> None:
    """[OPB-REQ-F0814] 新しいセッションで起動し、起動したプロセスをon_spawnで渡す"""
    spawned: list = []
    tail: deque[str] = deque(maxlen=200)
    code = await run_command(
        [sys.executable, "-c", "import os; print(os.getpgid(0) == os.getpid())"],
        cwd=tmp_path,
        env=None,
        output_tail=tail,
        on_spawn=spawned.append,
    )
    assert code == 0
    assert len(spawned) == 1
    assert list(tail) == ["True"]


def _process_gone(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            return f.read().split(")")[-1].split()[0] == "Z"
    except FileNotFoundError:
        return True


async def _wait_for_ready(task: asyncio.Task, ready) -> None:  # noqa: ANN001
    """readyが真になるまで待つ。先にタスクが終了した場合は、その例外を表に出す"""
    for _ in range(300):
        if task.done():
            task.result()
            raise AssertionError("command finished before becoming ready")
        if ready():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("command did not become ready in time")


async def test_terminate_process_group_stops_grandchildren(tmp_path: Path) -> None:
    """[OPB-REQ-F0814] 中止: プロセスグループ全体（孫プロセスを含む）へSIGTERMを送る"""
    pid_file = tmp_path / "child.pid"
    spawned: list = []
    tail: deque[str] = deque(maxlen=200)
    task = asyncio.create_task(
        run_command(
            ["sh", "-c", f"sleep 30 & echo $! > {pid_file}; wait"],
            cwd=tmp_path,
            env=None,
            output_tail=tail,
            on_spawn=spawned.append,
        )
    )
    await _wait_for_ready(task, lambda: pid_file.exists() and pid_file.read_text().strip())
    grandchild = int(pid_file.read_text().strip())

    await terminate_process_group(spawned[0], grace_seconds=2.0)
    code = await asyncio.wait_for(task, timeout=5.0)

    assert code == -signal.SIGTERM
    for _ in range(200):
        if _process_gone(grandchild):
            break
        await asyncio.sleep(0.01)
    assert _process_gone(grandchild)


async def test_terminate_process_group_kills_after_grace_period(tmp_path: Path) -> None:
    """[OPB-REQ-F0814] 中止: SIGTERMを無視するプロセスは、猶予の後にSIGKILLで止める"""
    spawned: list = []
    tail: deque[str] = deque(maxlen=200)
    task = asyncio.create_task(
        run_command(
            ["sh", "-c", "trap '' TERM; echo ready; while :; do sleep 0.1; done"],
            cwd=tmp_path,
            env=None,
            output_tail=tail,
            on_spawn=spawned.append,
        )
    )
    await _wait_for_ready(task, lambda: "ready" in tail)

    await terminate_process_group(spawned[0], grace_seconds=0.3)
    code = await asyncio.wait_for(task, timeout=5.0)
    assert code == -signal.SIGKILL


def test_rdc_env_allows_only_https_for_git() -> None:
    """[OPB-REQ-F0811] RDCの実行時は`GIT_ALLOW_PROTOCOL=https`を付け、他の環境変数は引き継ぐ"""
    env = rdc_env()
    assert env["GIT_ALLOW_PROTOCOL"] == "https"
    assert env.get("PATH") == os.environ.get("PATH")


# ---- docker compose の設定・状態の取得 ----


def _fake_run_command(responses: dict[str, tuple[int, str]], calls: list[list[str]]):
    async def _run(argv, *, cwd, env, output_tail, on_spawn=None):  # noqa: ANN001, ANN202
        calls.append(list(argv))
        key = " ".join(str(a) for a in argv)
        code, output = responses.get(key, (1, f"unexpected command: {key}"))
        for line in output.splitlines():
            output_tail.append(line)
        return code

    return _run


def _compose_config(*, redmine_image: str | None, volume_name: str | None) -> str:
    redmine: dict = {"build": {"context": "."}}
    if redmine_image is not None:
        redmine["image"] = redmine_image
    volumes: dict = {"db_data": {}}
    if volume_name is not None:
        volumes["db_data"]["name"] = volume_name
    config = {
        "name": "redmine-dev",
        "services": {
            "db": {
                "image": "postgres:16",
                "volumes": [
                    {"type": "volume", "source": "db_data", "target": "/var/lib/postgresql/data"}
                ],
            },
            "redmine": redmine,
        },
        "volumes": volumes,
    }
    # 実際の出力と同じく複数行（200行を超えうる）にする
    return json.dumps(config, indent=2) + "\n" * 300


async def test_load_compose_info_reads_project_volume_and_images(monkeypatch, tmp_path: Path) -> None:
    """[OPB-REQ-F0816] `docker compose config --format json`からプロジェクト名・DBボリューム・
    DBイメージ・Redmineイメージを取得する（ディレクトリ名から推測しない）"""
    calls: list[list[str]] = []
    output = _compose_config(redmine_image="custom/redmine:6.0", volume_name="redmine-dev_db_data")
    monkeypatch.setattr(
        plugin_reflect,
        "run_command",
        _fake_run_command({"docker compose config --format json": (0, output)}, calls),
    )
    info = await load_compose_info(tmp_path)
    assert info == ComposeInfo(
        project="redmine-dev",
        db_volume="redmine-dev_db_data",
        db_image="postgres:16",
        redmine_image="custom/redmine:6.0",
    )
    assert calls == [["docker", "compose", "config", "--format", "json"]]


async def test_load_compose_info_uses_compose_default_names(monkeypatch, tmp_path: Path) -> None:
    """[OPB-REQ-F0816] イメージ名・ボリューム名の指定が無い場合は、composeの既定の命名
    （`<project>-redmine`・`<project>_db_data`）を使う"""
    output = _compose_config(redmine_image=None, volume_name=None)
    monkeypatch.setattr(
        plugin_reflect,
        "run_command",
        _fake_run_command({"docker compose config --format json": (0, output)}, []),
    )
    info = await load_compose_info(tmp_path)
    assert info.redmine_image == "redmine-dev-redmine"
    assert info.db_volume == "redmine-dev_db_data"


@pytest.mark.parametrize(
    "response",
    [(1, "no configuration file provided"), (0, "not json"), (0, json.dumps({"name": "x"}))],
)
async def test_load_compose_info_raises_backup_error_when_unavailable(
    monkeypatch, tmp_path: Path, response: tuple[int, str]
) -> None:
    """[OPB-REQ-F0816] 異常系: 設定を取得・解釈できない場合はBackupError"""
    monkeypatch.setattr(
        plugin_reflect,
        "run_command",
        _fake_run_command({"docker compose config --format json": response}, []),
    )
    with pytest.raises(BackupError):
        await load_compose_info(tmp_path)


@pytest.mark.parametrize(("output", "expected"), [("3f2a\n", True), ("", False)])
async def test_detect_running(monkeypatch, tmp_path: Path, output: str, expected: bool) -> None:
    """[OPB-REQ-F0811] 稼働中かどうかはRedmineのコンテナ（composeの`redmine`サービス）で判断する"""
    monkeypatch.setattr(
        plugin_reflect,
        "run_command",
        _fake_run_command({"docker compose ps --status running -q redmine": (0, output)}, []),
    )
    assert await detect_running(tmp_path) is expected


@pytest.mark.parametrize(("output", "expected"), [("3f2a\n9bc1\n", True), ("", False)])
async def test_detect_any_running(monkeypatch, tmp_path: Path, output: str, expected: bool) -> None:
    """[OPB-REQ-F0811] いずれかのコンテナ（Redmine・DB）が動いていればTrue"""
    monkeypatch.setattr(
        plugin_reflect,
        "run_command",
        _fake_run_command({"docker compose ps --status running -q": (0, output)}, []),
    )
    assert await detect_any_running(tmp_path) is expected


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        ("redmine-dev-redmine", "redmine-dev-redmine:opbase-backup"),
        ("redmine-dev-redmine:latest", "redmine-dev-redmine:opbase-backup"),
        ("registry.example.com:5000/team/redmine", "registry.example.com:5000/team/redmine:opbase-backup"),
        ("registry.example.com:5000/team/redmine:6.0", "registry.example.com:5000/team/redmine:opbase-backup"),
    ],
)
def test_backup_tag_for(image: str, expected: str) -> None:
    """[OPB-REQ-F0816] 既存のタグを外して退避用のタグを付ける（レジストリのポートは残す）"""
    assert backup_tag_for(image) == expected


# ---- RDCのバージョン ----


@pytest.mark.parametrize(
    ("actual", "minimum", "expected"),
    [
        ("v0.9.9", "v0.9.8", True),
        ("v0.9.8", "v0.9.8", True),
        ("v0.9.7", "v0.9.8", False),
        ("v0.10.0", "v0.9.8", True),
        ("v1.0.0", "v0.9.8", True),
        ("v0.9.8b", "v0.9.8", True),
        ("v0.9.8", "v0.9.8b", False),
        ("v0.9.8c", "v0.9.8b", True),
        (None, "v0.9.8", False),
        ("", "v0.9.8", False),
        ("unknown", "v0.9.8", False),
    ],
)
def test_rdc_version_satisfies(actual: str | None, minimum: str, expected: bool) -> None:
    """[OPB-REQ-F0815] RDCのバージョンが下限以上か（末尾の英字は同じ番号の後の版として扱う）"""
    assert rdc_version_satisfies(actual, minimum) is expected


def test_min_rdc_version_matches_install_sh_pinned_version() -> None:
    """[OPB-REQ-F0815] MIN_RDC_VERSIONはinstall.shのRDC_PINNED_VERSIONと同じ値にする"""
    install_sh = (AGENT_DIR / "install.sh").read_text(encoding="utf-8")
    match = re.search(r'^RDC_PINNED_VERSION="([^"]+)"', install_sh, re.MULTILINE)
    assert match is not None
    assert plugin_reflect.MIN_RDC_VERSION == match.group(1)


# ---- 事前チェック ----

GiB = 1024**3


@pytest.fixture
def preflight_env(monkeypatch, tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    backup_dir = tmp_path / "backup"
    backup_dir.mkdir()
    rdc_bin = Path("/opt/opbase-agent/rdc-clone/bin/redmine-docker-workspace")
    mountpoint = "/var/lib/docker/volumes/redmine-dev_db_data/_data"
    responses = {
        "docker info": (0, "Server Version: 27.0"),
        f"{rdc_bin} --version": (0, "redmine-docker-workspace v0.9.9\nCopyright ..."),
        "docker compose config --format json": (
            0,
            _compose_config(redmine_image=None, volume_name="redmine-dev_db_data"),
        ),
        "docker volume inspect -f {{.Mountpoint}} redmine-dev_db_data": (0, mountpoint),
    }
    calls: list[list[str]] = []
    monkeypatch.setattr(plugin_reflect, "run_command", _fake_run_command(responses, calls))
    monkeypatch.setattr(plugin_reflect, "MIN_RDC_VERSION", "v0.9.9")

    sizes = {mountpoint: 3 * GiB}
    monkeypatch.setattr(
        plugin_reflect.rdc_runner, "_du_bytes", lambda path: sizes.get(str(path), 0)
    )
    free = {str(workspace): 50 * GiB, str(backup_dir): 50 * GiB}
    monkeypatch.setattr(
        plugin_reflect.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(total=100 * GiB, used=0, free=free[str(path)]),
    )
    return SimpleNamespace(
        workspace=workspace,
        backup_dir=backup_dir,
        rdc_bin=rdc_bin,
        responses=responses,
        sizes=sizes,
        free=free,
        calls=calls,
    )


async def _preflight(env) -> dict:  # noqa: ANN001
    return await run_preflight(env.workspace, backup_dir=env.backup_dir, rdc_bin=env.rdc_bin)


async def test_preflight_all_ok(preflight_env) -> None:
    """[OPB-REQ-F0815] 正常系: すべて満たす場合"""
    assert await _preflight(preflight_env) == {
        "docker_available": True,
        "disk_space_ok": True,
        "backup_space_ok": True,
        "rdc_version_ok": True,
        "residual_backup": None,
    }


async def test_preflight_docker_unavailable_does_not_raise(preflight_env) -> None:
    """[OPB-REQ-F0815] 異常系: Dockerデーモンに接続できない場合は、例外にせず該当項目をFalseにする"""
    preflight_env.responses["docker info"] = (1, "Cannot connect to the Docker daemon")
    preflight_env.responses["docker compose config --format json"] = (1, "Cannot connect")
    result = await _preflight(preflight_env)
    assert result["docker_available"] is False
    assert result["backup_space_ok"] is False


async def test_preflight_disk_space_threshold(preflight_env) -> None:
    """[OPB-REQ-F0815] 境界値: ワークスペースの空き容量は新規作成と同じしきい値で判定する"""
    threshold = rdc_runner._DISK_SPACE_THRESHOLD_BYTES
    preflight_env.free[str(preflight_env.workspace)] = threshold
    assert (await _preflight(preflight_env))["disk_space_ok"] is True
    preflight_env.free[str(preflight_env.workspace)] = threshold - 1
    assert (await _preflight(preflight_env))["disk_space_ok"] is False


async def test_preflight_backup_space_boundary(preflight_env) -> None:
    """[OPB-REQ-F0815, F0816] 境界値: バックアップ先には、DBボリュームとワークスペースの
    ファイルの合計に余裕分を加えた量以上の空きが必要"""
    plugins = preflight_env.workspace / "plugins"
    plugins.mkdir()
    preflight_env.sizes[str(plugins)] = 1 * GiB
    needed = 3 * GiB + 1 * GiB + BACKUP_SPACE_MARGIN_BYTES
    preflight_env.free[str(preflight_env.backup_dir)] = needed
    assert (await _preflight(preflight_env))["backup_space_ok"] is True
    preflight_env.free[str(preflight_env.backup_dir)] = needed - 1
    assert (await _preflight(preflight_env))["backup_space_ok"] is False


async def test_preflight_old_rdc_version(preflight_env) -> None:
    """[OPB-REQ-F0815] 異常系: RDCが前提のバージョンより古い場合"""
    preflight_env.responses[f"{preflight_env.rdc_bin} --version"] = (
        0,
        "redmine-docker-workspace v0.9.8b",
    )
    assert (await _preflight(preflight_env))["rdc_version_ok"] is False


async def test_preflight_reports_residual_backup(preflight_env) -> None:
    """[OPB-REQ-F0819] 残存バックアップがある場合は、その対象・作成日時を返す"""
    meta = {
        "workspace_path": "/home/rdc/ws/old",
        "host_id": "host-a",
        "display_name": "old-instance",
        "created_at": "2026-12-08T03:21:00Z",
        "state": "complete",
    }
    (preflight_env.backup_dir / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    result = await _preflight(preflight_env)
    assert result["residual_backup"] == {
        "display_name": "old-instance",
        "host_id": "host-a",
        "created_at": "2026-12-08T03:21:00Z",
    }
