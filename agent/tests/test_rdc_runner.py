"""RdcRunner (opbase_agent.rdc_runner) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】

    class RdcRunnerError(RuntimeError): ...
    def run_info(workspace_path: str) -> dict: ...

`activate-workspace-tool.sh`をsourceしてから`redmine-docker-workspace info --json`を
subprocess実行し、標準出力をJSONパースして返す（20-DESIGN-INTERNAL.md「#### RdcRunner」）。
実RDC・実subprocessには依存せず、`subprocess.run`をmonkeypatchしてテストする
（20-DESIGN-INTERNAL.md「opbase-agent側のテストはRdcRunnerのsubprocessモックで完結させる」）。

対応要件: (11-DESIGN-registry-and-opbase-agent.md 1節)

---

【インスタンス作成機能で新設（20-DESIGN-INTERNAL.md「内部設計（追加6）」
#### rdc_runner.py（opbase-agent側、既存拡張）」参照。STEP3着手時の横断チェックで
run_auto()の戻り値をタプルへ修正した経緯はdesign_log.md 2026-08-29 18:25エントリ参照）】

    def run_preflight_check(workspace_path: str, rdc_clone_path: str) -> dict: ...
        # {"directory_available": bool, "writable": bool, "rdc_clone_available": bool,
        #  "disk_space_ok": bool, "docker_daemon_ok": bool, "disk_free_bytes": int} を返す。
        # disk_space_okのしきい値は10GiB（2026-09-01変更、旧5GiBは低すぎるとの指摘で
        # 見直し）。disk_free_bytesは実測の空き容量バイト数（2026-09-01追加、backend側の
        # エラーメッセージへ実測値を埋め込むために使う）。
        # directory_availableは「ディレクトリが存在しない」か「存在してもRDCのclean済み
        # 状態（.rdc_stateの内容が"clean_status=done"）」のいずれかでTrueとなる
        # （[OPB-REQ-F0709](a), 2026-09-01修正。RDCのcleanはディレクトリ自体を意図的に
        # 残す仕様のため、旧ロジック（存在しないことのみを条件とする）では[OPB-REQ-F0706]の
        # 「クリア後に同じ内容で再度作成開始できる」と矛盾していた）。

    async def run_auto(rdc_clone_path: str, workspace_path: str, *, base_image: str,
                        relative_url_root: str, include_solidqueue_plugin: bool
                        ) -> tuple[asyncio.subprocess.Process, deque[str]]: ...
        # asyncio.create_subprocess_exec()で
        # "{rdc_clone_path}/bin/redmine-docker-workspace auto --target {workspace_path}
        #  --base-image {base_image} --fresh-db --relative-url-root {relative_url_root}
        #  [--add-plugin https://github.com/nishidayuya/redmine_solid_queue#v1.0.0]"
        # を起動し、await asyncio.create_subprocess_exec自体は必要（プロセス生成自体は
        # 待つが、プロセスの終了は待たない）。output_tail=deque(maxlen=200)を生成し、
        # _drain_output()をasyncio.create_task()で並行起動してから
        # (process, output_tail)を返す。

    def _drain_output(process, output_tail) -> None:  # private, asyncio.create_task経由
        # process.stdout/process.stderrを1行ずつ非同期に読み取りoutput_tailへ追記する。

    def parse_failed_step(output_tail) -> str | None: ...
        # 正規表現 ^auto: failed at step '(.+)'$ に最初にマッチした行からステップ名を抽出。

    def run_status(workspace_path: str) -> dict: ...
        # `redmine-docker-workspace status --json`の出力（steps/external等）をそのまま返す。

    def map_to_progress_steps(status_json: dict, *, include_solidqueue_plugin: bool,
                               process_alive: bool) -> list[dict]: ...
        # [{"name": str, "state": "done"|"in_progress"|"pending"}, ...] を8ステップ
        # （プラグイン無し指定時は7ステップ）の固定順で返す。

---

【新規作成・破棄失敗時のUI再設計で新設。18-DESIGN-provisioning-failure-recovery.md参照。
旧`run_clean()`（RDCの`clean`コマンド実行）は2026-09-04の再改訂で削除された——実機確認で
RDCの`clean`が`plugins/`等の一部ディレクトリを削除せず残す仕様と判明し、[OPB-REQ-F0706]の
実行方式をワークスペースディレクトリ自体の削除へ変更したため】

    def run_discard(workspace_path: str) -> None: ...
        # OPB-REQ-F0706（2026-09-04再改訂）: `docker compose down`（失敗は無視して続行、
        # scripts/delete-workspace.shと同じ方針）→`shutil.rmtree(workspace_path)`
        # （失敗時RdcRunnerError送出）の順に実行するオーケストレーション関数。
        # RDCの`clean`コマンドは呼ばない。

    def write_failure_log(workspace_path: str, *, operation: str, detail: str) -> None: ...
        # OPB-REQ-F0708: ワークスペース内`opbase-failure.log`へ追記（追記モード、
        # タイムスタンプ・operation名を含む）。書き込み失敗（OSError）は握りつぶす。

対応要件: OPB-REQ-F0013, F0610, F0703, F0705, F0706, F0708, F0709

---

【Proxyハブ機能（1D-DESIGN-proxyhub.md「3. 機能設計（#18）」参照）で新設】

    def parse_redmine_bind_port(redmine_bind: str) -> int: ...
        # RDCの`info --json`が返す`redmine_bind`（`"127.0.0.1:38080"`のような
        # `host:port`文字列、registry.pyの既存コメント参照）からポート番号のみを
        # 抜き出す。`host:port`形式でない、またはポート部分が整数でない場合は
        # RdcRunnerErrorを送出する。ホスト部分は常に`127.0.0.1`固定という前提
        # （#19で決定済み、1D-DESIGN-proxyhub.md参照）のため呼び出し元へは返さない。

対応要件: OPB-REQ-F0622, F0624

---

【インスタンス詳細画面（情報表示）機能（1E-DESIGN-instance-detail-display.md参照）で新設】

    def get_disk_usage(workspace_path: str) -> dict: ...
        # OPB-REQ-F0801: {"workspace_bytes": int, "db_volume_bytes": int | None,
        #  "disk_total_bytes": int, "disk_used_bytes": int, "disk_avail_bytes": int} を返す。
        # workspace_bytesは`du -sb <workspace_path>`（失敗時0）。db_volume_bytesは
        # `<basename(workspace_path)>_db_data`という名前付きdocker volumeを
        # `docker volume inspect --format '{{.Mountpoint}}'`で解決し、そのマウントポイントへ
        # 同様に`du -sb`する。volumeが存在しない（`docker volume inspect`が非ゼロ終了）場合は
        # db_volume_bytes=None。disk_total_bytes/disk_used_bytes/disk_avail_bytesは
        # `shutil.disk_usage(workspace_path)`（total/used/free）。

    def get_container_name(workspace_path: str, service: str) -> str | None: ...
        # OPB-REQ-F0802: `docker ps -a --filter label=com.docker.compose.project=<project>
        # --filter label=com.docker.compose.service=<service> --format '{{.Names}}'`
        # （project=`basename(workspace_path)`、既存`info_service.bash`のproject_name解決と
        # 同じ考え方）でコンテナ名を取得する。稼働状態を問わない（`-a`付き、停止中でも
        # 名前を特定できるようにする。状態自体はRDCの`info --json`の`runtime.state`/
        # `runtime.db.state`を使う）。見つからない、またはコマンドが失敗した場合None。

対応要件: OPB-REQ-F0801, F0802
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from collections import deque
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from opbase_agent.rdc_runner import (
    RdcRunnerError,
    get_container_name,
    get_disk_usage,
    map_to_progress_steps,
    parse_failed_step,
    parse_redmine_bind_port,
    run_auto,
    run_discard,
    run_info,
    run_preflight_check,
    run_status,
    start_containers,
    stop_containers,
    write_failure_log,
)


def test_run_info_parses_json_stdout_via_subprocess(monkeypatch, rdc_info_result: dict) -> None:
    """activate-workspace-tool.sh経由でsubprocess実行し、JSON出力をパースして返す"""
    completed = Mock()
    completed.returncode = 0
    completed.stdout = json.dumps(rdc_info_result).encode("utf-8")
    completed.stderr = b""

    run_mock = Mock(return_value=completed)
    monkeypatch.setattr(subprocess, "run", run_mock)

    result = run_info("/opt/redmine-workspaces/extra")

    assert result == rdc_info_result
    assert run_mock.call_count == 1
    called_command = str(run_mock.call_args)
    assert "activate-workspace-tool.sh" in called_command
    assert "info" in called_command
    assert "--json" in called_command
    assert "/opt/redmine-workspaces/extra" in called_command


def test_run_info_raises_on_nonzero_exit(monkeypatch) -> None:
    """RDCが非ゼロ終了した場合、例外を送出する"""
    completed = Mock()
    completed.returncode = 1
    completed.stdout = b""
    completed.stderr = b"ERROR: Workspace not initialized."

    monkeypatch.setattr(subprocess, "run", Mock(return_value=completed))

    with pytest.raises(RdcRunnerError):
        run_info("/opt/redmine-workspaces/uninitialized")


## ==== インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）拡張分 ====
## 対応要件: OPB-REQ-F0013, F0610, F0703, F0705, F0706, F0708, F0709


class TestRunPreflightCheck:
    def test_all_checks_pass(self, tmp_path, monkeypatch) -> None:
        """OPB-REQ-F0709: ディレクトリ存在・書き込み可・RDCクローン存在・ディスク空き容量・
        Docker疎通のすべてがOKの場合、全項目Trueの辞書を返す。

        2026-08-29修正（STEP4着手時に判明したテスト自己矛盾の解消）: 従来は
        `workspace_path.mkdir()`でディレクトリを事前作成した状態で
        `directory_available: True`を期待していたが、`directory_available`は
        「新規作成先としてまだ存在しない」ことを意味する（下記
        `test_directory_available_false_when_directory_missing`のdocstring参照）ため、
        本来はディレクトリを作成しない状態でテストすべきだった（同じ操作で正反対の結果を
        期待する自己矛盾したテストになっていた）。"""
        workspace_path = tmp_path / "new-workspace"  # まだ存在しない（作成しない）
        rdc_clone_path = tmp_path / "rdc-clone"
        rdc_clone_path.mkdir()

        disk_usage = Mock(free=100 * 1024**3)  # 100GB
        monkeypatch.setattr("shutil.disk_usage", Mock(return_value=disk_usage))

        docker_info_completed = Mock(returncode=0)
        monkeypatch.setattr(subprocess, "run", Mock(return_value=docker_info_completed))

        result = run_preflight_check(str(workspace_path), str(rdc_clone_path))

        assert result == {
            "directory_available": True,
            "writable": True,
            "rdc_clone_available": True,
            "disk_space_ok": True,
            "docker_daemon_ok": True,
            "disk_free_bytes": 100 * 1024**3,
        }

    def test_directory_available_false_when_directory_missing(self, tmp_path, monkeypatch) -> None:
        """OPB-REQ-F0709(a): 作成先ディレクトリが既に存在する場合はdirectory_available=False
        （新規作成先はまだ存在しないことを期待するため、"利用可能=まだ存在しない"の意味）"""
        existing = tmp_path / "already-exists"
        existing.mkdir()
        rdc_clone_path = tmp_path / "rdc-clone"
        rdc_clone_path.mkdir()
        monkeypatch.setattr("shutil.disk_usage", Mock(return_value=Mock(free=100 * 1024**3)))
        monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(returncode=0)))

        result = run_preflight_check(str(existing), str(rdc_clone_path))

        assert result["directory_available"] is False

    def test_directory_available_true_when_directory_is_cleaned_workspace(
        self, tmp_path, monkeypatch
    ) -> None:
        """OPB-REQ-F0709(a), OPB-REQ-F0706: RDCのcleanはディレクトリ自体を意図的に残す
        （`.rdc_state`へ"clean_status=done"のみを書き込む）ため、ディレクトリが存在していても
        clean済み状態ならdirectory_available=Trueとし、クリア後に同じ内容で再度作成開始できる
        ようにする。"""
        cleaned = tmp_path / "cleaned-workspace"
        cleaned.mkdir()
        (cleaned / ".rdc_state").write_text("clean_status=done\n", encoding="utf-8")
        rdc_clone_path = tmp_path / "rdc-clone"
        rdc_clone_path.mkdir()
        monkeypatch.setattr("shutil.disk_usage", Mock(return_value=Mock(free=100 * 1024**3)))
        monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(returncode=0)))

        result = run_preflight_check(str(cleaned), str(rdc_clone_path))

        assert result["directory_available"] is True

    def test_rdc_clone_available_false_when_missing(self, tmp_path, monkeypatch) -> None:
        """OPB-REQ-F0709(e): グローバルRDCクローンが存在しない場合はrdc_clone_available=False"""
        workspace_path = tmp_path / "new-workspace"
        monkeypatch.setattr("shutil.disk_usage", Mock(return_value=Mock(free=100 * 1024**3)))
        monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(returncode=0)))

        result = run_preflight_check(str(workspace_path), str(tmp_path / "no-such-rdc-clone"))

        assert result["rdc_clone_available"] is False

    def test_disk_space_ok_false_when_below_threshold(self, tmp_path, monkeypatch) -> None:
        """OPB-REQ-F0709(f): ディスク空き容量がしきい値未満の場合はdisk_space_ok=False"""
        workspace_path = tmp_path / "new-workspace"
        rdc_clone_path = tmp_path / "rdc-clone"
        rdc_clone_path.mkdir()
        monkeypatch.setattr("shutil.disk_usage", Mock(return_value=Mock(free=1024)))  # 1KB
        monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(returncode=0)))

        result = run_preflight_check(str(workspace_path), str(rdc_clone_path))

        assert result["disk_space_ok"] is False

    def test_disk_space_threshold_is_10gib(self, tmp_path, monkeypatch) -> None:
        """OPB-REQ-F0709(f): しきい値は10GiB（2026-09-01変更、design_log参照。実装当初の
        暫定値5GiBは低すぎるとの指摘により見直した）。9GiBはNG、11GiBはOKとなること。"""
        workspace_path = tmp_path / "new-workspace"
        rdc_clone_path = tmp_path / "rdc-clone"
        rdc_clone_path.mkdir()
        monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(returncode=0)))

        monkeypatch.setattr("shutil.disk_usage", Mock(return_value=Mock(free=9 * 1024**3)))
        result_below = run_preflight_check(str(workspace_path), str(rdc_clone_path))
        assert result_below["disk_space_ok"] is False

        monkeypatch.setattr("shutil.disk_usage", Mock(return_value=Mock(free=11 * 1024**3)))
        result_above = run_preflight_check(str(workspace_path), str(rdc_clone_path))
        assert result_above["disk_space_ok"] is True

    def test_disk_free_bytes_reports_actual_measured_value(self, tmp_path, monkeypatch) -> None:
        """OPB-REQ-F0709(f): 実測の空き容量バイト数を`disk_free_bytes`として返す
        （backend側でメッセージへ埋め込む実測値として使う、2026-09-01追加）。"""
        workspace_path = tmp_path / "new-workspace"
        rdc_clone_path = tmp_path / "rdc-clone"
        rdc_clone_path.mkdir()
        monkeypatch.setattr("shutil.disk_usage", Mock(return_value=Mock(free=12345678901)))
        monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(returncode=0)))

        result = run_preflight_check(str(workspace_path), str(rdc_clone_path))

        assert result["disk_free_bytes"] == 12345678901

    def test_docker_daemon_ok_false_when_docker_info_fails(self, tmp_path, monkeypatch) -> None:
        """OPB-REQ-F0709(h): `docker info`が非ゼロ終了の場合はdocker_daemon_ok=False"""
        workspace_path = tmp_path / "new-workspace"
        rdc_clone_path = tmp_path / "rdc-clone"
        rdc_clone_path.mkdir()
        monkeypatch.setattr("shutil.disk_usage", Mock(return_value=Mock(free=100 * 1024**3)))
        monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(returncode=1)))

        result = run_preflight_check(str(workspace_path), str(rdc_clone_path))

        assert result["docker_daemon_ok"] is False

    def test_writable_false_when_parent_directory_write_fails(self, tmp_path, monkeypatch) -> None:
        """OPB-REQ-F0709(d異常系), 2026-10-01追加: 作成先ディレクトリの親への書き込みが
        OSErrorで失敗する場合、writable=Falseを返す（日本語メッセージへの変換はbackend側で
        検証済み。TEST-MATRIX.md未カバー観点、OPB #8）。テスト実行がroot権限の場合
        `chmod`による書き込み禁止が効かないため、`Path.write_text`自体をOSErrorで
        失敗させることで実行ユーザーに依存せず再現する。"""
        workspace_path = tmp_path / "new-workspace"
        rdc_clone_path = tmp_path / "rdc-clone"
        rdc_clone_path.mkdir()
        monkeypatch.setattr("shutil.disk_usage", Mock(return_value=Mock(free=100 * 1024**3)))
        monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(returncode=0)))
        monkeypatch.setattr(Path, "write_text", Mock(side_effect=OSError("permission denied")))

        result = run_preflight_check(str(workspace_path), str(rdc_clone_path))

        assert result["writable"] is False


class TestParseFailedStep:
    def test_extracts_simple_step_name(self) -> None:
        """OPB-REQ-F0708: "auto: failed at step 'migrate'"からmigrateを抽出する"""
        output_tail = deque(
            ["Running migrate...", "auto: failed at step 'migrate'"], maxlen=200
        )
        assert parse_failed_step(output_tail) == "migrate"

    def test_extracts_step_name_containing_spaces(self) -> None:
        """OPB-REQ-F0708: "docker compose build"のようなスペースを含むステップ名も
        そのまま抽出する"""
        output_tail = deque(
            ["Step 5/10 : COPY . .", "auto: failed at step 'docker compose build'"],
            maxlen=200,
        )
        assert parse_failed_step(output_tail) == "docker compose build"

    def test_extracts_add_plugin_step_name_with_url(self) -> None:
        """OPB-REQ-F0708: "auto: failed at step 'add-plugin (<URL>)'"形式も抽出する"""
        output_tail = deque(
            [
                "auto: failed at step 'add-plugin "
                "(https://github.com/nishidayuya/redmine_solid_queue#v1.0.0)'"
            ],
            maxlen=200,
        )
        assert parse_failed_step(output_tail) == (
            "add-plugin (https://github.com/nishidayuya/redmine_solid_queue#v1.0.0)"
        )

    def test_returns_none_when_no_matching_line(self) -> None:
        """OPB-REQ-F0708: 該当行が無い場合はNoneを返す（呼び出し元が汎用メッセージへ
        フォールバックする）"""
        output_tail = deque(["Some unrelated output", "Build succeeded"], maxlen=200)
        assert parse_failed_step(output_tail) is None

    def test_returns_none_for_empty_output(self) -> None:
        """OPB-REQ-F0708: 出力が空の場合もNoneを返す"""
        assert parse_failed_step(deque(maxlen=200)) is None

    def test_returns_last_matching_line_when_multiple(self) -> None:
        """OPB-REQ-F0708: 複数マッチする場合は最後（最新）の行を採用する
        （通常は1回のみauto実行で1回しか失敗しないが、念のための挙動確認）"""
        output_tail = deque(
            [
                "auto: failed at step 'init'",
                "auto: failed at step 'migrate'",
            ],
            maxlen=200,
        )
        assert parse_failed_step(output_tail) == "migrate"


class TestMapToProgressSteps:
    ALL_DONE_STATUS_JSON = {
        "steps": {
            "init": "done",
            "generate": "done",
            "prepare-db": "done",
            "migrate": "done",
            "check": "done",
        },
        "external": {
            "compose_build": "done",
            "compose_up": "done",
            "compose_runtime": "running",
        },
    }

    def test_returns_eight_steps_when_plugin_included(self) -> None:
        """OPB-REQ-F0703: プラグインを含める指定の場合、add-pluginを含む8ステップを返す。
        2026-09-02修正: RDC側でadd-pluginの実行順序がgenerateの前から後へ変更されたため、
        表示順もgenerate→add-pluginへ追従した。"""
        steps = map_to_progress_steps(
            self.ALL_DONE_STATUS_JSON, include_solidqueue_plugin=True, process_alive=True
        )
        assert [s["name"] for s in steps] == [
            "init",
            "generate",
            "add-plugin",
            "prepare-db",
            "docker compose build",
            "migrate",
            "docker compose up -d",
            "check",
        ]

    def test_returns_seven_steps_when_plugin_not_included(self) -> None:
        """OPB-REQ-F0703: プラグインを含めない指定の場合、add-pluginを含まない7ステップを返す"""
        steps = map_to_progress_steps(
            self.ALL_DONE_STATUS_JSON, include_solidqueue_plugin=False, process_alive=True
        )
        assert [s["name"] for s in steps] == [
            "init",
            "generate",
            "prepare-db",
            "docker compose build",
            "migrate",
            "docker compose up -d",
            "check",
        ]

    def test_all_done_when_status_reports_all_done(self) -> None:
        """OPB-REQ-F0703: status --jsonの全項目がdoneの場合、全ステップがdoneになる
        （add-pluginも含めてまとめてdone扱い）"""
        steps = map_to_progress_steps(
            self.ALL_DONE_STATUS_JSON, include_solidqueue_plugin=True, process_alive=True
        )
        assert all(s["state"] == "done" for s in steps)

    def test_first_non_done_step_is_in_progress_when_process_alive(self) -> None:
        """OPB-REQ-F0703: プロセス生存中は、最初のnot-doneステップがin_progressになる"""
        status_json = {
            "steps": {
                "init": "done",
                "generate": "done",
                "prepare-db": "done",
                "migrate": "pending",
                "check": "pending",
            },
            "external": {
                "compose_build": "done",
                "compose_up": "pending",
                "compose_runtime": "stopped",
            },
        }
        steps = map_to_progress_steps(
            status_json, include_solidqueue_plugin=False, process_alive=True
        )
        by_name = {s["name"]: s["state"] for s in steps}
        assert by_name["init"] == "done"
        assert by_name["generate"] == "done"
        assert by_name["prepare-db"] == "done"
        assert by_name["docker compose build"] == "done"
        assert by_name["migrate"] == "in_progress"
        assert by_name["docker compose up -d"] == "pending"
        assert by_name["check"] == "pending"

    def test_add_plugin_and_prepare_db_both_pending_until_prepare_db_done(self) -> None:
        """OPB-REQ-F0013, F0703: add-pluginはstatus --jsonで追跡できないため、
        generateがdoneかつprepare-dbがdoneでない間は、add-plugin・prepare-dbとも
        in_progressにならずpendingのまま表示される（実行中判定の代表点はprepare-db側に
        立つ。2026-09-02修正: RDC側でadd-pluginの実行順序がgenerateの後へ変更されたため、
        完了判定の代理をgenerate→prepare-dbへ変更した）"""
        status_json = {
            "steps": {
                "init": "done",
                "generate": "done",
                "prepare-db": "pending",
                "migrate": "pending",
                "check": "pending",
            },
            "external": {
                "compose_build": "pending",
                "compose_up": "pending",
                "compose_runtime": "stopped",
            },
        }
        steps = map_to_progress_steps(
            status_json, include_solidqueue_plugin=True, process_alive=True
        )
        by_name = {s["name"]: s["state"] for s in steps}
        assert by_name["init"] == "done"
        assert by_name["generate"] == "done"
        assert by_name["add-plugin"] == "pending"
        assert by_name["prepare-db"] == "in_progress"

    def test_add_plugin_marked_done_once_prepare_db_done(self) -> None:
        """OPB-REQ-F0013, F0703: prepare-dbがdoneになった時点でadd-pluginもまとめてdoneと
        する（2026-09-02修正、完了判定の代理をgenerate→prepare-dbへ変更）"""
        status_json = {
            "steps": {
                "init": "done",
                "generate": "done",
                "prepare-db": "done",
                "migrate": "pending",
                "check": "pending",
            },
            "external": {
                "compose_build": "done",
                "compose_up": "pending",
                "compose_runtime": "stopped",
            },
        }
        steps = map_to_progress_steps(
            status_json, include_solidqueue_plugin=True, process_alive=True
        )
        by_name = {s["name"]: s["state"] for s in steps}
        assert by_name["add-plugin"] == "done"
        assert by_name["generate"] == "done"
        assert by_name["prepare-db"] == "done"
        assert by_name["docker compose build"] == "done"
        assert by_name["migrate"] == "in_progress"

    def test_no_step_in_progress_when_process_not_alive(self) -> None:
        """OPB-REQ-F0703: プロセス終了済みの場合、最初の非doneステップをin_progressには
        しない（呼び出し元client.pyが終了コードに応じてfailed/doneへ上書きする前提のため、
        pendingのまま保つ）"""
        status_json = {
            "steps": {
                "init": "done",
                "generate": "done",
                "prepare-db": "pending",
                "migrate": "pending",
                "check": "pending",
            },
            "external": {
                "compose_build": "pending",
                "compose_up": "pending",
                "compose_runtime": "stopped",
            },
        }
        steps = map_to_progress_steps(
            status_json, include_solidqueue_plugin=False, process_alive=False
        )
        assert all(s["state"] != "in_progress" for s in steps)
        by_name = {s["name"]: s["state"] for s in steps}
        assert by_name["prepare-db"] == "pending"


class TestRunStatus:
    def test_run_status_parses_json_stdout(self, monkeypatch) -> None:
        """`redmine-docker-workspace status --json`のJSON出力（steps/external）を
        そのまま返す"""
        status_json = {
            "steps": {"init": "done", "generate": "pending", "prepare-db": "pending",
                      "migrate": "pending", "check": "pending"},
            "external": {"compose_build": "pending", "compose_up": "pending",
                         "compose_runtime": "stopped"},
        }
        completed = Mock(returncode=0, stdout=json.dumps(status_json).encode("utf-8"), stderr=b"")
        monkeypatch.setattr(subprocess, "run", Mock(return_value=completed))

        result = run_status("/opt/redmine-workspaces/new")

        assert result == status_json

    def test_run_status_raises_on_nonzero_exit(self, monkeypatch) -> None:
        """非ゼロ終了時はRdcRunnerErrorを送出する（run_infoと同じパターン）"""
        completed = Mock(returncode=1, stdout=b"", stderr=b"ERROR: docker daemon unreachable")
        monkeypatch.setattr(subprocess, "run", Mock(return_value=completed))

        with pytest.raises(RdcRunnerError):
            run_status("/opt/redmine-workspaces/new")


class TestRunDiscard:
    def test_stops_containers_then_removes_workspace_directory(
        self, tmp_path, monkeypatch
    ) -> None:
        """OPB-REQ-F0706（2026-09-04再改訂、0C-REQUIREMENTS-CHANGE-discard-force-delete.md
        参照）: `docker compose down`（失敗は無視）→ワークスペースディレクトリ自体の削除、
        の順に実行する。RDCの`clean`は呼ばない（`plugins/`等を削除せず残すため）。"""
        workspace = tmp_path / "new"
        workspace.mkdir()
        (workspace / "plugins" / "redmine_solid_queue").mkdir(parents=True)
        completed_down = Mock(returncode=0, stdout=b"", stderr=b"")
        run_mock = Mock(return_value=completed_down)
        monkeypatch.setattr(subprocess, "run", run_mock)

        run_discard(str(workspace))

        assert run_mock.call_count == 1
        called_command = str(run_mock.call_args)
        assert "docker compose down" in called_command
        assert str(workspace) in called_command
        assert not workspace.exists()

    def test_removes_workspace_directory_even_when_compose_down_fails(
        self, tmp_path, monkeypatch
    ) -> None:
        """OPB-REQ-F0706: `docker compose down`が失敗しても（対象ディレクトリが既に無い等）
        警告のみで続行しディレクトリ削除を実行する（scripts/delete-workspace.shと同じ方針）"""
        workspace = tmp_path / "new"
        workspace.mkdir()
        completed_down = Mock(returncode=1, stdout=b"", stderr=b"no such directory")
        monkeypatch.setattr(subprocess, "run", Mock(return_value=completed_down))

        run_discard(str(workspace))  # 例外を送出しないこと

        assert not workspace.exists()

    def test_raises_when_directory_removal_fails(self, tmp_path, monkeypatch) -> None:
        """ディレクトリ削除自体が失敗した場合はRdcRunnerErrorを送出する
        （旧clear()の引き継ぎバグ修正——agent側が失敗を確実に伝播する）"""
        workspace = tmp_path / "new"
        workspace.mkdir()
        completed_down = Mock(returncode=0, stdout=b"", stderr=b"")
        monkeypatch.setattr(subprocess, "run", Mock(return_value=completed_down))
        monkeypatch.setattr(shutil, "rmtree", Mock(side_effect=OSError("Permission denied")))

        with pytest.raises(RdcRunnerError):
            run_discard(str(workspace))


class TestStartContainers:
    """OPB-REQ-F0805: 1F-DESIGN-instance-operations.md参照。run_discard()と異なり、
    失敗を無視せずRdcRunnerErrorを送出する。"""

    def test_runs_docker_compose_up_d_in_workspace_path(self, tmp_path, monkeypatch) -> None:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        run_mock = Mock(return_value=Mock(returncode=0, stdout=b"", stderr=b""))
        monkeypatch.setattr(subprocess, "run", run_mock)

        start_containers(str(workspace))

        assert run_mock.call_count == 1
        called_command = str(run_mock.call_args)
        assert "docker compose up -d" in called_command
        assert str(workspace) in called_command

    def test_raises_rdc_runner_error_when_compose_up_fails(self, tmp_path, monkeypatch) -> None:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        monkeypatch.setattr(
            subprocess, "run",
            Mock(return_value=Mock(returncode=1, stdout=b"", stderr=b"port is already allocated")),
        )

        with pytest.raises(RdcRunnerError, match="port is already allocated"):
            start_containers(str(workspace))


class TestStopContainers:
    """OPB-REQ-F0805: 1F-DESIGN-instance-operations.md参照。「停止」は`docker compose stop`
    相当でコンテナを止めるのみとし、データ・ボリュームは維持する。"""

    def test_runs_docker_compose_stop_in_workspace_path(self, tmp_path, monkeypatch) -> None:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        run_mock = Mock(return_value=Mock(returncode=0, stdout=b"", stderr=b""))
        monkeypatch.setattr(subprocess, "run", run_mock)

        stop_containers(str(workspace))

        assert run_mock.call_count == 1
        called_command = str(run_mock.call_args)
        assert "docker compose stop" in called_command
        assert str(workspace) in called_command

    def test_raises_rdc_runner_error_when_compose_stop_fails(self, tmp_path, monkeypatch) -> None:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        monkeypatch.setattr(
            subprocess, "run",
            Mock(return_value=Mock(returncode=1, stdout=b"", stderr=b"no such service")),
        )

        with pytest.raises(RdcRunnerError, match="no such service"):
            stop_containers(str(workspace))


class TestWriteFailureLog:
    def test_appends_entry_with_timestamp_and_operation(self, tmp_path: Path) -> None:
        """OPB-REQ-F0708: タイムスタンプ・operation名・detailを含む形で追記する"""
        write_failure_log(str(tmp_path), operation="auto", detail="bundle install failed")

        content = (tmp_path / "opbase-failure.log").read_text(encoding="utf-8")
        assert "operation=auto" in content
        assert "bundle install failed" in content

    def test_appends_without_truncating_existing_content(self, tmp_path: Path) -> None:
        """OPB-REQ-F0708: 追記モード（上書きしない）。複数回の失敗記録が両方残ること"""
        write_failure_log(str(tmp_path), operation="auto", detail="first failure")
        write_failure_log(str(tmp_path), operation="discard", detail="second failure")

        content = (tmp_path / "opbase-failure.log").read_text(encoding="utf-8")
        assert "operation=auto" in content
        assert "first failure" in content
        assert "operation=discard" in content
        assert "second failure" in content

    def test_does_not_raise_when_write_fails(self, tmp_path: Path) -> None:
        """書き込み失敗（親ディレクトリが存在しない等）はベストエフォートのため
        例外を送出しない"""
        nonexistent_workspace = tmp_path / "does-not-exist"

        write_failure_log(str(nonexistent_workspace), operation="auto", detail="x")


def _capture_created_tasks(monkeypatch) -> list:
    """asyncio.create_task()で起動されるタスクを実際に起動しつつ参照を記録する
    （_drain_output()の完了をテストから明示的に待つため）。"""
    created_tasks: list = []
    original_create_task = asyncio.create_task

    def _capturing_create_task(coro, *args, **kwargs):
        task = original_create_task(coro, *args, **kwargs)
        created_tasks.append(task)
        return task

    monkeypatch.setattr(asyncio, "create_task", _capturing_create_task)
    return created_tasks


class TestRunAuto:
    async def test_run_auto_returns_process_and_output_tail_without_waiting_for_completion(
        self, monkeypatch
    ) -> None:
        """OPB-REQ-F0703: (process, output_tail)のタプルを即座に返す（プロセスの終了を
        待たない）。2026-08-29修正、design_log 2026-08-29 18:25エントリ参照"""
        fake_process = Mock()
        fake_process.returncode = None
        fake_process.stdout = AsyncMock()
        fake_process.stdout.readline = AsyncMock(return_value=b"")
        fake_process.stderr = AsyncMock()
        fake_process.stderr.readline = AsyncMock(return_value=b"")

        create_subprocess_exec_mock = AsyncMock(return_value=fake_process)
        monkeypatch.setattr(
            asyncio, "create_subprocess_exec", create_subprocess_exec_mock
        )

        process, output_tail = await asyncio.wait_for(
            run_auto(
                "/opt/opbase-agent/rdc-clone",
                "/opt/redmine-workspaces/redmine-foo",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
            ),
            timeout=5.0,
        )

        assert process is fake_process
        assert isinstance(output_tail, deque)
        assert create_subprocess_exec_mock.await_count == 1

    async def test_run_auto_command_includes_base_image_not_redmine_flag(self, monkeypatch) -> None:
        """OPB-REQ-F0013: 構築するコマンドに--base-image <repo>:<tag>が含まれ、
        --redmine/--redmicaは含まれない（2026-08-29再々訂正）"""
        fake_process = Mock()
        fake_process.returncode = None
        fake_process.stdout = AsyncMock()
        fake_process.stdout.readline = AsyncMock(return_value=b"")
        fake_process.stderr = AsyncMock()
        fake_process.stderr.readline = AsyncMock(return_value=b"")

        create_subprocess_exec_mock = AsyncMock(return_value=fake_process)
        monkeypatch.setattr(
            asyncio, "create_subprocess_exec", create_subprocess_exec_mock
        )

        await asyncio.wait_for(
            run_auto(
                "/opt/opbase-agent/rdc-clone",
                "/opt/redmine-workspaces/redmine-foo",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
            ),
            timeout=5.0,
        )

        # 2026-08-29修正（STEP4着手時に判明したテスト実装ミスの解消）: run_autoは
        # シェルインジェクション対策としてasyncio.create_subprocess_exec()へ引数を
        # リスト（可変長引数）で渡す設計のため、call_args.argsは要素ごとに分離された
        # タプルになる。文字列化して"--base-image library/redmine:6.1.4"のような
        # 空白結合済み部分文字列を探す従来のアサーションは、この引数の渡し方と
        # 噛み合っておらず常に失敗していた。実際の引数タプルを直接検証する形に修正する。
        called_args = create_subprocess_exec_mock.call_args.args
        assert "--base-image" in called_args
        assert called_args[called_args.index("--base-image") + 1] == "library/redmine:6.1.4"
        assert "--redmine" not in called_args
        assert "--redmica" not in called_args

    async def test_run_auto_includes_add_plugin_when_solidqueue_plugin_requested(
        self, monkeypatch
    ) -> None:
        """OPB-REQ-F0703: include_solidqueue_plugin=Trueの場合のみ、固定URL・refで
        --add-pluginを付与する（2026-08-29決定のSolidQueueプラグイン固定URL）"""
        fake_process = Mock()
        fake_process.returncode = None
        fake_process.stdout = AsyncMock()
        fake_process.stdout.readline = AsyncMock(return_value=b"")
        fake_process.stderr = AsyncMock()
        fake_process.stderr.readline = AsyncMock(return_value=b"")

        create_subprocess_exec_mock = AsyncMock(return_value=fake_process)
        monkeypatch.setattr(
            asyncio, "create_subprocess_exec", create_subprocess_exec_mock
        )

        await asyncio.wait_for(
            run_auto(
                "/opt/opbase-agent/rdc-clone",
                "/opt/redmine-workspaces/redmine-foo",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=True,
            ),
            timeout=5.0,
        )

        # 2026-08-29修正（上記test_run_auto_command_includes_base_image_not_redmine_flag
        # と同じ理由）: 実際の引数タプルを直接検証する形に修正する。
        called_args = create_subprocess_exec_mock.call_args.args
        assert "--add-plugin" in called_args
        assert (
            called_args[called_args.index("--add-plugin") + 1]
            == "https://github.com/nishidayuya/redmine_solid_queue#v1.0.0"
        )

    async def test_run_auto_omits_add_plugin_when_not_requested(self, monkeypatch) -> None:
        """include_solidqueue_plugin=Falseの場合、--add-pluginは付与しない"""
        fake_process = Mock()
        fake_process.returncode = None
        fake_process.stdout = AsyncMock()
        fake_process.stdout.readline = AsyncMock(return_value=b"")
        fake_process.stderr = AsyncMock()
        fake_process.stderr.readline = AsyncMock(return_value=b"")

        create_subprocess_exec_mock = AsyncMock(return_value=fake_process)
        monkeypatch.setattr(
            asyncio, "create_subprocess_exec", create_subprocess_exec_mock
        )

        await asyncio.wait_for(
            run_auto(
                "/opt/opbase-agent/rdc-clone",
                "/opt/redmine-workspaces/redmine-foo",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
            ),
            timeout=5.0,
        )

        called_command = str(create_subprocess_exec_mock.call_args)
        assert "--add-plugin" not in called_command

    async def test_drain_output_appends_lines_from_stdout_and_stderr(self, monkeypatch) -> None:
        """OPB-REQ-F0703: 標準出力・標準エラー出力の内容がoutput_tailへ追記される
        （少数行での基本的な読み取り確認。2026-08-29修正: 「大量出力でもハングしない」
        ことの検証は行数が少なすぎて実質何も証明できていなかったため、セルフチェックで
        判明した記載漏れとして`test_drain_output_handles_large_volume_without_hanging()`
        （数千行相当）を別途追加した）"""
        stdout_lines = [b"Step 1/10 : FROM redmine:6.1.4\n", b""]
        stderr_lines = [b"auto: failed at step 'migrate'\n", b""]
        fake_process = Mock()
        fake_process.returncode = None
        fake_process.stdout = AsyncMock()
        fake_process.stdout.readline = AsyncMock(side_effect=stdout_lines)
        fake_process.stderr = AsyncMock()
        fake_process.stderr.readline = AsyncMock(side_effect=stderr_lines)

        create_subprocess_exec_mock = AsyncMock(return_value=fake_process)
        monkeypatch.setattr(
            asyncio, "create_subprocess_exec", create_subprocess_exec_mock
        )

        process, output_tail = await asyncio.wait_for(
            run_auto(
                "/opt/opbase-agent/rdc-clone",
                "/opt/redmine-workspaces/redmine-foo",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
            ),
            timeout=5.0,
        )
        # _drain_output()はasyncio.create_task()で並行起動されるため、読み取りが
        # 反映されるまで一度イベントループへ制御を返す
        await asyncio.sleep(0.05)

        joined = "\n".join(output_tail)
        assert "Step 1/10" in joined
        assert "auto: failed at step 'migrate'" in joined

    async def test_drain_output_handles_large_volume_without_hanging(self, monkeypatch) -> None:
        """OPB-REQ-F0703: 大量の標準出力（数千行相当）を継続的に読み取り、プロセスが
        ハングしない（2026-08-29追加、セルフチェックで判明した検証不足の解消。
        既存の`test_drain_output_appends_lines_from_stdout_and_stderr`は2行のみで、
        「大量出力でもハングしない」ことを何も証明できていなかった）。

        `_drain_output()`が`asyncio.create_task()`で起動するタスクを`_capture_created_tasks()`
        で捕捉し、`asyncio.wait_for(..., timeout=5.0)`で明示的に完了を待つ——もし実装が
        パイプを継続的にドレインせず、`docker compose build`相当の大量出力でブロックする
        バグを持っていれば、このタイムアウトで検知できる。"""
        drain_tasks = _capture_created_tasks(monkeypatch)
        line_count = 5000
        stdout_lines = [f"Step {i}/{line_count} : RUN something\n".encode() for i in range(line_count)]
        stdout_lines.append(b"")
        fake_process = Mock()
        fake_process.returncode = None
        fake_process.stdout = AsyncMock()
        fake_process.stdout.readline = AsyncMock(side_effect=stdout_lines)
        fake_process.stderr = AsyncMock()
        fake_process.stderr.readline = AsyncMock(return_value=b"")

        create_subprocess_exec_mock = AsyncMock(return_value=fake_process)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", create_subprocess_exec_mock)

        process, output_tail = await asyncio.wait_for(
            run_auto(
                "/opt/opbase-agent/rdc-clone",
                "/opt/redmine-workspaces/redmine-foo",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
            ),
            timeout=5.0,
        )
        assert len(drain_tasks) == 1
        # ハングしていればここでasyncio.TimeoutErrorが送出されテストが失敗する
        await asyncio.wait_for(drain_tasks[0], timeout=5.0)

        assert len(output_tail) == 200
        assert f"Step {line_count - 1}/{line_count}" in output_tail[-1]

    async def test_drain_output_tail_evicts_oldest_lines_beyond_maxlen(
        self, monkeypatch
    ) -> None:
        """OPB-REQ-F0703: output_tailが200行を超えたら古い行から破棄される
        （deque(maxlen=200)の挙動確認、2026-08-29追加、セルフチェックで判明した
        テストケース漏れの解消）"""
        drain_tasks = _capture_created_tasks(monkeypatch)
        stdout_lines = [f"line-{i}\n".encode() for i in range(250)] + [b""]
        fake_process = Mock()
        fake_process.returncode = None
        fake_process.stdout = AsyncMock()
        fake_process.stdout.readline = AsyncMock(side_effect=stdout_lines)
        fake_process.stderr = AsyncMock()
        fake_process.stderr.readline = AsyncMock(return_value=b"")

        create_subprocess_exec_mock = AsyncMock(return_value=fake_process)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", create_subprocess_exec_mock)

        process, output_tail = await asyncio.wait_for(
            run_auto(
                "/opt/opbase-agent/rdc-clone",
                "/opt/redmine-workspaces/redmine-foo",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
            ),
            timeout=5.0,
        )
        assert len(drain_tasks) == 1
        await asyncio.wait_for(drain_tasks[0], timeout=5.0)

        # 250行のうち直近200行（line-50〜line-249）だけが残り、古いline-0〜line-49は破棄される
        assert len(output_tail) == 200
        joined = "\n".join(output_tail)
        assert "line-49" not in joined
        assert "line-50" in joined
        assert "line-249" in joined


## ==== Proxyハブ機能（1D-DESIGN-proxyhub.md「3. 機能設計（#18）」）で新設 ====
## 対応要件: OPB-REQ-F0622, F0624


class TestParseRedmineBindPort:
    def test_extracts_port_from_host_port_string(self) -> None:
        assert parse_redmine_bind_port("127.0.0.1:38080") == 38080

    @pytest.mark.parametrize(
        "redmine_bind",
        [
            "38080",  # コロンが無い
            "127.0.0.1:",  # ポート部分が空
            "127.0.0.1:abcd",  # ポート部分が非整数
            "",
        ],
    )
    def test_raises_on_malformed_input(self, redmine_bind: str) -> None:
        with pytest.raises(RdcRunnerError):
            parse_redmine_bind_port(redmine_bind)


def _run_mock_for_disk_usage(*, workspace_du_bytes=None, volume_inspect_rc=0,
                              volume_mountpoint="/var/lib/docker/volumes/ws_db_data/_data",
                              volume_du_bytes=None):
    """get_disk_usageのsubprocess.run呼び出し（du workspace, docker volume inspect,
    du mountpoint）をコマンド内容で振り分けるMock。"""

    def _fake_run(args, **kwargs):
        if args[0] == "du":
            target = args[-1]
            if target == volume_mountpoint:
                size = volume_du_bytes if volume_du_bytes is not None else 0
            else:
                size = workspace_du_bytes if workspace_du_bytes is not None else 0
            return Mock(returncode=0, stdout=f"{size}\t{target}\n".encode(), stderr=b"")
        if args[:2] == ["docker", "volume"]:
            if volume_inspect_rc != 0:
                return Mock(returncode=volume_inspect_rc, stdout=b"", stderr=b"no such volume\n")
            return Mock(returncode=0, stdout=f"{volume_mountpoint}\n".encode(), stderr=b"")
        raise AssertionError(f"unexpected subprocess.run call: {args}")

    return Mock(side_effect=_fake_run)


class TestGetDiskUsage:
    """OPB-REQ-F0801: ワークスペース・DBボリュームのディスク使用量。
    1E-DESIGN-instance-detail-display.md参照。"""

    def test_returns_workspace_and_volume_bytes_and_disk_totals(
        self, tmp_path, monkeypatch
    ) -> None:
        workspace = tmp_path / "myredmine"
        workspace.mkdir()
        monkeypatch.setattr(
            subprocess,
            "run",
            _run_mock_for_disk_usage(workspace_du_bytes=1_200_000_000, volume_du_bytes=340_000_000),
        )
        monkeypatch.setattr(
            "shutil.disk_usage",
            Mock(return_value=Mock(total=50_000_000_000, used=12_400_000_000, free=37_600_000_000)),
        )

        result = get_disk_usage(str(workspace))

        assert result == {
            "workspace_bytes": 1_200_000_000,
            "db_volume_bytes": 340_000_000,
            "disk_total_bytes": 50_000_000_000,
            "disk_used_bytes": 12_400_000_000,
            "disk_avail_bytes": 37_600_000_000,
        }

    def test_db_volume_bytes_none_when_volume_does_not_exist(self, tmp_path, monkeypatch) -> None:
        """generate未完了等でdb_data volumeが存在しない場合、db_volume_bytesはNone"""
        workspace = tmp_path / "myredmine"
        workspace.mkdir()
        monkeypatch.setattr(
            subprocess,
            "run",
            _run_mock_for_disk_usage(workspace_du_bytes=1_000, volume_inspect_rc=1),
        )
        monkeypatch.setattr(
            "shutil.disk_usage",
            Mock(return_value=Mock(total=1, used=1, free=1)),
        )

        result = get_disk_usage(str(workspace))

        assert result["db_volume_bytes"] is None

    def test_workspace_bytes_zero_when_du_fails(self, tmp_path, monkeypatch) -> None:
        workspace = tmp_path / "myredmine"
        workspace.mkdir()

        def _fake_run(args, **kwargs):
            if args[0] == "du":
                return Mock(returncode=1, stdout=b"", stderr=b"permission denied\n")
            return Mock(returncode=1, stdout=b"", stderr=b"no such volume\n")

        monkeypatch.setattr(subprocess, "run", Mock(side_effect=_fake_run))
        monkeypatch.setattr(
            "shutil.disk_usage",
            Mock(return_value=Mock(total=1, used=1, free=1)),
        )

        result = get_disk_usage(str(workspace))

        assert result["workspace_bytes"] == 0


class TestGetContainerName:
    """OPB-REQ-F0802: compose project/serviceラベルからコンテナ名を取得する。
    1E-DESIGN-instance-detail-display.md参照。"""

    def test_returns_name_from_docker_ps_output(self, tmp_path, monkeypatch) -> None:
        workspace = tmp_path / "myredmine"
        calls = []

        def _fake_run(args, **kwargs):
            calls.append(args)
            return Mock(returncode=0, stdout=b"myredmine-redmine-1\n", stderr=b"")

        monkeypatch.setattr(subprocess, "run", Mock(side_effect=_fake_run))

        result = get_container_name(str(workspace), "redmine")

        assert result == "myredmine-redmine-1"
        (args,) = calls
        assert "label=com.docker.compose.project=myredmine" in args
        assert "label=com.docker.compose.service=redmine" in args

    def test_returns_none_when_no_container_found(self, tmp_path, monkeypatch) -> None:
        workspace = tmp_path / "myredmine"
        monkeypatch.setattr(
            subprocess, "run", Mock(return_value=Mock(returncode=0, stdout=b"", stderr=b""))
        )

        result = get_container_name(str(workspace), "db")

        assert result is None

    def test_returns_none_when_docker_ps_fails(self, tmp_path, monkeypatch) -> None:
        workspace = tmp_path / "myredmine"
        monkeypatch.setattr(
            subprocess,
            "run",
            Mock(return_value=Mock(returncode=1, stdout=b"", stderr=b"cannot connect\n")),
        )

        result = get_container_name(str(workspace), "db")

        assert result is None


