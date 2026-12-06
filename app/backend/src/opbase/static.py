"""StaticAssetHandler: ビルド済みSvelte静的アセット配信、window.__OPBASE_BASE__注入
(20-DESIGN-INTERNAL.md参照)

対応要件: OPB-REQ-F0104, OPB-REQ-F0014
"""
from __future__ import annotations

import json
import os

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

_DIST_DIR = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "frontend", "dist"
)  # .../app/backend/src/opbase -> .../app/frontend/dist


def _safe_js_string_literal(value: str) -> str:
    """<script>タグ内へ埋め込むJS文字列リテラルを安全に生成する。json.dumps()だけでは
    `"`等は正しくエスケープされるが、値の中に`</script>`という文字列が含まれる場合、
    JSエンジンより先にHTMLパーサーがそこでscriptタグを閉じてしまいXSSになりうるため、
    `</`を`<\\/`へ追加で置換する（json.dumpsは`/`をエスケープしないため必須）。
    OPB-REQ-F0014: OPBASE_APP_TITLEは運用者が任意の文字列を設定できるため必要な対策。"""
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


def serve_index(relative_url_root: str | None, app_title: str | None = None) -> HTMLResponse:
    base_path = relative_url_root or ""
    title_injection = f"window.__OPBASE_APP_TITLE__ = {_safe_js_string_literal(app_title or '')};"
    injection = (
        f'<script>window.__OPBASE_BASE__ = "{base_path}"; {title_injection}</script>'
    )

    index_path = os.path.join(_DIST_DIR, "index.html")
    if os.path.exists(index_path):
        # ビルド済みSvelte成果物のindex.htmlをそのまま配信し、base path注入だけ行う。
        with open(index_path, encoding="utf-8") as f:
            html = f.read()
        html = html.replace("<head>", f"<head>\n    {injection}", 1)
    else:
        # frontend未ビルド時の開発用フォールバック
        html = f"""<!doctype html>
<html>
<head>
<meta charset="utf-8" />
{injection}
</head>
<body>
<div id="app"></div>
<p>frontend is not built yet (app/frontend/dist not found)</p>
</body>
</html>
"""
    return HTMLResponse(content=html)


def mount_static_assets(app: FastAPI) -> None:
    assets_dir = os.path.join(_DIST_DIR, "assets")
    if os.path.isdir(assets_dir):
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")
