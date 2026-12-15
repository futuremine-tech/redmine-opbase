"""PluginReflectRoutes: プラグインの予約と反映のAPI
(1G-DESIGN-plugin-management.md 7.2節参照)

予約の追加時に、入力値を検証し（plugin_input.py。400 invalid_input）、導入済みプラグイン
（state_cacheのplugins）の名前と比較して追加・更新を決める。予約の操作は反映の実行中でも
受け付ける。

対応要件: OPB-REQ-F0810, F0811, F0812, F0813, F0814, F0815, F0819
"""
from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.targets import plugin_input
from opbase.targets.instance_operation_service import OperationConflictError
from opbase.targets.job_slot import JobSlotBusyError
from opbase.targets.plugin_reflect_service import (
    BackupExistsError,
    NoReservationsError,
    NotRunningError,
    PluginReflectService,
    PreflightFailedError,
)
from opbase.targets.plugin_reservation_store import PluginReservationStore, Reservation
from opbase.targets.registry import TargetEntry
from opbase.targets.state_cache import _target_id


def create_router(
    session_store,
    entries: list[TargetEntry],
    state_cache,
    reservations: PluginReservationStore,
    plugin_reflect_service: PluginReflectService,
) -> APIRouter:
    router = APIRouter()

    def _require_login(request: Request):
        cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
        return session_store.verify(cookie_value) if cookie_value else None

    def _find_entry(target_id: str) -> TargetEntry | None:
        return next((e for e in entries if _target_id(e) == target_id), None)

    def _guard(request: Request, target_id: str | None = None) -> Response | None:
        """未ログインなら401、対象が無ければ404の応答を返す"""
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        if target_id is not None and _find_entry(target_id) is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return None

    def _reservations_response(items: list[Reservation]) -> Response:
        return JSONResponse({"reservations": [r.to_dict() for r in items]})

    def _invalid(fields: dict[str, str]) -> Response:
        return JSONResponse({"error": "invalid_input", "fields": fields}, status_code=400)

    def _installed_names(target_id: str) -> set[str] | None:
        """導入済みプラグインの名前。取得できていなければNone"""
        state = state_cache.get(target_id)
        plugins = getattr(state, "plugins", None) if state is not None else None
        if plugins is None:
            return None
        return {p.get("name") for p in plugins if isinstance(p, dict) and p.get("name")}

    async def _json_body(request: Request) -> dict:
        try:
            body = await request.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    @router.get("/api/targets/{target_id}/plugin-reservations")
    async def list_reservations(target_id: str, request: Request) -> Response:
        if (denied := _guard(request, target_id)) is not None:
            return denied
        return _reservations_response(reservations.list(target_id))

    @router.post("/api/targets/{target_id}/plugin-reservations")
    async def reserve_add_or_update(target_id: str, request: Request) -> Response:
        """追加・更新の予約。名前が導入済みのプラグインと一致すれば更新、それ以外は追加"""
        if (denied := _guard(request, target_id)) is not None:
            return denied
        body = await _json_body(request)
        url = body.get("url")
        ref = body.get("ref") or None
        name = body.get("name") or None

        fields: dict[str, str] = {}
        url_error = plugin_input.validate_url(url) if isinstance(url, str) else "git URLを入力してください"
        if url_error:
            fields["url"] = url_error
        if ref is not None:
            ref_error = plugin_input.validate_ref(ref) if isinstance(ref, str) else "refの形式が正しくありません"
            if ref_error:
                fields["ref"] = ref_error
        if name is not None:
            name_error = plugin_input.validate_name(name) if isinstance(name, str) else "名前の形式が正しくありません"
            if name_error:
                fields["name"] = name_error
        elif url_error is None:
            name = plugin_input.derive_name(url)
            if name is None:
                fields["name"] = "URLから名前を決められません。名前を入力してください"
        if fields:
            return _invalid(fields)

        installed = _installed_names(target_id) or set()
        kind = "update" if name in installed else "add"
        return _reservations_response(
            reservations.upsert(target_id, Reservation(kind=kind, name=name, url=url, ref=ref))
        )

    @router.post("/api/targets/{target_id}/plugin-reservations/delete")
    async def reserve_delete(target_id: str, request: Request) -> Response:
        if (denied := _guard(request, target_id)) is not None:
            return denied
        body = await _json_body(request)
        name = body.get("name")
        name_error = plugin_input.validate_name(name) if isinstance(name, str) else "名前を指定してください"
        if name_error:
            return _invalid({"name": name_error})
        installed = _installed_names(target_id)
        if installed is None:
            return _invalid({"name": "導入済みのプラグインを取得できていません"})
        if name not in installed:
            return _invalid({"name": "導入済みのプラグインではありません"})
        return _reservations_response(
            reservations.upsert(target_id, Reservation(kind="delete", name=name, url=None, ref=None))
        )

    @router.delete("/api/targets/{target_id}/plugin-reservations/{name}")
    async def cancel_reservation(target_id: str, name: str, request: Request) -> Response:
        if (denied := _guard(request, target_id)) is not None:
            return denied
        return _reservations_response(reservations.remove(target_id, name))

    @router.delete("/api/targets/{target_id}/plugin-reservations")
    async def cancel_all_reservations(target_id: str, request: Request) -> Response:
        if (denied := _guard(request, target_id)) is not None:
            return denied
        reservations.clear(target_id)
        return _reservations_response([])

    @router.post("/api/targets/{target_id}/plugin-reflect")
    async def start_reflect(target_id: str, request: Request) -> Response:
        if (denied := _guard(request, target_id)) is not None:
            return denied
        body = await _json_body(request)
        force = body.get("force_discard_backup") is True
        try:
            await plugin_reflect_service.start(target_id, force_discard_backup=force)
        except JobSlotBusyError:
            return JSONResponse({"error": "job_running"}, status_code=409)
        except OperationConflictError:
            return JSONResponse({"error": "operation_in_progress"}, status_code=409)
        except BackupExistsError as e:
            return JSONResponse({"error": "backup_exists", "backup": e.info}, status_code=409)
        except NoReservationsError:
            return JSONResponse({"error": "no_reservations"}, status_code=400)
        except PreflightFailedError as e:
            return JSONResponse({"error": "preflight_failed", "message": e.message}, status_code=400)
        return JSONResponse({"status": "running"})

    @router.post("/api/plugin-reflect/cancel")
    async def cancel_reflect(request: Request) -> Response:
        if (denied := _guard(request)) is not None:
            return denied
        try:
            await plugin_reflect_service.cancel()
        except NotRunningError:
            return JSONResponse({"error": "not_running"}, status_code=409)
        return JSONResponse({"status": "running"})

    @router.post("/api/plugin-reflect/acknowledge")
    async def acknowledge_reflect(request: Request) -> Response:
        if (denied := _guard(request)) is not None:
            return denied
        plugin_reflect_service.acknowledge()
        return JSONResponse({"status": "idle"})

    return router
