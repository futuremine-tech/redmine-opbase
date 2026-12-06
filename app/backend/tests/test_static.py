"""StaticAssetHandler の単体テスト

対応要件: OPB-REQ-F0103, OPB-REQ-F0014, OPB-REQ-F0104
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from opbase import static
from opbase.static import mount_static_assets, serve_index


def test_serve_index_injects_relative_url_root() -> None:
    """OPB-REQ-F0103: relative_url_root設定時にwindow.__OPBASE_BASE__へ該当パスを注入する"""
    response = serve_index("/opbase")
    body = response.body.decode("utf-8")
    assert 'window.__OPBASE_BASE__ = "/opbase"' in body


def test_serve_index_injects_empty_string_when_root() -> None:
    """OPB-REQ-F0103: 未設定時は空文字を注入する"""
    response = serve_index(None)
    body = response.body.decode("utf-8")
    assert 'window.__OPBASE_BASE__ = ""' in body


def test_serve_index_injects_app_title() -> None:
    """OPB-REQ-F0014: app_title指定時にwindow.__OPBASE_APP_TITLE__へその値を注入する
    （19-DESIGN-header-and-auth-events.md参照。ensure_ascii=Falseで注入し、生HTML上でも
    日本語がそのまま読めることを期待する）"""
    response = serve_index("/opbase", "Redmine運用基盤(opbase)")
    body = response.body.decode("utf-8")
    assert 'window.__OPBASE_APP_TITLE__ = "Redmine運用基盤(opbase)";' in body


def test_serve_index_injects_empty_app_title_when_unset() -> None:
    """OPB-REQ-F0014: app_title未指定時は空文字を注入する（既定値はアプリ側に持たない）"""
    response = serve_index("/opbase")
    body = response.body.decode("utf-8")
    assert "window.__OPBASE_APP_TITLE__ = \"\";" in body


def test_serve_index_escapes_app_title_special_characters() -> None:
    """OPB-REQ-F0014: 引用符・</script>等を含むタイトルでもJS文字列として安全に埋め込まれる
    （json.dumps相当のエスケープを想定、19-DESIGN-header-and-auth-events.md「設計判断」参照）"""
    response = serve_index("/opbase", 'evil"</script><script>alert(1)</script>')
    body = response.body.decode("utf-8")
    assert "<script>alert(1)</script>" not in body
    assert "__OPBASE_APP_TITLE__" in body


def test_mount_static_assets_serves_js_and_css_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """OPB-REQ-F0104: ビルド済みSvelte成果物のJS・CSS等の静的アセットが`/assets/`配下から
    配信される（index.htmlへの値の注入だけでなく、実際のアセットファイル配信自体を検証する）"""
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    (assets_dir / "index-abc123.js").write_text("console.log('opbase');", encoding="utf-8")
    (assets_dir / "index-abc123.css").write_text("body { color: red; }", encoding="utf-8")
    monkeypatch.setattr(static, "_DIST_DIR", str(tmp_path))

    app = FastAPI()
    mount_static_assets(app)
    client = TestClient(app)

    js_response = client.get("/assets/index-abc123.js")
    assert js_response.status_code == 200
    assert js_response.text == "console.log('opbase');"

    css_response = client.get("/assets/index-abc123.css")
    assert css_response.status_code == 200
    assert css_response.text == "body { color: red; }"
