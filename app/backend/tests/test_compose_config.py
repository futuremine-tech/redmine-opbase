"""構成定義（docker-compose.yml・prometheus/prometheus.yml・opbase.cnf.sample）の検証

develop/docs/TEST-MATRIX.md「未カバーの観点」で指摘されていた、これらの構成定義ファイル自体の
内容を検証する手段が無い問題への対応（OPB #10）。docker daemonを起動せず、ファイルの静的な内容の
みを検証する。

[OPB-REQ-F0102]（Grafana/Prometheusの永続化ボリュームが再作成後もデータを保持すること）は、
実際にコンテナを再作成しないと検証できない動作のため、本ファイルでは「永続化ボリュームが
正しく定義されていること」までを検証し、実際の保持動作そのものは手動確認シナリオ
（develop/docs/20-DESIGN-INTERNAL.md「設計（INTERNAL）」手動確認シナリオ4、実施済み）で担保する。

対応要件: OPB-REQ-F0003, OPB-REQ-F0014, OPB-REQ-F0101, OPB-REQ-F0102, OPB-REQ-F0107,
OPB-REQ-F0502, OPB-REQ-F0506
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
OPBASE_SRC = REPO_ROOT / "app" / "backend" / "src" / "opbase"

ENV_VAR_PATTERN = re.compile(r'os\.environ\.get\("(OPBASE_[A-Z0-9_]+)"')


def _env_vars_read_by_backend() -> set[str]:
    """config.py・thresholds.pyが実際に読む OPBASE_* 環境変数名を、ソースコードから収集する

    sample側の項目一覧をハードコードで二重管理せず、実装が読む変数名から動的に導出することで、
    将来環境変数が追加されても本テストが自動的に追従する。
    """
    names: set[str] = set()
    for path in (OPBASE_SRC / "config.py", OPBASE_SRC / "events" / "thresholds.py"):
        text = path.read_text(encoding="utf-8")
        names.update(ENV_VAR_PATTERN.findall(text))
    return names


def _load_compose() -> dict:
    return yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


def _load_prometheus_config() -> dict:
    return yaml.safe_load(
        (REPO_ROOT / "prometheus" / "prometheus.yml").read_text(encoding="utf-8")
    )


def test_sample_documents_all_settings_the_backend_reads() -> None:
    """OPB-REQ-F0003 正常系: config.py/thresholds.pyが読む全設定項目がsampleに含まれ、
    各項目の直前にコメント行があること"""
    sample_lines = (REPO_ROOT / "opbase.cnf.sample").read_text(encoding="utf-8").splitlines()

    documented: dict[str, int] = {}
    for index, line in enumerate(sample_lines):
        match = re.match(r"#?\s*(OPBASE_[A-Z0-9_]+)=", line)
        if match:
            documented[match.group(1)] = index

    missing = _env_vars_read_by_backend() - documented.keys()
    assert not missing, f"opbase.cnf.sampleに記載が無い設定項目: {sorted(missing)}"

    for name, index in documented.items():
        if name not in _env_vars_read_by_backend():
            continue
        preceding = next(
            (sample_lines[i] for i in range(index - 1, -1, -1) if sample_lines[i].strip()),
            "",
        )
        assert preceding.strip().startswith("#"), (
            f"{name}の直前の行がコメントではない: {preceding!r}"
        )


def test_sample_sets_app_title_reference_value() -> None:
    """OPB-REQ-F0014 正常系: sampleのOPBASE_APP_TITLEがコメントアウトされず、
    値が空でないこと（参考値として設定済み）"""
    sample_text = (REPO_ROOT / "opbase.cnf.sample").read_text(encoding="utf-8")
    match = re.search(r"^OPBASE_APP_TITLE=(.*)$", sample_text, re.MULTILINE)
    assert match is not None, "OPBASE_APP_TITLEがコメントアウトされずに設定されていない"
    assert match.group(1).strip() != "", "OPBASE_APP_TITLEの参考値が空になっている"


def test_compose_only_app_service_publishes_host_ports() -> None:
    """OPB-REQ-F0101 正常系・権限違い: app以外の全サービスにportsが定義されていないこと
    （Grafanaへホストから直接到達できないことも、同じ検証で確認する）"""
    services = _load_compose()["services"]
    assert set(services) == {"app", "grafana", "prometheus", "blackbox-exporter"}
    for name, definition in services.items():
        if name == "app":
            continue
        assert "ports" not in definition, f"{name}サービスがホストへポートを公開している"


def test_compose_app_default_host_binding() -> None:
    """OPB-REQ-F0107 正常系: appのホスト公開既定値が127.0.0.1:38180であること"""
    app = _load_compose()["services"]["app"]
    assert app["ports"] == ["127.0.0.1:38180:8080"]


def test_compose_declares_persistent_volumes_for_grafana_and_prometheus() -> None:
    """OPB-REQ-F0102 正常系（静的裏付け）: grafana・prometheusそれぞれに専用の永続化ボリュームが
    定義されていること。実際にdocker compose down→upを経て保持されることの確認は、
    20-DESIGN-INTERNAL.md「設計（INTERNAL）」手動確認シナリオ4（実施済み）で担保する"""
    compose = _load_compose()
    assert set(compose["volumes"]) >= {"grafana-data", "prometheus-data"}

    grafana_volumes = compose["services"]["grafana"]["volumes"]
    assert "grafana-data:/var/lib/grafana" in grafana_volumes

    prometheus_volumes = compose["services"]["prometheus"]["volumes"]
    assert "prometheus-data:/prometheus" in prometheus_volumes


def test_prometheus_default_scrape_interval() -> None:
    """OPB-REQ-F0502 正常系: Prometheusのscrape間隔の既定値が15秒であること"""
    config = _load_prometheus_config()
    assert config["global"]["scrape_interval"] == "15s"


def test_prometheus_blackbox_probe_interval() -> None:
    """OPB-REQ-F0506 境界値: blackbox_exporterによるプローブ間隔の既定値が1分であること"""
    config = _load_prometheus_config()
    jobs = {job["job_name"]: job for job in config["scrape_configs"]}
    assert jobs["blackbox-http"]["scrape_interval"] == "1m"
