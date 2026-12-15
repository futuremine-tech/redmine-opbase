"""opbase_agent.plugin_reflect.BackupSlot の単体テスト

保管領域のファイル操作（metadata.json・workspace_files.tarの作成と展開）は一時ディレクトリで
実際に行い、dockerの実行（`run_command`）だけを置き換える（1G-DESIGN-plugin-management.md
4.2節・4.3節・4.5節・6.3節）。

対応要件: OPB-REQ-F0816, F0817, F0818, F0819
"""
from __future__ import annotations

import io
import json
import os
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from opbase_agent import plugin_reflect
from opbase_agent.plugin_reflect import BackupError, BackupExistsError, BackupSlot, ComposeInfo

COMPOSE = ComposeInfo(
    project="redmine-dev",
    db_volume="redmine-dev_db_data",
    db_image="postgres:16",
    redmine_image="redmine-dev-redmine",
)
BACKUP_TAG = "redmine-dev-redmine:opbase-backup"
META = {
    "workspace_path": "/home/rdc/ws/redmine-dev",
    "host_id": "host-a",
    "display_name": "redmine-dev",
    "created_at": "2026-12-08T03:21:00Z",
    "was_running": True,
}


class FakeDocker:
    """run_commandの置き換え。dockerの呼び出しを記録し、呼び出し時点のmetadata.jsonの
    stateも記録する。DBボリュームの書き出しでは、ダミーのdb_data.tarを作る"""

    def __init__(self, backup_dir: Path) -> None:
        self.backup_dir = backup_dir
        self.calls: list[list[str]] = []
        self.states: list[str | None] = []
        self.fail_prefix: list[str] | None = None

    async def __call__(self, argv, *, cwd, env, output_tail, on_spawn=None):  # noqa: ANN001
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        meta_path = self.backup_dir / "metadata.json"
        state = None
        if meta_path.exists():
            try:
                state = json.loads(meta_path.read_text(encoding="utf-8")).get("state")
            except ValueError:
                state = None
        self.states.append(state)
        if self.fail_prefix is not None and argv[: len(self.fail_prefix)] == self.fail_prefix:
            output_tail.append("docker: Error response from daemon")
            return 1
        if argv[:2] == ["docker", "run"] and "-cf" in argv:
            (self.backup_dir / "db_data.tar").write_bytes(b"dummy")
        return 0


@pytest.fixture
def env(monkeypatch, tmp_path: Path):
    backup_dir = tmp_path / "backup"
    backup_dir.mkdir(mode=0o700)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "plugins" / "foo" / "lib").mkdir(parents=True)
    (workspace / "plugins" / "foo" / "init.rb").write_text("# foo v1\n", encoding="utf-8")
    (workspace / "plugins" / "foo" / "lib" / "foo.rb").write_text("module Foo; end\n", encoding="utf-8")
    (workspace / ".rdc_plugins").mkdir()
    (workspace / ".rdc_plugins" / "foo").write_text("url=https://example.com/foo\n", encoding="utf-8")
    (workspace / ".rdc_state").write_text("check_status=done\n", encoding="utf-8")
    (workspace / "Gemfile.lock").write_text("GEM\n  specs:\n", encoding="utf-8")
    # バックアップの対象外
    (workspace / "files").mkdir()
    (workspace / "files" / "attachment.bin").write_bytes(b"x" * 10)
    (workspace / "log").mkdir()
    (workspace / "log" / "production.log").write_text("log\n", encoding="utf-8")

    docker = FakeDocker(backup_dir)
    monkeypatch.setattr(plugin_reflect, "run_command", docker)

    class E:
        pass

    e = E()
    e.backup_dir = backup_dir
    e.workspace = workspace
    e.docker = docker
    e.slot = BackupSlot(backup_dir)
    return e


def _meta(backup_dir: Path) -> dict:
    return json.loads((backup_dir / "metadata.json").read_text(encoding="utf-8"))


def _snapshot(root: Path) -> dict[str, str]:
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            result[str(path.relative_to(root))] = path.read_text(encoding="utf-8", errors="replace")
    return result


# ---- residual ----


def test_residual_none_when_directory_missing(tmp_path: Path) -> None:
    """[OPB-REQ-F0819] 保管領域が無い場合は残存なし"""
    assert BackupSlot(tmp_path / "missing").residual() is None


def test_residual_none_when_empty(env) -> None:
    """[OPB-REQ-F0819] 保管領域が空なら残存なし"""
    assert env.slot.residual() is None


def test_residual_returns_target_from_metadata(env) -> None:
    """[OPB-REQ-F0819] 残存バックアップの対象と作成日時を返す"""
    (env.backup_dir / "metadata.json").write_text(
        json.dumps(dict(META, state="complete")), encoding="utf-8"
    )
    assert env.slot.residual() == {
        "display_name": "redmine-dev",
        "host_id": "host-a",
        "created_at": "2026-12-08T03:21:00Z",
    }


@pytest.mark.parametrize("content", [None, "{broken", "[]"])
def test_residual_unknown_when_metadata_unreadable(env, content: str | None) -> None:
    """[OPB-REQ-F0819] 異常系: metadata.jsonが無い・読めない場合は、対象を「不明」とし、
    作成日時として保管領域の更新日時を返す"""
    if content is not None:
        (env.backup_dir / "metadata.json").write_text(content, encoding="utf-8")
    (env.backup_dir / "db_data.tar").write_bytes(b"partial")
    mtime = 1765164060  # 2025-12-08T03:21:00Z
    os.utime(env.backup_dir, (mtime, mtime))
    residual = env.slot.residual()
    assert residual["display_name"] == "不明"
    assert residual["host_id"] == "不明"
    assert datetime.fromisoformat(residual["created_at"].replace("Z", "+00:00")) == datetime.fromtimestamp(
        mtime, tz=timezone.utc
    )


# ---- create ----


async def test_create_writes_db_workspace_files_image_tag_and_completes(env) -> None:
    """[OPB-REQ-F0816] 正常系: DBボリュームをDBと同じイメージのヘルパーコンテナで書き出し、
    ワークスペースのファイルをtarにまとめ、Redmineイメージへ退避用のタグを付け、最後に
    stateをcompleteにする"""
    await env.slot.create(compose=COMPOSE, workspace_path=env.workspace, meta=META)

    run_call = next(c for c in env.docker.calls if c[:2] == ["docker", "run"])
    assert f"{COMPOSE.db_volume}:/data:ro" in run_call
    assert f"{env.backup_dir}:/backup" in run_call
    assert COMPOSE.db_image in run_call
    assert run_call[-6:] == ["tar", "-C", "/data", "-cf", "/backup/db_data.tar", "."]
    assert ["docker", "tag", COMPOSE.redmine_image, BACKUP_TAG] in env.docker.calls
    # dockerの操作中はin_progress
    assert set(env.docker.states) == {"in_progress"}

    meta = _meta(env.backup_dir)
    assert meta["state"] == "complete"
    assert meta["image"] == COMPOSE.redmine_image
    assert meta["image_backup_tag"] == BACKUP_TAG
    for key, value in META.items():
        assert meta[key] == value

    with tarfile.open(env.backup_dir / "workspace_files.tar") as tar:
        names = set(tar.getnames())
    assert {"plugins/foo/init.rb", "plugins/foo/lib/foo.rb", ".rdc_plugins/foo", ".rdc_state", "Gemfile.lock"} <= names
    assert not any(n.startswith(("files", "log")) for n in names)


async def test_helper_containers_are_labeled_with_project(env) -> None:
    """[OPB-REQ-F0814, F0821] 作成・復元のヘルパーコンテナには、中止時・起動時に探して削除できるよう
    `opbase.plugin_reflect.project=<project>`のラベルを付ける"""
    await env.slot.create(compose=COMPOSE, workspace_path=env.workspace, meta=META)
    await env.slot.restore(compose=COMPOSE, workspace_path=env.workspace)

    run_calls = [c for c in env.docker.calls if c[:2] == ["docker", "run"]]
    assert len(run_calls) == 2
    for call in run_calls:
        assert "--label" in call
        i = call.index("--label")
        assert call[i + 1] == f"opbase.plugin_reflect.project={COMPOSE.project}"


async def test_create_skips_missing_workspace_entries(env) -> None:
    """[OPB-REQ-F0816] 対象のパスのうち存在しないもの（Gemfile.lock等）は含めずに作成する"""
    (env.workspace / "Gemfile.lock").unlink()
    await env.slot.create(compose=COMPOSE, workspace_path=env.workspace, meta=META)
    with tarfile.open(env.backup_dir / "workspace_files.tar") as tar:
        assert "Gemfile.lock" not in tar.getnames()
    assert _meta(env.backup_dir)["state"] == "complete"


async def test_create_refuses_when_db_only_is_running(env, monkeypatch) -> None:
    """[OPB-REQ-F0816] 異常系: Redmineが停止していてもDBが動いていれば、DBボリュームを複製できない
    ためバックアップを作成しない（すべてのコンテナの停止を確認する）"""
    monkeypatch.setattr(plugin_reflect, "detect_running", AsyncMock(return_value=False))
    monkeypatch.setattr(plugin_reflect, "detect_any_running", AsyncMock(return_value=True))
    with pytest.raises(BackupError):
        await env.slot.create(compose=COMPOSE, workspace_path=env.workspace, meta=META)
    assert not any(c[:2] == ["docker", "run"] for c in env.docker.calls)


async def test_create_refuses_when_slot_not_empty(env) -> None:
    """[OPB-REQ-F0816, F0819] 異常系: 保管領域が空でなければ作成しない（1世代分のみ）"""
    (env.backup_dir / "metadata.json").write_text(json.dumps(dict(META, state="complete")), encoding="utf-8")
    with pytest.raises(BackupExistsError):
        await env.slot.create(compose=COMPOSE, workspace_path=env.workspace, meta=META)
    assert env.docker.calls == []


async def test_create_failure_leaves_in_progress(env) -> None:
    """[OPB-REQ-F0816] 異常系: DBボリュームの書き出しに失敗した場合はBackupErrorとし、
    stateはcompleteにしない"""
    env.docker.fail_prefix = ["docker", "run"]
    with pytest.raises(BackupError):
        await env.slot.create(compose=COMPOSE, workspace_path=env.workspace, meta=META)
    assert _meta(env.backup_dir)["state"] == "in_progress"


# ---- restore ----


async def _create_then_modify(env) -> dict[str, str]:  # noqa: ANN001
    before = _snapshot(env.workspace)
    await env.slot.create(compose=COMPOSE, workspace_path=env.workspace, meta=META)
    env.docker.calls.clear()
    env.docker.states.clear()
    # 反映で変わった状態を模す: fooを更新し、barを追加し、.rdc_state・Gemfile.lockを書き換える
    (env.workspace / "plugins" / "foo" / "init.rb").write_text("# foo v2\n", encoding="utf-8")
    (env.workspace / "plugins" / "foo" / "lib" / "foo.rb").unlink()
    (env.workspace / "plugins" / "bar").mkdir()
    (env.workspace / "plugins" / "bar" / "init.rb").write_text("# bar\n", encoding="utf-8")
    (env.workspace / ".rdc_plugins" / "bar").write_text("url=https://example.com/bar\n", encoding="utf-8")
    (env.workspace / ".rdc_state").write_text("check_status=pending\n", encoding="utf-8")
    (env.workspace / "Gemfile.lock").write_text("GEM\n  specs:\n    bar (1.0)\n", encoding="utf-8")
    return before


async def test_restore_returns_workspace_db_and_image_to_backup(env) -> None:
    """[OPB-REQ-F0817] 正常系: plugins/・.rdc_plugins/を削除してから展開し直し、DBボリュームを
    空にしてから書き戻し、退避用のタグを元のイメージ名へ付け直す"""
    before = await _create_then_modify(env)
    await env.slot.restore(compose=COMPOSE, workspace_path=env.workspace)

    assert _snapshot(env.workspace) == before
    run_call = next(c for c in env.docker.calls if c[:2] == ["docker", "run"])
    assert f"{COMPOSE.db_volume}:/data" in run_call
    assert f"{COMPOSE.db_volume}:/data:ro" not in run_call
    assert COMPOSE.db_image in run_call
    assert "/backup/db_data.tar" in run_call[-1]
    assert ["docker", "tag", BACKUP_TAG, COMPOSE.redmine_image] in env.docker.calls
    # 復元中はrestoring
    assert set(env.docker.states) == {"restoring"}


async def test_restore_refuses_incomplete_backup(env) -> None:
    """[OPB-REQ-F0817] 異常系: 完了していないバックアップからは復元しない"""
    (env.backup_dir / "metadata.json").write_text(json.dumps(dict(META, state="in_progress")), encoding="utf-8")
    with pytest.raises(BackupError):
        await env.slot.restore(compose=COMPOSE, workspace_path=env.workspace)
    assert env.docker.calls == []


async def test_restore_failure_raises_backup_error(env) -> None:
    """[OPB-REQ-F0817] 異常系: DBボリュームの書き戻しに失敗した場合はBackupError"""
    await _create_then_modify(env)
    env.docker.fail_prefix = ["docker", "run"]
    with pytest.raises(BackupError):
        await env.slot.restore(compose=COMPOSE, workspace_path=env.workspace)


def _malicious_tar(path: Path, kind: str) -> None:
    with tarfile.open(path, "w") as tar:
        if kind == "parent":
            data = b"evil"
            info = tarfile.TarInfo("../evil.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        elif kind == "absolute":
            data = b"evil"
            info = tarfile.TarInfo(str(path.parent.parent / "abs-evil.txt"))
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        elif kind == "symlink":
            info = tarfile.TarInfo("plugins/link")
            info.type = tarfile.SYMTYPE
            info.linkname = "../../outside"
            tar.addfile(info)
            data = b"evil"
            info = tarfile.TarInfo("plugins/link/evil.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


@pytest.mark.parametrize("kind", ["parent", "absolute", "symlink"])
async def test_restore_rejects_paths_outside_workspace(env, tmp_path: Path, kind: str) -> None:
    """[OPB-REQ-F0817] 異常系: workspace_files.tarのメンバーがワークスペースの外を指す場合は
    展開せずBackupErrorとする（6.3節）"""
    (tmp_path / "outside").mkdir()
    (env.backup_dir / "metadata.json").write_text(
        json.dumps(dict(META, state="complete", image=COMPOSE.redmine_image, image_backup_tag=BACKUP_TAG)),
        encoding="utf-8",
    )
    (env.backup_dir / "db_data.tar").write_bytes(b"dummy")
    _malicious_tar(env.backup_dir / "workspace_files.tar", kind)

    with pytest.raises(BackupError):
        await env.slot.restore(compose=COMPOSE, workspace_path=env.workspace)
    assert not (tmp_path / "evil.txt").exists()
    assert not (tmp_path / "abs-evil.txt").exists()
    assert not (tmp_path / "outside" / "evil.txt").exists()


# ---- discard ----


async def test_discard_removes_tag_and_files(env) -> None:
    """[OPB-REQ-F0816] 退避用のタグを外し、保管領域のファイルをすべて削除する（領域自体は残す）"""
    await env.slot.create(compose=COMPOSE, workspace_path=env.workspace, meta=META)
    env.docker.calls.clear()
    await env.slot.discard()

    assert env.docker.calls == [["docker", "image", "rm", BACKUP_TAG]]
    assert env.backup_dir.is_dir()
    assert list(env.backup_dir.iterdir()) == []
    assert env.slot.residual() is None


async def test_discard_ignores_tag_removal_failure(env) -> None:
    """[OPB-REQ-F0816] 退避用のタグが無い等でタグの削除に失敗しても、ファイルは削除する"""
    (env.backup_dir / "metadata.json").write_text(
        json.dumps(dict(META, state="in_progress", image_backup_tag=BACKUP_TAG)), encoding="utf-8"
    )
    env.docker.fail_prefix = ["docker", "image", "rm"]
    await env.slot.discard()
    assert list(env.backup_dir.iterdir()) == []


async def test_discard_with_unreadable_metadata_removes_files_without_docker(env) -> None:
    """[OPB-REQ-F0819] metadata.jsonが読めない場合も、ファイルを削除する（タグは分からないため
    dockerは呼ばない）"""
    (env.backup_dir / "metadata.json").write_text("{broken", encoding="utf-8")
    (env.backup_dir / "db_data.tar").write_bytes(b"partial")
    await env.slot.discard()
    assert env.docker.calls == []
    assert list(env.backup_dir.iterdir()) == []
