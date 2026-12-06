"""ApachePublisher (opbase_agent.apache_publisher) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】

    class PublishError(RuntimeError): ...

    def publish(settings: AgentSettings, *, relative_url_root: str, redmine_bind: int) -> None: ...
        # OPB-REQ-F0622, F0624, F0712: relative_url_root/redmine_bindを検証してから、
        # <apache_publish_dir>/<relative_url_rootの末尾セグメント>.conf へ
        # ProxyPass/ProxyPassReverse（転送先は常にhttp://127.0.0.1:<redmine_bind>
        # <relative_url_root>）を書き込む。書き込み先に既存ファイルがある場合、先頭行が
        # 管理マーカー"# Managed by opbase. Do not edit manually."でなければ一切変更せず
        # PublishErrorを送出する（opbase管理外ファイルの保護）。マーカーがあれば元の内容を
        # 保持したうえで上書きする。書き込み後、settings.apache_configtest_cmdを
        # shlex.splitしてsubprocess.run（shell指定なし）で実行し、失敗したら書き込み前の
        # 状態（新規なら削除、既存なら元の内容へ復元）へロールバックしPublishErrorを送出
        # する（reloadは呼ばない）。構文検証が成功したらsettings.apache_reload_cmdを同様に
        # 実行し、失敗した場合も同じロールバックを行う。settings.apache_publish_dirがNone
        # の場合もPublishErrorを送出する。

    def unpublish(settings: AgentSettings, *, relative_url_root: str) -> None: ...
        # OPB-REQ-F0624, F0714: 書き込み先ファイルが存在しない場合は何もせず返す
        # （configtest/reloadも呼ばない。冪等性）。存在する場合はpublish()と同じ管理
        # マーカーの確認を行ってから削除し、同じ構文検証→reloadの流れを行う。失敗時は
        # 削除前の内容へ復元してPublishErrorを送出する。

    def check_preflight(settings: AgentSettings, *, relative_url_root: str) -> dict: ...
        # OPB-REQ-F0709(i)（#20）: settings.apache_publish_dirがNoneなら空dictを返す
        # （(i)は公開設定の自動化を行う場合のみ適用）。設定されている場合、(1)書き込み先への
        # 書き込み可否をプローブファイルで確認し"apache_publish_dir_writable"に格納する。
        # (2) settings.apache_includes_cmdを実行し読み込み中の設定ファイル一覧を取得する。
        # コマンドが失敗、またはファイルパスを1件も抽出できない場合は
        # "apache_publish_check_ok"=Falseとし、重複検出キー自体を返さない。(3) 抽出できた
        # 場合は"apache_publish_check_ok"=Trueとし、各ファイルのProxyPass行の転送元パスと
        # relative_url_rootを前方一致（双方向）で比較する。一致が無ければ
        # "apache_publish_no_conflict"=True・"apache_publish_conflict_file"=None、一致が
        # あれば"apache_publish_no_conflict"=False・"apache_publish_conflict_file"に
        # 該当ファイルパスを設定する。

    def check_status(settings: AgentSettings, *, relative_url_root: str, redmine_bind: int) -> dict: ...
        # OPB-REQ-F0803: 既存インスタンス向けの読み取り専用状態チェック（書き込み・構文検証・
        # reloadは行わない）。settings.apache_publish_dirがNone、または対象ファイルが存在
        # しない場合は{"status": "unconfigured"}を返す。存在する場合、内容を
        # _render_config(relative_url_root, redmine_bind)の出力と比較し、一致すれば
        # {"status": "normal"}、不一致（管理マーカーの有無を問わない）なら
        # {"status": "abnormal"}を返す。publish()・unpublish()と異なり、管理マーカーが無い
        # ファイルに対してPublishErrorを送出しない（読み取り専用のため、未知のファイルも
        # 単に「異常」として報告する）。1E-DESIGN-instance-detail-display.md参照。

1D-DESIGN-proxyhub.md参照。rdc_runner.pyと同じ方針（`subprocess.run`をmonkeypatchし、
実際のApache・OSコマンドには依存しない）でテストする。ファイル生成・削除・ロールバックは
`tmp_path`上の実ファイルに対して行い、ファイル操作そのものは実物で検証する。

対応要件: OPB-REQ-F0622, F0624, F0712, F0714
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from opbase_agent.apache_publisher import (
    PublishError,
    check_preflight,
    check_status,
    publish,
    unpublish,
)
from opbase_agent.config import AgentSettings

_MANAGED_MARKER = "# Managed by opbase. Do not edit manually."


def _settings(tmp_path: Path, **overrides) -> AgentSettings:
    if "apache_publish_dir" in overrides:
        publish_dir = overrides.pop("apache_publish_dir")
    else:
        publish_dir = str(tmp_path / "opbase.d")
    if publish_dir is not None:
        Path(publish_dir).mkdir(parents=True, exist_ok=True)
    defaults = dict(
        opbase_url="wss://opbase.example.com/opbase/ws/agent",
        shared_secret="s3cr3t",
        apache_publish_dir=publish_dir,
        apache_configtest_cmd="apachectl configtest",
        apache_reload_cmd="systemctl reload httpd",
    )
    defaults.update(overrides)
    return AgentSettings(**defaults)


def _ok_result() -> Mock:
    return Mock(returncode=0, stdout=b"", stderr=b"")


def _fail_result(stderr: bytes = b"Syntax error on line 1") -> Mock:
    return Mock(returncode=1, stdout=b"", stderr=stderr)


def _includes_result(paths: list[Path]) -> Mock:
    """`apachectl -t -D DUMP_INCLUDES`相当の出力を模したMock（OPB-REQ-F0709(i)）"""
    lines = ["Syntax OK", "Included configuration files:", "  (*) /etc/httpd/conf/httpd.conf"]
    lines += [f"    (1) {path}" for path in paths]
    return Mock(returncode=0, stdout="\n".join(lines).encode("utf-8"), stderr=b"")


class TestPublishValidation:
    """OPB-REQ-F0624-3: 書き込む前に値の形式を検証し、不正な値は拒否する"""

    @pytest.mark.parametrize(
        "relative_url_root",
        [
            "redmine7",  # 先頭が/でない
            "/redmine7/",  # 末尾が/
            "/team//redmine",  # 連続する/（空セグメント）
            "/../etc",  # 親ディレクトリ参照
            "/team/../etc",  # 途中の親ディレクトリ参照
            "/team_a;rm -rf /",  # シェルメタ文字
            "/team_a$(whoami)",  # コマンド置換
            "/-leading-hyphen",  # セグメントがハイフン始まり
            "/trailing-hyphen-",  # セグメントがハイフン終わり
        ],
    )
    def test_rejects_invalid_relative_url_root_and_touches_nothing(
        self, tmp_path, monkeypatch, relative_url_root
    ) -> None:
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)
        settings = _settings(tmp_path)

        with pytest.raises(PublishError):
            publish(settings, relative_url_root=relative_url_root, redmine_bind=38180)

        run_mock.assert_not_called()
        assert list(Path(settings.apache_publish_dir).iterdir()) == []

    @pytest.mark.parametrize("redmine_bind", [0, -1, 65536, 100000, "38180", 38180.5])
    def test_rejects_invalid_redmine_bind_and_touches_nothing(
        self, tmp_path, monkeypatch, redmine_bind
    ) -> None:
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)
        settings = _settings(tmp_path)

        with pytest.raises(PublishError):
            publish(settings, relative_url_root="/redmine7", redmine_bind=redmine_bind)

        run_mock.assert_not_called()
        assert list(Path(settings.apache_publish_dir).iterdir()) == []

    def test_raises_when_apache_publish_dir_not_configured(self, tmp_path, monkeypatch) -> None:
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)
        settings = _settings(tmp_path, apache_publish_dir=None)

        with pytest.raises(PublishError):
            publish(settings, relative_url_root="/redmine7", redmine_bind=38180)

        run_mock.assert_not_called()


class TestPublishSuccess:
    def test_writes_proxy_pass_directives_named_after_tail_segment(
        self, tmp_path, monkeypatch
    ) -> None:
        """OPB-REQ-F0624-2: 転送先は常にhttp://127.0.0.1:<redmine_bind><relative_url_root>。
        ファイル名は末尾セグメント（workspace_path算出と同じ命名規則）"""
        settings = _settings(tmp_path)
        monkeypatch.setattr(subprocess, "run", Mock(return_value=_ok_result()))

        publish(settings, relative_url_root="/team-a/redmine7", redmine_bind=38180)

        config_path = Path(settings.apache_publish_dir) / "redmine7.conf"
        content = config_path.read_text(encoding="utf-8")
        assert content.startswith(_MANAGED_MARKER)
        assert "ProxyPass /team-a/redmine7 http://127.0.0.1:38180/team-a/redmine7" in content
        assert (
            "ProxyPassReverse /team-a/redmine7 http://127.0.0.1:38180/team-a/redmine7"
            in content
        )

    def test_runs_configtest_then_reload_without_shell(self, tmp_path, monkeypatch) -> None:
        calls = []

        def fake_run(args, **kwargs):
            calls.append((args, kwargs))
            return _ok_result()

        monkeypatch.setattr(subprocess, "run", fake_run)
        settings = _settings(tmp_path)

        publish(settings, relative_url_root="/redmine7", redmine_bind=38180)

        assert len(calls) == 2
        configtest_args, configtest_kwargs = calls[0]
        reload_args, reload_kwargs = calls[1]
        assert configtest_args == ["apachectl", "configtest"]
        assert reload_args == ["systemctl", "reload", "httpd"]
        assert "shell" not in configtest_kwargs
        assert "shell" not in reload_kwargs


class TestPublishRollback:
    def test_removes_newly_written_file_and_does_not_reload_when_configtest_fails(
        self, tmp_path, monkeypatch
    ) -> None:
        run_mock = Mock(return_value=_fail_result(b"Syntax error on line 1"))
        monkeypatch.setattr(subprocess, "run", run_mock)
        settings = _settings(tmp_path)

        with pytest.raises(PublishError, match="Syntax error on line 1"):
            publish(settings, relative_url_root="/redmine7", redmine_bind=38180)

        assert not (Path(settings.apache_publish_dir) / "redmine7.conf").exists()
        assert run_mock.call_count == 1  # reloadは呼ばれない

    def test_restores_previous_content_when_configtest_fails_on_existing_managed_file(
        self, tmp_path, monkeypatch
    ) -> None:
        settings = _settings(tmp_path)
        config_path = Path(settings.apache_publish_dir) / "redmine7.conf"
        previous_content = (
            f"{_MANAGED_MARKER}\n"
            "ProxyPass /redmine7 http://127.0.0.1:38100/redmine7\n"
            "ProxyPassReverse /redmine7 http://127.0.0.1:38100/redmine7\n"
        )
        config_path.write_text(previous_content, encoding="utf-8")
        monkeypatch.setattr(subprocess, "run", Mock(return_value=_fail_result()))

        with pytest.raises(PublishError):
            publish(settings, relative_url_root="/redmine7", redmine_bind=38180)

        assert config_path.read_text(encoding="utf-8") == previous_content

    def test_rolls_back_file_and_raises_when_reload_fails(self, tmp_path, monkeypatch) -> None:
        results = [_ok_result(), _fail_result(b"httpd.service is not active")]
        monkeypatch.setattr(subprocess, "run", Mock(side_effect=lambda *a, **k: results.pop(0)))
        settings = _settings(tmp_path)

        with pytest.raises(PublishError, match="httpd.service is not active"):
            publish(settings, relative_url_root="/redmine7", redmine_bind=38180)

        assert not (Path(settings.apache_publish_dir) / "redmine7.conf").exists()


class TestPublishManagedFileProtection:
    def test_raises_and_does_not_overwrite_unmanaged_existing_file(
        self, tmp_path, monkeypatch
    ) -> None:
        """OPB-REQ-F0624-1: apache_publish_dirの設定誤りで無関係な既存ファイルと衝突した
        場合、管理マーカーが無ければ一切変更しない"""
        settings = _settings(tmp_path)
        config_path = Path(settings.apache_publish_dir) / "redmine7.conf"
        foreign_content = "# hand-written ssl config, unrelated to opbase\n"
        config_path.write_text(foreign_content, encoding="utf-8")
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)

        with pytest.raises(PublishError):
            publish(settings, relative_url_root="/redmine7", redmine_bind=38180)

        assert config_path.read_text(encoding="utf-8") == foreign_content
        run_mock.assert_not_called()


class TestUnpublish:
    def test_noop_when_file_does_not_exist(self, tmp_path, monkeypatch) -> None:
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)
        settings = _settings(tmp_path)

        unpublish(settings, relative_url_root="/redmine7")  # 例外を送出しない

        run_mock.assert_not_called()

    def test_deletes_file_and_runs_configtest_then_reload_on_success(
        self, tmp_path, monkeypatch
    ) -> None:
        settings = _settings(tmp_path)
        config_path = Path(settings.apache_publish_dir) / "redmine7.conf"
        config_path.write_text(
            f"{_MANAGED_MARKER}\nProxyPass /redmine7 http://127.0.0.1:38180/redmine7\n",
            encoding="utf-8",
        )
        run_mock = Mock(return_value=_ok_result())
        monkeypatch.setattr(subprocess, "run", run_mock)

        unpublish(settings, relative_url_root="/redmine7")

        assert not config_path.exists()
        assert run_mock.call_count == 2

    def test_restores_file_and_raises_when_configtest_fails(self, tmp_path, monkeypatch) -> None:
        settings = _settings(tmp_path)
        config_path = Path(settings.apache_publish_dir) / "redmine7.conf"
        previous_content = (
            f"{_MANAGED_MARKER}\nProxyPass /redmine7 http://127.0.0.1:38180/redmine7\n"
        )
        config_path.write_text(previous_content, encoding="utf-8")
        monkeypatch.setattr(subprocess, "run", Mock(return_value=_fail_result()))

        with pytest.raises(PublishError):
            unpublish(settings, relative_url_root="/redmine7")

        assert config_path.read_text(encoding="utf-8") == previous_content

    def test_restores_file_and_raises_when_reload_fails(self, tmp_path, monkeypatch) -> None:
        settings = _settings(tmp_path)
        config_path = Path(settings.apache_publish_dir) / "redmine7.conf"
        previous_content = (
            f"{_MANAGED_MARKER}\nProxyPass /redmine7 http://127.0.0.1:38180/redmine7\n"
        )
        config_path.write_text(previous_content, encoding="utf-8")
        results = [_ok_result(), _fail_result()]
        monkeypatch.setattr(subprocess, "run", Mock(side_effect=lambda *a, **k: results.pop(0)))

        with pytest.raises(PublishError):
            unpublish(settings, relative_url_root="/redmine7")

        assert config_path.read_text(encoding="utf-8") == previous_content

    def test_raises_and_does_not_delete_unmanaged_existing_file(
        self, tmp_path, monkeypatch
    ) -> None:
        settings = _settings(tmp_path)
        config_path = Path(settings.apache_publish_dir) / "redmine7.conf"
        foreign_content = "# hand-written ssl config, unrelated to opbase\n"
        config_path.write_text(foreign_content, encoding="utf-8")
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)

        with pytest.raises(PublishError):
            unpublish(settings, relative_url_root="/redmine7")

        assert config_path.exists()
        run_mock.assert_not_called()


class TestCheckPreflight:
    """OPB-REQ-F0709(i): 公開設定の自動化を行う場合のみ、書き込み先ディレクトリの書き込み
    可否と、Apacheが読み込んでいる設定全体に対する公開パスの重複を確認する。
    1D-DESIGN-proxyhub.md「5.4 事前チェック(i)の追加」参照。"""

    def test_returns_empty_dict_when_apache_publish_dir_not_configured(
        self, tmp_path, monkeypatch
    ) -> None:
        settings = _settings(tmp_path, apache_publish_dir=None)
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)

        result = check_preflight(settings, relative_url_root="/redmine7")

        assert result == {}
        run_mock.assert_not_called()

    def test_apache_publish_dir_writable_true_when_writable(self, tmp_path, monkeypatch) -> None:
        settings = _settings(tmp_path)
        monkeypatch.setattr(
            subprocess, "run", Mock(return_value=_includes_result([]))
        )

        result = check_preflight(settings, relative_url_root="/redmine7")

        assert result["apache_publish_dir_writable"] is True

    def test_apache_publish_dir_writable_false_when_write_fails(self, tmp_path, monkeypatch) -> None:
        settings = _settings(tmp_path)
        monkeypatch.setattr(
            subprocess, "run", Mock(return_value=_includes_result([]))
        )
        monkeypatch.setattr(Path, "write_text", Mock(side_effect=OSError("no space left")))

        result = check_preflight(settings, relative_url_root="/redmine7")

        assert result["apache_publish_dir_writable"] is False

    def test_apache_publish_check_ok_false_when_includes_command_fails(
        self, tmp_path, monkeypatch
    ) -> None:
        settings = _settings(tmp_path)
        monkeypatch.setattr(subprocess, "run", Mock(return_value=_fail_result()))

        result = check_preflight(settings, relative_url_root="/redmine7")

        assert result["apache_publish_check_ok"] is False
        assert "apache_publish_no_conflict" not in result
        assert "apache_publish_conflict_file" not in result

    def test_apache_publish_check_ok_false_when_no_file_paths_extracted(
        self, tmp_path, monkeypatch
    ) -> None:
        settings = _settings(tmp_path)
        unparseable = Mock(returncode=0, stdout=b"Syntax OK\n", stderr=b"")
        monkeypatch.setattr(subprocess, "run", Mock(return_value=unparseable))

        result = check_preflight(settings, relative_url_root="/redmine7")

        assert result["apache_publish_check_ok"] is False

    def test_apache_publish_no_conflict_true_when_no_matching_proxy_pass(
        self, tmp_path, monkeypatch
    ) -> None:
        settings = _settings(tmp_path)
        other_conf = tmp_path / "other.conf"
        other_conf.write_text("ProxyPass /grafana http://127.0.0.1:3000\n", encoding="utf-8")
        monkeypatch.setattr(
            subprocess, "run", Mock(return_value=_includes_result([other_conf]))
        )

        result = check_preflight(settings, relative_url_root="/redmine7")

        assert result["apache_publish_no_conflict"] is True
        assert result["apache_publish_conflict_file"] is None

    def test_apache_publish_no_conflict_false_on_exact_match(self, tmp_path, monkeypatch) -> None:
        settings = _settings(tmp_path)
        existing_conf = tmp_path / "redmine7.conf"
        existing_conf.write_text("ProxyPass /redmine7 http://127.0.0.1:38180\n", encoding="utf-8")
        monkeypatch.setattr(
            subprocess, "run", Mock(return_value=_includes_result([existing_conf]))
        )

        result = check_preflight(settings, relative_url_root="/redmine7")

        assert result["apache_publish_no_conflict"] is False
        assert result["apache_publish_conflict_file"] == str(existing_conf)

    @pytest.mark.parametrize(
        ("existing_path", "candidate"),
        [
            ("/redmine", "/redmine7"),  # 既存が候補の前方一致
            ("/redmine7", "/redmine"),  # 候補が既存の前方一致
        ],
    )
    def test_apache_publish_no_conflict_false_on_prefix_overlap_both_directions(
        self, tmp_path, monkeypatch, existing_path, candidate
    ) -> None:
        """Apacheの ProxyPass は文字列の前方一致でマッチするため、完全一致でなくても
        前方一致なら実際に干渉しうる（ユーザー承認済みの安全側判断）"""
        settings = _settings(tmp_path)
        existing_conf = tmp_path / "existing.conf"
        existing_conf.write_text(
            f"ProxyPass {existing_path} http://127.0.0.1:38180\n", encoding="utf-8"
        )
        monkeypatch.setattr(
            subprocess, "run", Mock(return_value=_includes_result([existing_conf]))
        )

        result = check_preflight(settings, relative_url_root=candidate)

        assert result["apache_publish_no_conflict"] is False
        assert result["apache_publish_conflict_file"] == str(existing_conf)

    def test_apache_publish_conflict_file_identifies_offending_file(
        self, tmp_path, monkeypatch
    ) -> None:
        settings = _settings(tmp_path)
        clean_conf = tmp_path / "clean.conf"
        clean_conf.write_text("ProxyPass /grafana http://127.0.0.1:3000\n", encoding="utf-8")
        conflicting_conf = tmp_path / "conflicting.conf"
        conflicting_conf.write_text(
            "ProxyPass /redmine7 http://127.0.0.1:38180\n", encoding="utf-8"
        )
        monkeypatch.setattr(
            subprocess,
            "run",
            Mock(return_value=_includes_result([clean_conf, conflicting_conf])),
        )

        result = check_preflight(settings, relative_url_root="/redmine7")

        assert result["apache_publish_conflict_file"] == str(conflicting_conf)


class TestCheckStatus:
    """OPB-REQ-F0803: 既存インスタンス向けの読み取り専用の公開設定状態チェック。
    1E-DESIGN-instance-detail-display.md参照。"""

    def test_returns_unconfigured_when_apache_publish_dir_not_configured(
        self, tmp_path, monkeypatch
    ) -> None:
        settings = _settings(tmp_path, apache_publish_dir=None)
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)

        result = check_status(settings, relative_url_root="/redmine7", redmine_bind=38180)

        assert result == {"status": "unconfigured"}
        run_mock.assert_not_called()

    def test_returns_unconfigured_when_file_does_not_exist(self, tmp_path, monkeypatch) -> None:
        settings = _settings(tmp_path)
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)

        result = check_status(settings, relative_url_root="/redmine7", redmine_bind=38180)

        assert result == {"status": "unconfigured"}
        run_mock.assert_not_called()

    def test_returns_normal_when_content_matches_current_config(
        self, tmp_path, monkeypatch
    ) -> None:
        settings = _settings(tmp_path)
        config_path = Path(settings.apache_publish_dir) / "redmine7.conf"
        config_path.write_text(
            f"{_MANAGED_MARKER}\n"
            "ProxyPass /redmine7 http://127.0.0.1:38180/redmine7\n"
            "ProxyPassReverse /redmine7 http://127.0.0.1:38180/redmine7\n",
            encoding="utf-8",
        )
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)

        result = check_status(settings, relative_url_root="/redmine7", redmine_bind=38180)

        assert result == {"status": "normal"}
        run_mock.assert_not_called()

    def test_returns_abnormal_when_content_does_not_match_current_config(
        self, tmp_path, monkeypatch
    ) -> None:
        """redmine_bindが変わった等で、ファイルの内容が現在の設定から生成されるべき
        内容と一致しない場合は異常として扱う。"""
        settings = _settings(tmp_path)
        config_path = Path(settings.apache_publish_dir) / "redmine7.conf"
        config_path.write_text(
            f"{_MANAGED_MARKER}\n"
            "ProxyPass /redmine7 http://127.0.0.1:19999/redmine7\n"
            "ProxyPassReverse /redmine7 http://127.0.0.1:19999/redmine7\n",
            encoding="utf-8",
        )
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)

        result = check_status(settings, relative_url_root="/redmine7", redmine_bind=38180)

        assert result == {"status": "abnormal"}
        run_mock.assert_not_called()

    def test_returns_abnormal_when_file_has_no_proxy_pass_directive(
        self, tmp_path, monkeypatch
    ) -> None:
        """ProxyPass行自体が無いファイルは、publish()/unpublish()と異なり例外にせず
        「異常」として報告する（読み取り専用のため書き込みは行わない）。"""
        settings = _settings(tmp_path)
        config_path = Path(settings.apache_publish_dir) / "redmine7.conf"
        config_path.write_text("# hand-edited, not managed by opbase\n", encoding="utf-8")
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)

        result = check_status(settings, relative_url_root="/redmine7", redmine_bind=38180)

        assert result == {"status": "abnormal"}
        run_mock.assert_not_called()

    def test_returns_normal_when_manually_managed_but_destination_correct(
        self, tmp_path, monkeypatch
    ) -> None:
        """管理マーカー無し・コメント文言が異なる・行き先URLの末尾スラッシュ有りの
        手作業ファイルでも、apache_publish_dir配下にあり実際の転送先が正しければ
        「正常」として扱う（実機で手作業管理ファイルが誤って「異常」と表示された件への対応、
        design_log.md参照）。"""
        settings = _settings(tmp_path)
        config_path = Path(settings.apache_publish_dir) / "redmine7.conf"
        config_path.write_text(
            "# 手作業で管理する公開設定（opbaseの管理外）\n"
            "ProxyPass        /redmine7 http://127.0.0.1:38180/redmine7/\n"
            "ProxyPassReverse /redmine7 http://127.0.0.1:38180/redmine7/\n",
            encoding="utf-8",
        )
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)

        result = check_status(settings, relative_url_root="/redmine7", redmine_bind=38180)

        assert result == {"status": "normal"}
        run_mock.assert_not_called()

    def test_returns_abnormal_when_manually_managed_and_destination_wrong(
        self, tmp_path, monkeypatch
    ) -> None:
        """手作業ファイルであっても、転送先ポートが現在の設定と異なれば「異常」のまま。"""
        settings = _settings(tmp_path)
        config_path = Path(settings.apache_publish_dir) / "redmine7.conf"
        config_path.write_text(
            "# 手作業で管理する公開設定（opbaseの管理外）\n"
            "ProxyPass        /redmine7 http://127.0.0.1:19999/redmine7/\n"
            "ProxyPassReverse /redmine7 http://127.0.0.1:19999/redmine7/\n",
            encoding="utf-8",
        )
        run_mock = Mock()
        monkeypatch.setattr(subprocess, "run", run_mock)

        result = check_status(settings, relative_url_root="/redmine7", redmine_bind=38180)

        assert result == {"status": "abnormal"}
        run_mock.assert_not_called()
