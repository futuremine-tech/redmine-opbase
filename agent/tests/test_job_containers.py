"""opbase_agent.plugin_reflect の反映のコンテナの削除（remove_job_containers）と、agentの起動時の
片付け（cleanup_residual_job_containers）の単体テスト

dockerの呼び出し（`run_command`）と`docker compose`の設定の取得（`load_compose_info`）だけを
置き換え、検索するラベル・削除の対象・失敗時の扱い（検証対象のロジック）は実際に実行する
（1G-DESIGN-plugin-management.md 4.4節・4.7節）。

対応要件: OPB-REQ-F0814, F0821
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from opbase_agent import plugin_reflect
from opbase_agent.plugin_reflect import (
    BackupError,
    ComposeInfo,
    ContainerCleanupError,
    cleanup_residual_job_containers,
    remove_job_containers,
)

COMPOSE = ComposeInfo(
    project="redmine-dev",
    db_volume="redmine-dev_db_data",
    db_image="postgres:16",
    redmine_image="redmine-dev-redmine",
)
ONEOFF_FILTERS = [
    "label=com.docker.compose.project=redmine-dev",
    "label=com.docker.compose.oneoff=True",
]
HELPER_FILTER = "label=opbase.plugin_reflect.project=redmine-dev"


class FakeDocker:
    """run_commandの置き換え。`docker ps`にはラベルごとに決めたIDを返し、呼び出しを記録する"""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.oneoff_ids: list[str] = []
        self.helper_ids: list[str] = []
        self.fail_on: str | None = None  # "ps" または "rm"

    async def __call__(self, argv, *, cwd, env, output_tail, on_spawn=None):  # noqa: ANN001
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        if argv[:2] == ["docker", "ps"]:
            if self.fail_on == "ps":
                output_tail.append("Cannot connect to the Docker daemon")
                return 1
            filters = [argv[i + 1] for i, a in enumerate(argv) if a == "--filter"]
            if HELPER_FILTER in filters:
                ids = self.helper_ids
            elif all(f in filters for f in ONEOFF_FILTERS):
                ids = self.oneoff_ids
            else:
                ids = []
            output_tail.extend(ids)
            return 0
        if argv[:2] == ["docker", "rm"]:
            if self.fail_on == "rm":
                output_tail.append("Error response from daemon")
                return 1
            return 0
        return 0

    def ps_filters(self) -> list[list[str]]:
        return [
            [c[i + 1] for i, a in enumerate(c) if a == "--filter"]
            for c in self.calls
            if c[:2] == ["docker", "ps"]
        ]

    def rm_calls(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["docker", "rm"]]


@pytest.fixture
def docker(monkeypatch) -> FakeDocker:
    fake = FakeDocker()
    monkeypatch.setattr(plugin_reflect, "run_command", fake)
    return fake


# ---- remove_job_containers ----


async def test_remove_searches_both_labels_and_force_removes_found(docker) -> None:
    """[OPB-REQ-F0814] 正常系: composeプロジェクトの一時コンテナとヘルパーコンテナを、それぞれの
    ラベルで（停止中のものも含めて）探し、見つかったものを`docker rm -f`で削除して数を返す"""
    docker.oneoff_ids = ["aaa111"]
    docker.helper_ids = ["bbb222"]

    removed = await remove_job_containers(COMPOSE)

    assert removed == 2
    filters = docker.ps_filters()
    assert any(all(f in fs for f in ONEOFF_FILTERS) for fs in filters)
    assert any(HELPER_FILTER in fs for fs in filters)
    assert all("-a" in c or "-aq" in c for c in docker.calls if c[:2] == ["docker", "ps"])
    rm = docker.rm_calls()
    assert len(rm) == 1
    assert rm[0][:3] == ["docker", "rm", "-f"]
    assert sorted(rm[0][3:]) == ["aaa111", "bbb222"]


async def test_remove_does_nothing_when_no_containers(docker) -> None:
    """[OPB-REQ-F0814] 境界値: 対象のコンテナが無ければ`docker rm`を呼ばずに0を返す"""
    assert await remove_job_containers(COMPOSE) == 0
    assert docker.rm_calls() == []


@pytest.mark.parametrize("fail_on", ["ps", "rm"])
async def test_remove_raises_cleanup_error_when_docker_fails(docker, fail_on: str) -> None:
    """[OPB-REQ-F0814] 異常系: `docker ps`・`docker rm`が失敗したらContainerCleanupError"""
    docker.oneoff_ids = ["aaa111"]
    docker.fail_on = fail_on
    with pytest.raises(ContainerCleanupError):
        await remove_job_containers(COMPOSE)


# ---- cleanup_residual_job_containers ----


def _write_meta(backup_dir: Path, meta: dict | str) -> None:
    text = meta if isinstance(meta, str) else json.dumps(meta)
    (backup_dir / "metadata.json").write_text(text, encoding="utf-8")


@pytest.fixture
def startup(monkeypatch, tmp_path: Path):
    backup_dir = tmp_path / "backup"
    backup_dir.mkdir()
    load = AsyncMock(return_value=COMPOSE)
    remove = AsyncMock(return_value=2)
    monkeypatch.setattr(plugin_reflect, "load_compose_info", load)
    monkeypatch.setattr(plugin_reflect, "remove_job_containers", remove)

    class S:
        pass

    s = S()
    s.backup_dir = backup_dir
    s.load = load
    s.remove = remove
    return s


async def test_startup_cleanup_does_nothing_without_residual_backup(startup) -> None:
    """[OPB-REQ-F0821] 境界値: 残存バックアップ（metadata.json）が無ければ何もしない"""
    await cleanup_residual_job_containers(startup.backup_dir)
    startup.load.assert_not_awaited()
    startup.remove.assert_not_awaited()


async def test_startup_cleanup_removes_containers_of_recorded_workspace(startup, caplog) -> None:
    """[OPB-REQ-F0821] 正常系: 残存バックアップがあれば、記録されたワークスペースの反映のコンテナを
    削除し、ワークスペースと削除した数をWARNINGで出す"""
    _write_meta(startup.backup_dir, {"workspace_path": "/home/rdc/ws/redmine-dev", "state": "complete"})
    with caplog.at_level(logging.WARNING, logger="opbase_agent.plugin_reflect"):
        await cleanup_residual_job_containers(startup.backup_dir)

    startup.load.assert_awaited_once_with(Path("/home/rdc/ws/redmine-dev"))
    startup.remove.assert_awaited_once_with(COMPOSE)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("/home/rdc/ws/redmine-dev" in m and "2" in m for m in warnings)


@pytest.mark.parametrize(
    "failure",
    ["remove", "load"],
)
async def test_startup_cleanup_does_not_raise_on_failure(startup, caplog, failure: str) -> None:
    """[OPB-REQ-F0821] 異常系: 削除・設定の取得に失敗しても例外を送出せず（agentの起動を続ける）、
    WARNINGを出す"""
    _write_meta(startup.backup_dir, {"workspace_path": "/home/rdc/ws/redmine-dev", "state": "in_progress"})
    if failure == "remove":
        startup.remove.side_effect = ContainerCleanupError("docker rm failed")
    else:
        startup.load.side_effect = BackupError("docker compose config failed")
    with caplog.at_level(logging.WARNING, logger="opbase_agent.plugin_reflect"):
        await cleanup_residual_job_containers(startup.backup_dir)

    assert any(r.levelno == logging.WARNING for r in caplog.records)


@pytest.mark.parametrize("content", ["{broken", json.dumps({"state": "complete"})])
async def test_startup_cleanup_skips_unreadable_metadata(startup, caplog, content: str) -> None:
    """[OPB-REQ-F0821] 異常系: metadata.jsonが読めない・ワークスペースの記録が無い場合は、削除の対象を
    決められないため削除せず、例外も送出しない（WARNINGを出す）"""
    _write_meta(startup.backup_dir, content)
    with caplog.at_level(logging.WARNING, logger="opbase_agent.plugin_reflect"):
        await cleanup_residual_job_containers(startup.backup_dir)
    startup.remove.assert_not_awaited()
    assert any(r.levelno == logging.WARNING for r in caplog.records)
