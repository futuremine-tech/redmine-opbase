"""構成定義（docker-compose.yml・prometheus/prometheus.yml・opbase.cnf.sample）の検証

develop/docs/TEST-MATRIX.md「未カバーの観点」で指摘されていた、これらの構成定義ファイル自体の
内容を検証する手段が無い問題への対応（OPB #10）。docker daemonを起動せず、ファイルの静的な内容の
みを検証する。

[OPB-REQ-F0102]（Grafana/Prometheusの永続化ボリュームが再作成後もデータを保持すること）は、
実際にコンテナを再作成しないと検証できない動作のため、本ファイルでは「永続化ボリュームが
正しく定義されていること」までを検証し、実際の保持動作そのものは手動確認シナリオ
（develop/docs/20-DESIGN-INTERNAL.md「設計（INTERNAL）」手動確認シナリオ4、実施済み）で担保する。

対応要件: OPB-REQ-F0003, OPB-REQ-F0014, OPB-REQ-F0101, OPB-REQ-F0102, OPB-REQ-F0107,
OPB-REQ-F0109, OPB-REQ-F0110, OPB-REQ-F0502, OPB-REQ-F0506, OPB-REQ-F0632
"""
from __future__ import annotations

import re
import subprocess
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


def test_compose_app_mounts_auth_component_socket_directory() -> None:
    """OPB-REQ-F0632 正常系（静的裏付け）: 認証コンポーネントの待ち受けソケットを、ファイル
    ではなくディレクトリごとappへマウントし、backendの既定のソケットパスと一致すること"""
    from opbase.main import DEFAULT_AUTH_SOCKET_PATH

    app_volumes = _load_compose()["services"]["app"]["volumes"]
    assert "/run/opbase-auth:/run/opbase-auth" in app_volumes
    assert str(Path(DEFAULT_AUTH_SOCKET_PATH).parent) == "/run/opbase-auth"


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


PROXY_BUILD_ARGS = {
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "NO_PROXY",
    "no_proxy",
}
EXTRA_CA_DIR = REPO_ROOT / "app" / "extra-ca-certs"


def _app_build_args() -> list:
    build = _load_compose()["services"]["app"]["build"]
    assert isinstance(build, dict), "appのbuildはcontext・argsを持つ形式で定義する"
    return build["args"]


def _dockerfile_stages() -> dict[str, str]:
    """app/Dockerfileをステージ名（FROM ... AS <名前>）ごとの本文に分割する"""
    text = (REPO_ROOT / "app" / "Dockerfile").read_text(encoding="utf-8")
    text = text.replace("\\\n", " ")  # 行継続を1行に連結する
    stages: dict[str, str] = {}
    name = None
    for line in text.splitlines():
        m = re.match(r"FROM\s+\S+\s+AS\s+(\S+)", line)
        if m:
            name = m.group(1)
            stages[name] = ""
        elif name is not None:
            stages[name] += line + "\n"
    return stages


def _run_lines(stage_body: str) -> list[str]:
    return [ln for ln in stage_body.splitlines() if ln.startswith("RUN ")]


def test_compose_app_build_args_pass_through_proxy_variables_without_values() -> None:
    """OPB-REQ-F0109 正常系: 6つのプロキシ関連変数を、値を持たない形式でビルド引数に定義する

    値なし（`- HTTP_PROXY`）にすることで、ホスト側で未設定の変数が空文字として渡らない。
    """
    args = _app_build_args()
    assert isinstance(args, list)
    assert all("=" not in a for a in args), "値を固定せず、ホストの環境変数を取り込む形式にする"
    assert PROXY_BUILD_ARGS <= set(args)


def test_compose_app_build_args_define_both_cases_of_every_proxy_variable() -> None:
    """OPB-REQ-F0109 境界値: 大文字・小文字の両方が、ちょうど6種類定義されている"""
    assert set(_app_build_args()) == PROXY_BUILD_ARGS


def test_extra_ca_certs_directory_exists_in_clean_checkout() -> None:
    """OPB-REQ-F0110 境界値: 証明書未配置のクローン直後でも、COPY元のディレクトリが存在する

    `.gitkeep`が実在し、かつGit管理対象外でないこと（除外されるとクローン後にディレクトリが
    存在せず、DockerfileのCOPYが失敗する）。
    """
    gitkeep = EXTRA_CA_DIR / ".gitkeep"
    assert gitkeep.is_file()
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", "app/extra-ca-certs/.gitkeep"],
        cwd=REPO_ROOT, capture_output=True,
    ).returncode == 0
    assert not ignored


def test_extra_ca_certs_are_ignored_by_git_except_gitkeep() -> None:
    """OPB-REQ-F0110 権限違い: 配置した証明書はGit管理対象外で、`.gitkeep`のみ管理対象"""
    def ignored(path: str) -> bool:
        r = subprocess.run(
            ["git", "check-ignore", "-q", path], cwd=REPO_ROOT, capture_output=True
        )
        return r.returncode == 0

    assert ignored("app/extra-ca-certs/corp-proxy.crt")
    assert not ignored("app/extra-ca-certs/.gitkeep")


def test_dockerfile_frontend_stage_trusts_extra_ca_only_when_certs_exist() -> None:
    """OPB-REQ-F0110 正常系: frontend-buildは、証明書が存在する場合のみ`npm ci`でNODE_EXTRA_CA_CERTSを使う"""
    body = _dockerfile_stages()["frontend-build"]
    assert "COPY extra-ca-certs/ " in body
    assert not re.search(r"^ENV\s+NODE_EXTRA_CA_CERTS", body, re.M), "無条件のENVにしない"
    npm_ci = [ln for ln in _run_lines(body) if "npm ci" in ln]
    assert len(npm_ci) == 1
    run = npm_ci[0]
    assert re.search(r"if ls \S*\*\.crt", run)
    assert run.index("NODE_EXTRA_CA_CERTS") < run.index("npm ci")
    # 証明書の取り込みは、npm ciのキャッシュを正しく無効化するためpackage.jsonのCOPYより前
    assert body.index("COPY extra-ca-certs/ ") < body.index("COPY frontend/package.json")


def test_dockerfile_runtime_stage_trusts_extra_ca_for_pip_and_uv() -> None:
    """OPB-REQ-F0110 正常系: runtimeは、`pip install uv`の前にCAストアを更新し、証明書が存在する場合のみuv syncでSSL_CERT_FILEを使う"""
    body = _dockerfile_stages()["runtime"]
    assert "COPY extra-ca-certs/ /usr/local/share/ca-certificates/" in body
    assert not re.search(r"^ENV\s+SSL_CERT_FILE", body, re.M), "無条件のENVにしない"
    assert body.index("update-ca-certificates") < body.index("pip install")
    uv_sync = [ln for ln in _run_lines(body) if "uv sync" in ln]
    assert len(uv_sync) == 1
    run = uv_sync[0]
    assert re.search(r"if ls \S*\*\.crt", run)
    assert run.index("SSL_CERT_FILE") < run.index("uv sync")
