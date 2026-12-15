"""プラグインの予約の反映ジョブ（PluginReflectJob）とバックアップの保管領域（BackupSlot）

backendから受け取った予約（追加・更新・削除）を、RDCのコマンドとdockerで順に実行する。反映前に
DBのデータとプラグイン構成をバックアップし、バックアップの完了後に失敗・中止した場合は反映前の
状態へ復元する（1G-DESIGN-plugin-management.md 4節・7.6節）。

コマンドはすべて引数リストで実行し、シェルを経由しない（6.3節）。

対応要件: OPB-REQ-F0811, F0812, F0814, F0815, F0816, F0817, F0818, F0819, F0820
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import tarfile
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from opbase_agent import rdc_runner

#: このopbase-agent版が前提とするRDCの下限バージョン。`agent/install.sh`の
#: `RDC_PINNED_VERSION`と同じ値にする（1G-DESIGN-plugin-management.md 4.5節）
MIN_RDC_VERSION = "v0.9.8d"

#: 反映前のバックアップに使う、Redmineイメージの退避用タグ
BACKUP_IMAGE_TAG = "opbase-backup"

#: バックアップ先の空き容量の確認で、DBボリュームとワークスペースのファイルの合計に加える余裕分
BACKUP_SPACE_MARGIN_BYTES = 1 * 1024**3

#: 失敗したコマンドの出力として保持する行数（新規作成と同じ）
OUTPUT_TAIL_LINES = 200

#: ステップ名（画面表示。4.1節・4.3節）
STEP_STOP = "docker compose stop"
STEP_BACKUP = "バックアップ（DB・プラグイン構成）"
STEP_BUILD = "docker compose build"
STEP_MIGRATE = "migrate"
STEP_UP = "docker compose up -d"
STEP_CHECK = "check"
#: 反映前に停止していた場合の、checkのための一時的な起動とcheck後の停止（4.1節）
STEP_UP_TEMPORARY = "docker compose up -d（checkのため一時的に起動）"
STEP_STOP_AFTER_CHECK = "docker compose stop（反映前の停止状態に戻す）"
STEP_DISCARD = "バックアップ破棄"
STEP_ROLLBACK = "ロールバック（DB・プラグイン構成を反映前へ復元）"
STEP_RESTART = "docker compose up -d（反映前の状態で再起動）"


def _describe_reservation(r: dict) -> str:
    """処理ログ用の予約の表記（6節の規則で検証済みの値のみ）"""
    text = f"{r.get('kind')} {r.get('name')}"
    if r.get("ref"):
        text += f" (ref={r['ref']})"
    if r.get("url"):
        text += f" url={r['url']}"
    return text


def step_remove(name: str) -> str:
    return f"remove-plugin {name}"


def step_add(name: str) -> str:
    return f"add-plugin {name}"


def step_update(name: str) -> str:
    return f"add-plugin {name}（更新）"


class BackupError(RuntimeError):
    """バックアップの作成・復元・破棄に失敗した"""


class BackupExistsError(BackupError):
    """保管領域が空でない（残存バックアップがある）ためバックアップを作成できない"""


@dataclass(frozen=True)
class ComposeInfo:
    """`docker compose config --format json`から取得した、バックアップに必要な情報"""

    project: str
    db_volume: str
    db_image: str
    redmine_image: str


def rdc_env() -> dict[str, str]:
    """RDCを実行する際の環境変数。`GIT_ALLOW_PROTOCOL=https`を付ける（6.3節）"""
    return dict(os.environ, GIT_ALLOW_PROTOCOL="https")


#: 1行の読み取りの上限。超えた行は省略する（パイプの読み取りを止めないため）
_READ_LIMIT = 1024 * 1024


async def _drain(stream: asyncio.StreamReader | None, output_tail: deque[str]) -> None:
    if stream is None:
        return
    while True:
        try:
            line = await stream.readline()
        except ValueError:
            output_tail.append("（長すぎる行を省略しました）")
            continue
        if not line:
            return
        output_tail.append(line.decode("utf-8", errors="replace").rstrip("\r\n"))


async def run_command(
    argv: list[str],
    *,
    cwd: Path,
    env: dict | None,
    output_tail: deque[str],
    on_spawn: Callable[[asyncio.subprocess.Process], None] | None = None,
) -> int:
    """argvを新しいセッション（プロセスグループ）で実行し、終了コードを返す。

    標準出力・標準エラー出力を1行ずつ`output_tail`へ流す。起動直後に`on_spawn(process)`を
    呼ぶ（中止時に、呼び出し元がプロセスグループへシグナルを送るため）。
    """
    process = await asyncio.create_subprocess_exec(
        *[str(a) for a in argv],
        cwd=str(cwd),
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
        limit=_READ_LIMIT,
    )
    if on_spawn is not None:
        on_spawn(process)
    await asyncio.gather(_drain(process.stdout, output_tail), _drain(process.stderr, output_tail))
    return await process.wait()


def _killpg(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


async def terminate_process_group(
    process: asyncio.subprocess.Process, *, grace_seconds: float = 10.0
) -> None:
    """プロセスグループ全体へSIGTERMを送り、grace_seconds以内に終了しなければSIGKILLを送る"""
    # start_new_session=Trueで起動しているため、プロセスグループIDはpidと同じ
    _killpg(process.pid, signal.SIGTERM)
    try:
        await asyncio.wait_for(asyncio.shield(process.wait()), timeout=grace_seconds)
    except asyncio.TimeoutError:
        _killpg(process.pid, signal.SIGKILL)


async def _capture(argv: list[str], *, cwd: Path) -> tuple[int, str]:
    """コマンドを実行し、終了コードと出力全体を返す（出力を解釈する呼び出し用）"""
    output: deque[str] = deque()
    code = await run_command(argv, cwd=cwd, env=None, output_tail=output)
    return code, "\n".join(output)


async def load_compose_info(workspace_path: Path) -> ComposeInfo:
    """ワークスペースで`docker compose config --format json`を実行してComposeInfoを返す。
    取得・解釈できない場合はBackupError"""
    try:
        code, output = await _capture(
            ["docker", "compose", "config", "--format", "json"], cwd=workspace_path
        )
    except OSError as e:
        raise BackupError(f"docker compose config を実行できません: {e}") from e
    if code != 0:
        raise BackupError(f"docker compose config に失敗しました: {output[-2000:]}")
    try:
        config = json.loads(output)
        project = config["name"]
        services = config["services"]
        db = services["db"]
        redmine = services["redmine"]
        db_image = db["image"]
        source = next(
            v["source"]
            for v in db.get("volumes", [])
            if isinstance(v, dict) and v.get("type") == "volume" and v.get("source")
        )
        volume_def = (config.get("volumes") or {}).get(source) or {}
        db_volume = volume_def.get("name") or f"{project}_{source}"
        redmine_image = redmine.get("image") or f"{project}-redmine"
    except (ValueError, KeyError, TypeError, AttributeError, StopIteration) as e:
        raise BackupError(f"docker compose の設定を解釈できません: {e!r}") from e
    if not all(isinstance(v, str) and v for v in (project, db_volume, db_image, redmine_image)):
        raise BackupError("docker compose の設定を解釈できません")
    return ComposeInfo(
        project=project, db_volume=db_volume, db_image=db_image, redmine_image=redmine_image
    )


class ContainerCleanupError(RuntimeError):
    """反映のコンテナを削除できない（1G-DESIGN 4.4節）"""


#: 4.2節のヘルパーコンテナに付けるラベルのキー（値はcomposeのプロジェクト名）
HELPER_LABEL = "opbase.plugin_reflect.project"


def _helper_label(compose: ComposeInfo) -> list[str]:
    return ["--label", f"{HELPER_LABEL}={compose.project}"]


async def _container_ids(filters: list[str]) -> list[str]:
    argv = ["docker", "ps", "-aq"]
    for f in filters:
        argv += ["--filter", f]
    try:
        code, output = await _capture(argv, cwd=Path("/"))
    except OSError as e:
        raise ContainerCleanupError(f"docker ps を実行できません: {e}") from e
    if code != 0:
        raise ContainerCleanupError(f"docker ps に失敗しました（終了コード {code}）\n{output[-2000:]}")
    return [line.strip() for line in output.splitlines() if line.strip()]


async def remove_job_containers(compose: ComposeInfo) -> int:
    """4.4節の反映のコンテナ（composeプロジェクトの一時コンテナ・ラベル付きのヘルパーコンテナ）を
    削除し、削除した数を返す。dockerの呼び出しが失敗したらContainerCleanupError"""
    ids = await _container_ids(
        [
            f"label=com.docker.compose.project={compose.project}",
            "label=com.docker.compose.oneoff=True",
        ]
    )
    for cid in await _container_ids([f"label={HELPER_LABEL}={compose.project}"]):
        if cid not in ids:
            ids.append(cid)
    if not ids:
        return 0
    try:
        code, output = await _capture(["docker", "rm", "-f", *ids], cwd=Path("/"))
    except OSError as e:
        raise ContainerCleanupError(f"docker rm を実行できません: {e}") from e
    if code != 0:
        raise ContainerCleanupError(f"docker rm に失敗しました（終了コード {code}）\n{output[-2000:]}")
    return len(ids)


async def cleanup_residual_job_containers(backup_dir: Path) -> None:
    """4.7節の起動時の片付け。残存バックアップがあれば、記録されたワークスペースの反映の
    コンテナを削除する。例外は送出しない"""
    meta_path = Path(backup_dir) / BackupSlot.METADATA
    try:
        if not meta_path.exists():
            return
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        workspace = meta["workspace_path"]
        if not isinstance(workspace, str) or not workspace.startswith("/"):
            raise ValueError("workspace_path")
    except (OSError, ValueError, KeyError, TypeError) as e:
        _log.warning(
            "opbase-agent: residual plugin reflect backup found, but its workspace is unknown; "
            "containers were not cleaned up (%s)",
            e.__class__.__name__,
        )
        return
    try:
        compose = await load_compose_info(Path(workspace))
        removed = await remove_job_containers(compose)
    except Exception as e:  # noqa: BLE001 - 起動を止めないため、失敗はWARNINGに留める
        _log.warning(
            "opbase-agent: failed to clean up plugin reflect containers: workspace=%s (%s)",
            workspace,
            e,
        )
        return
    _log.warning(
        "opbase-agent: residual plugin reflect backup found; removed %d container(s): workspace=%s",
        removed,
        workspace,
    )


async def _compose_running(workspace_path: Path, services: list[str]) -> bool:
    code, output = await _capture(
        ["docker", "compose", "ps", "--status", "running", "-q", *services], cwd=workspace_path
    )
    if code != 0:
        raise BackupError(f"docker compose ps に失敗しました: {output[-2000:]}")
    return any(line.strip() for line in output.splitlines())


async def detect_running(workspace_path: Path) -> bool:
    """Redmineのコンテナ（composeの`redmine`サービス）が動いていればTrue（1G-DESIGN 4.1節の
    「反映前に稼働していた」の判断）"""
    return await _compose_running(workspace_path, ["redmine"])


async def detect_any_running(workspace_path: Path) -> bool:
    """いずれかのコンテナ（Redmine・DB）が動いていればTrue（1G-DESIGN 4.1節の1・4.2節）"""
    return await _compose_running(workspace_path, [])


def backup_tag_for(image: str) -> str:
    """イメージ名（タグ付きでもよい）から、退避用のタグ付きの名前を返す"""
    repo = image.split("@", 1)[0]
    slash = repo.rfind("/")
    colon = repo.rfind(":")
    if colon > slash:
        repo = repo[:colon]
    return f"{repo}:{BACKUP_IMAGE_TAG}"


_VERSION_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)([a-z]?)")


def _parse_version(value: str | None) -> tuple[int, int, int, str] | None:
    if not value:
        return None
    match = _VERSION_RE.fullmatch(value.strip())
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)), match.group(4))


def rdc_version_satisfies(actual: str | None, minimum: str) -> bool:
    """RDCの`--version`のバージョン（例: `v0.9.8b`）が下限以上か"""
    actual_v = _parse_version(actual)
    minimum_v = _parse_version(minimum)
    if actual_v is None or minimum_v is None:
        return False
    return actual_v >= minimum_v


_VERSION_TOKEN_RE = re.compile(r"\bv?\d+\.\d+\.\d+[a-z]?\b")


def _existing_dir(path: Path) -> Path:
    """pathが無ければ、存在する最も近い親ディレクトリを返す（空き容量の計測用）"""
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


async def run_preflight(workspace_path: Path, *, backup_dir: Path, rdc_bin: Path) -> dict:
    """反映の事前チェック（4.5節の6）。

    - docker_available: `docker info`が成功する
    - disk_space_ok: ワークスペースの空き容量が`rdc_runner._DISK_SPACE_THRESHOLD_BYTES`以上
    - backup_space_ok: バックアップ先の空き容量が、DBボリュームの使用量（`docker volume
      inspect`のMountpointを`rdc_runner._du_bytes`で計測）とワークスペースのファイル
      （`BackupSlot.WORKSPACE_ENTRIES`）の合計に`BACKUP_SPACE_MARGIN_BYTES`を加えた量以上
    - rdc_version_ok: `<rdc_bin> --version`の1行目のバージョンが`MIN_RDC_VERSION`以上
    - residual_backup: `BackupSlot(backup_dir).residual()`

    個々の確認の失敗は例外にせず、該当する項目をFalseとして返す。

    `{docker_available, disk_space_ok, backup_space_ok, rdc_version_ok, residual_backup}`を返す。
    """
    workspace_path = Path(workspace_path)
    backup_dir = Path(backup_dir)

    try:
        code, _ = await _capture(["docker", "info"], cwd=workspace_path)
        docker_available = code == 0
    except OSError:
        docker_available = False

    try:
        free = shutil.disk_usage(workspace_path).free
        disk_space_ok = free >= rdc_runner._DISK_SPACE_THRESHOLD_BYTES
    except OSError:
        disk_space_ok = False

    backup_space_ok = False
    try:
        compose = await load_compose_info(workspace_path)
        code, mountpoint = await _capture(
            ["docker", "volume", "inspect", "-f", "{{.Mountpoint}}", compose.db_volume],
            cwd=workspace_path,
        )
        mountpoint = mountpoint.strip()
        if code == 0 and mountpoint:
            needed = await asyncio.to_thread(rdc_runner._du_bytes, mountpoint)
            for entry in BackupSlot.WORKSPACE_ENTRIES:
                path = workspace_path / entry
                if path.exists():
                    needed += await asyncio.to_thread(rdc_runner._du_bytes, str(path))
            needed += BACKUP_SPACE_MARGIN_BYTES
            backup_space_ok = shutil.disk_usage(_existing_dir(backup_dir)).free >= needed
    except (BackupError, OSError, ValueError):
        backup_space_ok = False

    rdc_version_ok = False
    try:
        code, output = await _capture([str(rdc_bin), "--version"], cwd=workspace_path)
        if code == 0 and MIN_RDC_VERSION:
            first = output.splitlines()[0] if output else ""
            match = _VERSION_TOKEN_RE.search(first)
            rdc_version_ok = rdc_version_satisfies(
                match.group(0) if match else None, MIN_RDC_VERSION
            )
    except OSError:
        rdc_version_ok = False

    try:
        residual = BackupSlot(backup_dir).residual()
    except OSError:
        residual = {"display_name": "不明", "host_id": "不明", "created_at": None}

    return {
        "docker_available": docker_available,
        "disk_space_ok": disk_space_ok,
        "backup_space_ok": backup_space_ok,
        "rdc_version_ok": rdc_version_ok,
        "residual_backup": residual,
    }


def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class BackupSlot:
    """システム全体で1世代分のバックアップの保管領域（4.2節）"""

    METADATA = "metadata.json"
    DB_DATA = "db_data.tar"
    WORKSPACE_FILES = "workspace_files.tar"
    #: workspace_files.tarに含めるワークスペース内のパス（存在するもののみ）
    WORKSPACE_ENTRIES = ("plugins", ".rdc_plugins", ".rdc_state", "Gemfile.lock")

    def __init__(self, backup_dir: Path) -> None:
        self.backup_dir = backup_dir

    # ---- metadata.json ----

    def _read_meta(self) -> dict | None:
        try:
            meta = json.loads((self.backup_dir / self.METADATA).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return meta if isinstance(meta, dict) else None

    def _write_meta(self, meta: dict) -> None:
        tmp = self.backup_dir / (self.METADATA + ".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.backup_dir / self.METADATA)

    def _is_empty(self) -> bool:
        if not self.backup_dir.exists():
            return True
        return next(self.backup_dir.iterdir(), None) is None

    def residual(self) -> dict | None:
        """保管領域が空ならNone。空でなければ`{display_name, host_id, created_at}`"""
        if self._is_empty():
            return None
        meta = self._read_meta()
        if meta is not None:
            return {
                "display_name": str(meta.get("display_name") or "不明"),
                "host_id": str(meta.get("host_id") or "不明"),
                "created_at": meta.get("created_at") or _utc_iso(self.backup_dir.stat().st_mtime),
            }
        return {
            "display_name": "不明",
            "host_id": "不明",
            "created_at": _utc_iso(self.backup_dir.stat().st_mtime),
        }

    # ---- docker ----

    async def _docker(self, argv: list[str], *, cwd: Path) -> None:
        tail: deque[str] = deque(maxlen=OUTPUT_TAIL_LINES)
        try:
            code = await run_command(argv, cwd=cwd, env=None, output_tail=tail)
        except OSError as e:
            raise BackupError(f"{' '.join(argv[:3])} を実行できません: {e}") from e
        if code != 0:
            raise BackupError(f"{' '.join(argv[:3])} に失敗しました（終了コード {code}）\n" + "\n".join(tail))

    # ---- 作成 ----

    def _write_workspace_tar(self, workspace_path: Path) -> None:
        with tarfile.open(self.backup_dir / self.WORKSPACE_FILES, "w") as tar:
            for entry in self.WORKSPACE_ENTRIES:
                path = workspace_path / entry
                if path.exists() or path.is_symlink():
                    tar.add(str(path), arcname=entry)

    async def create(self, *, compose: ComposeInfo, workspace_path: Path, meta: dict) -> None:
        """バックアップを作成する。完了時に`metadata.json`の`state`を`complete`にする"""
        if not self._is_empty():
            raise BackupExistsError("保管領域にバックアップが残っています")
        self.backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        image_backup_tag = backup_tag_for(compose.redmine_image)
        record = dict(meta)
        record.update(
            state="in_progress", image=compose.redmine_image, image_backup_tag=image_backup_tag
        )
        self._write_meta(record)

        if await detect_any_running(workspace_path):
            raise BackupError("コンテナが停止していないため、バックアップを作成できません")
        await self._docker(
            [
                "docker", "run", "--rm", *_helper_label(compose),
                "-v", f"{compose.db_volume}:/data:ro",
                "-v", f"{self.backup_dir}:/backup",
                compose.db_image,
                "tar", "-C", "/data", "-cf", f"/backup/{self.DB_DATA}", ".",
            ],
            cwd=workspace_path,
        )
        try:
            await asyncio.to_thread(self._write_workspace_tar, workspace_path)
        except (OSError, tarfile.TarError) as e:
            raise BackupError(f"ワークスペースのファイルを書き出せません: {e}") from e
        await self._docker(
            ["docker", "tag", compose.redmine_image, image_backup_tag], cwd=workspace_path
        )
        record["state"] = "complete"
        self._write_meta(record)

    # ---- 復元 ----

    def _check_workspace_tar(self, workspace_path: Path) -> None:
        """展開前に、すべてのメンバーがワークスペースの配下に収まることを確かめる（6.3節）"""
        dest = str(workspace_path.resolve())
        with tarfile.open(self.backup_dir / self.WORKSPACE_FILES) as tar:
            for member in tar.getmembers():
                tarfile.data_filter(member, dest)
                top = member.name.removeprefix("./").split("/", 1)[0]
                if top not in self.WORKSPACE_ENTRIES:
                    raise BackupError(f"想定外のパスが含まれています: {member.name}")

    def _restore_workspace_files(self, workspace_path: Path) -> None:
        for entry in self.WORKSPACE_ENTRIES:
            path = workspace_path / entry
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
        with tarfile.open(self.backup_dir / self.WORKSPACE_FILES) as tar:
            tar.extractall(str(workspace_path), filter="data")

    async def restore(self, *, compose: ComposeInfo, workspace_path: Path) -> None:
        """DBボリュームとワークスペースのファイル、Redmineイメージを反映前へ戻す"""
        meta = self._read_meta()
        if meta is None or meta.get("state") not in ("complete", "restoring"):
            raise BackupError("完了したバックアップがありません")
        try:
            await asyncio.to_thread(self._check_workspace_tar, workspace_path)
        except (OSError, tarfile.TarError) as e:
            raise BackupError(f"workspace_files.tar を展開できません: {e}") from e

        meta["state"] = "restoring"
        self._write_meta(meta)

        await self._docker(
            [
                "docker", "run", "--rm", *_helper_label(compose),
                "-v", f"{compose.db_volume}:/data",
                "-v", f"{self.backup_dir}:/backup",
                compose.db_image,
                "sh", "-c",
                f"find /data -mindepth 1 -delete && tar -C /data -xf /backup/{self.DB_DATA}",
            ],
            cwd=workspace_path,
        )
        try:
            await asyncio.to_thread(self._restore_workspace_files, workspace_path)
        except (OSError, tarfile.TarError) as e:
            raise BackupError(f"ワークスペースのファイルを復元できません: {e}") from e
        image = meta.get("image") or compose.redmine_image
        image_backup_tag = meta.get("image_backup_tag") or backup_tag_for(image)
        await self._docker(["docker", "tag", image_backup_tag, image], cwd=workspace_path)

    # ---- 破棄 ----

    def _remove_files(self) -> None:
        if not self.backup_dir.exists():
            return
        for path in self.backup_dir.iterdir():
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()

    async def discard(self) -> None:
        """退避用のタグを外し、保管領域のファイルをすべて削除する"""
        meta = self._read_meta()
        tag = meta.get("image_backup_tag") if meta else None
        if isinstance(tag, str) and tag:
            try:
                await self._docker(["docker", "image", "rm", tag], cwd=self.backup_dir)
            except BackupError as e:
                _log.warning("退避用のタグを削除できませんでした（続行します）: %s", e)
        await asyncio.to_thread(self._remove_files)


_log = logging.getLogger(__name__)

_DONE = "done"
_IN_PROGRESS = "in_progress"
_PENDING = "pending"
_FAILED = "failed"


class _StepFailed(Exception):
    """ステップの失敗。detailは利用者へ示す出力"""

    def __init__(self, detail: str | None) -> None:
        super().__init__(detail)
        self.detail = detail


class PluginReflectJob:
    """予約の反映ジョブ（4.1節〜4.4節）"""

    def __init__(
        self,
        *,
        workspace_path: str,
        display_name: str,
        host_id: str,
        reservations: list[dict],
        was_running: bool,
        backup_dir: Path,
        rdc_bin: Path,
    ) -> None:
        self.workspace_path = Path(workspace_path)
        self.display_name = display_name
        self.host_id = host_id
        self.reservations = list(reservations)
        self.was_running = was_running
        self.backup_dir = backup_dir
        self.rdc_bin = rdc_bin

        self._status = "running"
        self._steps: list[dict] = []
        self._message: str | None = None
        self._detail: str | None = None
        self._restored = False
        self._restoring = False
        self._cancel_requested = False
        self._cancel_reason: str | None = None
        #: 直近に実行したコマンドの終了コード（処理ログ用。4.8節）
        self._last_exit_code: int | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._terminate_task: asyncio.Task | None = None
        self._compose: ComposeInfo | None = None
        self._slot: BackupSlot | None = None
        # 復元の各ステップの失敗時の出力（_finish_failureでmessage・detailを決める）
        self._restore_failed_detail: str | None = None
        self._cleanup_failed_detail: str | None = None
        self._restart_failed_detail: str | None = None
        self._discard_failed_detail: str | None = None

    # ---- 公開 ----

    def request_cancel(self, *, reason: str | None = None) -> bool:
        """中止を要求する。受け付けた場合True（復元中・終了後はFalse）。reasonを渡すと、終了時の
        messageの先頭を「反映を中止しました。」の代わりにreasonとする（4.7節の打ち切り）"""
        if self._status != "running" or self._restoring or self._cancel_requested:
            return False
        self._cancel_requested = True
        self._cancel_reason = reason
        process = self._process
        if process is not None and process.returncode is None:
            self._terminate_task = asyncio.create_task(terminate_process_group(process))
        return True

    def status_dict(self) -> dict:
        """`{status, steps, message, detail, restored, was_running}`"""
        return {
            "status": self._status,
            "steps": [dict(s) for s in self._steps],
            "message": self._message,
            "detail": self._detail,
            "restored": self._restored,
            "was_running": self.was_running,
        }

    async def run(self) -> None:
        _log.info(
            "plugin reflect started: workspace=%s display_name=%s was_running=%s reservations=[%s]",
            self.workspace_path,
            self.display_name,
            self.was_running,
            ", ".join(_describe_reservation(r) for r in self.reservations),
        )
        try:
            await self._run()
        except Exception as e:  # noqa: BLE001 - 想定外の例外でもジョブを終了状態にする
            _log.exception("plugin reflect job crashed")
            self._status = "failed"
            self._message = self._message or "反映中に想定外のエラーが発生しました。"
            self._detail = self._detail or repr(e)
        finally:
            self._process = None
            _log.info(
                "plugin reflect finished: status=%s restored=%s message=%s",
                self._status,
                self._restored,
                self._message,
            )

    # ---- ステップの組み立て ----

    def _ordered_reservations(self) -> list[dict]:
        deletes = [r for r in self.reservations if r["kind"] == "delete"]
        others = [r for r in self.reservations if r["kind"] != "delete"]
        return deletes + others

    def _rdc(self, *args: str) -> list[str]:
        return [str(self.rdc_bin), *args]

    def _reservation_step(self, r: dict) -> tuple[str, list[str]]:
        name = r["name"]
        if r["kind"] == "delete":
            return step_remove(name), self._rdc("remove-plugin", name, "--force")
        argv = self._rdc("add-plugin", r["url"], "--name", name)
        if r.get("ref"):
            argv += ["--ref", r["ref"]]
        if r["kind"] == "update":
            return step_update(name), argv + ["--force"]
        return step_add(name), argv

    def _add_step(self, name: str, *, rollback: bool = False) -> dict:
        step = {"name": name, "state": _PENDING, "rollback": rollback}
        self._steps.append(step)
        return step

    # ---- 実行 ----

    def _on_spawn(self, process: asyncio.subprocess.Process) -> None:
        self._process = process
        if self._cancel_requested and not self._restoring and self._terminate_task is None:
            self._terminate_task = asyncio.create_task(terminate_process_group(process))

    async def _command(self, argv: list[str], *, rdc: bool) -> None:
        """コマンドを実行する。失敗したら_StepFailed（detailは出力の末尾）"""
        tail: deque[str] = deque(maxlen=OUTPUT_TAIL_LINES)
        try:
            code = await run_command(
                argv,
                cwd=self.workspace_path,
                env=rdc_env() if rdc else None,
                output_tail=tail,
                on_spawn=self._on_spawn,
            )
        except OSError as e:
            raise _StepFailed(f"{argv[0]} を実行できません: {e}") from e
        finally:
            self._process = None
            self._terminate_task = None
        self._last_exit_code = code
        if code != 0:
            raise _StepFailed("\n".join(tail))

    async def _execute(self, step: dict, action) -> None:  # noqa: ANN001
        """stepを実行中にしてactionを実行する。失敗・中止はstepをfailedにして_StepFailed"""
        step["state"] = _IN_PROGRESS
        self._last_exit_code = None
        started = time.monotonic()
        _log.info("plugin reflect step started: %s", step["name"])
        try:
            await action()
        except _StepFailed:
            self._finish_step(step, _FAILED, started)
            raise
        except Exception as e:  # noqa: BLE001
            self._finish_step(step, _FAILED, started)
            raise _StepFailed(str(e) or repr(e)) from e
        if self._cancel_requested and not self._restoring:
            self._finish_step(step, _FAILED, started)
            raise _StepFailed(None)
        self._finish_step(step, _DONE, started)

    def _finish_step(self, step: dict, state: str, started: float) -> None:
        """ステップの状態を確定し、処理ログを出す（4.8節）"""
        step["state"] = state
        exit_code = ""
        if state == _FAILED and self._last_exit_code not in (None, 0):
            exit_code = f" exit_code={self._last_exit_code}"
        _log.info(
            "plugin reflect step finished: %s result=%s%s elapsed=%.1fs",
            step["name"],
            state,
            exit_code,
            time.monotonic() - started,
        )

    def _check_cancel(self) -> None:
        if self._cancel_requested:
            raise _StepFailed(None)

    async def _run(self) -> None:
        stop = ["docker", "compose", "stop"]
        up = ["docker", "compose", "up", "-d"]

        actual = await detect_running(self.workspace_path)
        if actual != self.was_running:
            _log.info("was_running mismatch: given=%s actual=%s", self.was_running, actual)
        self.was_running = actual

        # DBだけが動いている場合も、バックアップの前にすべてのコンテナを止める（4.1節の1）
        any_running = self.was_running or await detect_any_running(self.workspace_path)
        step_stop = self._add_step(STEP_STOP) if any_running else None
        step_backup = self._add_step(STEP_BACKUP)
        plan: list[tuple[dict, list[str]]] = []
        for r in self._ordered_reservations():
            name, argv = self._reservation_step(r)
            plan.append((self._add_step(name), argv))
        step_build = self._add_step(STEP_BUILD)
        step_migrate = self._add_step(STEP_MIGRATE)
        # 停止中だった場合は、checkのための一時的な起動とcheck後の停止を独立したステップにする（4.1節）
        step_up = self._add_step(STEP_UP if self.was_running else STEP_UP_TEMPORARY)
        step_check = self._add_step(STEP_CHECK)
        step_stop_after = None if self.was_running else self._add_step(STEP_STOP_AFTER_CHECK)
        step_discard = self._add_step(STEP_DISCARD)

        self._slot = BackupSlot(self.backup_dir)

        # ---- バックアップ完了前（ステップ1・2） ----
        backup_started = False
        try:
            if step_stop is not None:
                await self._execute(step_stop, lambda: self._command(stop, rdc=False))
            self._check_cancel()

            async def _backup() -> None:
                nonlocal backup_started
                self._compose = await load_compose_info(self.workspace_path)
                backup_started = True
                await self._slot.create(
                    compose=self._compose,
                    workspace_path=self.workspace_path,
                    meta={
                        "workspace_path": str(self.workspace_path),
                        "host_id": self.host_id,
                        "display_name": self.display_name,
                        "created_at": _now_iso(),
                        "was_running": self.was_running,
                    },
                )

            await self._execute(step_backup, _backup)
        except _StepFailed as e:
            failed = self._failed_step_name()
            await self._recover_before_backup(discard_partial=backup_started)
            self._finish_failure(failed, e.detail, restored=False)
            return

        # ---- バックアップ完了後（ステップ3〜10） ----
        try:
            for step, argv in plan:
                await self._execute(step, lambda argv=argv: self._command(argv, rdc=True))
            await self._execute(step_build, lambda: self._command(["docker", "compose", "build"], rdc=False))
            await self._execute(step_migrate, lambda: self._command(self._rdc("migrate"), rdc=True))
            await self._execute(step_up, lambda: self._command(up, rdc=False))

            await self._execute(step_check, lambda: self._command(self._rdc("check"), rdc=True))
            if step_stop_after is not None:
                await self._execute(step_stop_after, lambda: self._command(stop, rdc=False))
            await self._execute(step_discard, self._slot.discard)
        except _StepFailed as e:
            failed = self._failed_step_name()
            ok = await self._recover_after_backup()
            self._finish_failure(failed, e.detail, restored=ok)
            return

        self._status = "succeeded"

    def _failed_step_name(self) -> str | None:
        for step in self._steps:
            if step["state"] == _FAILED and not step["rollback"]:
                return step["name"]
        return None

    async def _recover_before_backup(self, *, discard_partial: bool) -> None:
        """バックアップ完了前の失敗・中止: 作りかけのバックアップを破棄し、稼働中だったなら起動する"""
        self._restoring = True
        if discard_partial:
            try:
                await remove_job_containers(self._compose)
            except Exception as e:  # noqa: BLE001
                # 残ったコンテナがバックアップの領域へ書き込むおそれがあるため、作りかけの
                # バックアップを残し、起動もしない（4.3節）
                _log.warning("failed to remove plugin reflect containers: %s", e)
                self._cleanup_failed_detail = str(e) or repr(e)
                return
            try:
                await self._slot.discard()
            except Exception:  # noqa: BLE001
                _log.exception("failed to discard partial backup")
        if self.was_running:
            step = self._add_step(STEP_RESTART, rollback=True)
            try:
                await self._execute(step, lambda: self._command(["docker", "compose", "up", "-d"], rdc=False))
            except _StepFailed as e:
                self._restart_failed_detail = e.detail

    async def _recover_after_backup(self) -> bool:
        """バックアップ完了後の失敗・中止: 復元→（稼働中だったなら）再起動→破棄。
        復元に成功したらTrue。復元自体に失敗した場合は、バックアップを残してFalse"""
        self._restoring = True
        step_rollback = self._add_step(STEP_ROLLBACK, rollback=True)
        step_restart = self._add_step(STEP_RESTART, rollback=True) if self.was_running else None
        step_discard = self._add_step(STEP_DISCARD, rollback=True)

        async def _rollback() -> None:
            await remove_job_containers(self._compose)
            await self._command(["docker", "compose", "stop"], rdc=False)
            await self._slot.restore(compose=self._compose, workspace_path=self.workspace_path)

        try:
            await self._execute(step_rollback, _rollback)
        except _StepFailed as e:
            self._restore_failed_detail = e.detail
            return False
        self._restored = True
        if step_restart is not None:
            try:
                await self._execute(step_restart, lambda: self._command(["docker", "compose", "up", "-d"], rdc=False))
            except _StepFailed as e:
                self._restart_failed_detail = e.detail
        try:
            await self._execute(step_discard, self._slot.discard)
        except _StepFailed as e:
            self._discard_failed_detail = e.detail
        return True

    def _cancel_head(self) -> str:
        """中止時のmessageの先頭。4.7節の打ち切りでは、その理由"""
        return self._cancel_reason or "反映を中止しました。"

    def _finish_failure(self, failed_step: str | None, detail: str | None, *, restored: bool) -> None:
        cancelled = self._cancel_requested
        self._restored = restored
        if self._cleanup_failed_detail is not None:
            self._status = "failed"
            head = self._cancel_head() if cancelled else f"「{failed_step}」で失敗しました。"
            self._message = (
                head
                + "反映のコンテナを削除できなかったため、作りかけのバックアップを残しました。"
                "インスタンスの状態を手作業で確認してください。"
            )
            self._detail = self._cleanup_failed_detail
            return
        if any(s["rollback"] and s["name"] == STEP_ROLLBACK and s["state"] == _FAILED for s in self._steps):
            self._status = "failed"
            head = self._cancel_head() if cancelled else f"「{failed_step}」で失敗しました。"
            self._message = (
                head
                + "反映前の状態への復元にも失敗しました。バックアップは残してあります。"
                "インスタンスの状態を手作業で確認してください。"
            )
            self._detail = self._restore_failed_detail or detail
            return

        self._status = "cancelled" if cancelled else "failed"
        if cancelled:
            head = self._cancel_head()
        else:
            head = f"「{failed_step}」で失敗しました。"
        if self._restart_failed_detail is not None:
            tail = "反映前の状態に戻しましたが、起動に失敗しました。"
            extra = self._restart_failed_detail
        elif self._discard_failed_detail is not None:
            tail = "反映前の状態に戻しましたが、バックアップの破棄に失敗しました。"
            extra = self._discard_failed_detail
        else:
            tail = "反映前の状態に戻しました。"
            extra = None
        self._message = head + tail
        self._detail = detail if detail is not None else extra
