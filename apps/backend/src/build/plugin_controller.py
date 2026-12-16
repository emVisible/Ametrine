from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import get_relation_db
from src.middleware.tags import ControllerTag
from src.models import BuildWorkspace, User
from src.user.auth.service import get_admin_user

from . import lock
from .control import (ControlError, audit_plugin_action, get_control,
                      list_snapshots, profile_name, read_market_indexes,
                      rollback_profile, set_market_indexes, snapshot_profile,
                      validate_market_url)
from .dsh import EngineSupervisor, get_supervisor
from .service import BuildService

route_plugins = APIRouter(prefix="/build/plugins", tags=[ControllerTag.build])

SAFE_FIELDS = (
    "name",
    "version",
    "enabled",
    "installed",
    "official",
    "availability",
    "description",
    "optional",
    "removable",
    "source",
    "update",
    "readOnlyReason",
    "error",
    "listedByDefault",
)


class InstallIn(BaseModel):
    profile: str = Field("active", pattern="^(active|dev)$")
    spec: str = Field(..., min_length=1, max_length=500)
    enabled: bool = True
    session_id: Optional[str] = None
    approved_builds: list[str] = Field(default_factory=list)
    confirm: bool = False
    confirm_build_scripts: bool = False


class EnabledIn(BaseModel):
    profile: str = Field("active", pattern="^(active|dev)$")
    name: Optional[str] = None
    entry_id: Optional[str] = None
    enabled: bool
    confirm: bool = False


class RemoveIn(BaseModel):
    profile: str = Field("active", pattern="^(active|dev)$")
    name: str
    confirm: bool = False


class UpdateIn(BaseModel):
    profile: str = Field("active", pattern="^(active|dev)$")
    name: str
    version: str
    spec: Optional[str] = None
    session_id: Optional[str] = None
    confirm: bool = False


class ExemptionIn(BaseModel):
    package_version: str
    runtime_version: str
    enabled: bool
    accept_risk: bool = False
    confirm: bool = False


class IndexesIn(BaseModel):
    indexes: list[str]
    confirm: bool = False


class SnapshotIn(BaseModel):
    profile: str = Field("active", pattern="^(active|dev)$")
    label: str = ""


class RollbackIn(BaseModel):
    snapshot_id: str
    confirm: bool = False


def require_confirm(confirm: bool, action: str) -> None:
    if confirm is not True:
        raise HTTPException(
            status_code=422,
            detail=f"{action} 需要 confirm=true 二次确认",
        )


def validate_install_confirmation(
    confirm: bool, approved_builds: list[str], confirm_build_scripts: bool
) -> None:
    require_confirm(confirm, "安装插件")
    if approved_builds and confirm_build_scripts is not True:
        raise HTTPException(
            status_code=422,
            detail="approved_builds 非空时必须显式 confirm_build_scripts=true",
        )


@route_plugins.get("", summary="[Build] 插件与 profile 总览")
async def plugins_overview(
    user: User = Depends(get_admin_user),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    try:
        await supervisor.ensure_profiles()
    except Exception as exc:  # noqa: BLE001
        return {
            "ready": False,
            "error": str(exc),
            "profiles": await supervisor.status(),
            "market_indexes": read_market_indexes(),
            "snapshots": await list_snapshots(),
        }
    control = get_control(supervisor)
    try:
        bundles, plugins, exemptions = await _overview_calls(control)
    except Exception as exc:  # noqa: BLE001
        return {
            "ready": False,
            "error": f"{type(exc).__name__}: {exc}",
            "profiles": await supervisor.status(),
            "market_indexes": read_market_indexes(),
            "snapshots": await list_snapshots(),
        }
    return {
        "ready": True,
        "profiles": await supervisor.status(),
        "bundles": bundles,
        "plugins": plugins,
        "exemptions": exemptions,
        "market_indexes": read_market_indexes(),
        "snapshots": await list_snapshots(),
    }


async def _overview_calls(control) -> tuple[list, list, Any]:
    bundles = await control.call("active", "pluginManager.listBundles", [{}], timeout=90)
    plugins = await control.call("active", "pluginManager.listPlugins", [], timeout=90)
    try:
        exemptions = await control.call(
            "active", "pluginManager.listVersionExemptions", [], timeout=60
        )
    except Exception:  # noqa: BLE001
        exemptions = {}
    safe_bundles = []
    for row in bundles or []:
        item = {key: row.get(key) for key in SAFE_FIELDS if key in row}
        item["rows"] = len(row.get("rows") or [])
        item["overrides"] = len(row.get("overrides") or [])
        safe_bundles.append(item)
    safe_plugins = []
    for row in plugins or []:
        safe_plugins.append(
            {
                "entryId": row.get("entryId"),
                "id": row.get("id"),
                "moduleName": row.get("moduleName"),
                "enabled": row.get("enabled"),
                "readOnlyReason": row.get("readOnlyReason"),
                "patchId": row.get("patchId"),
            }
        )
    return safe_bundles, safe_plugins, exemptions


@route_plugins.get("/snapshots", summary="[Build] profile 快照列表")
async def snapshots(
    profile: Optional[str] = Query(None),
    user: User = Depends(get_admin_user),
):
    return await list_snapshots(profile)


@route_plugins.post("/snapshots", summary="[Build] 保存 profile 快照")
async def snapshot_create(
    body: SnapshotIn,
    user: User = Depends(get_admin_user),
):
    return await snapshot_profile(body.profile, user, label=body.label or "manual")


@route_plugins.post("/rollback", summary="[Build] 回滚 profile")
async def rollback(
    body: RollbackIn,
    user: User = Depends(get_admin_user),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    require_confirm(body.confirm, "回滚 profile")
    try:
        return await rollback_profile(body.snapshot_id, user, supervisor=supervisor)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"回滚失败：{exc}")


@route_plugins.post("/bundles/install", summary="[Build] 安装 bundle")
async def install_bundle(
    body: InstallIn,
    user: User = Depends(get_admin_user),
    supervisor: EngineSupervisor = Depends(get_supervisor),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    validate_install_confirmation(body.confirm, body.approved_builds, body.confirm_build_scripts)
    spec = await _resolve_spec(body.spec, body.session_id, user, relation_db)
    snapshot = await snapshot_profile(body.profile, user, label=f"install:{spec[:80]}")
    control = get_control(supervisor)
    try:
        result = await control.call(
            body.profile,
            "pluginManager.installBundle",
            [spec, {"enabled": body.enabled, "saveExact": True, "approvedBuilds": body.approved_builds}],
            timeout=600,
        )
    except ControlError as exc:
        await audit_plugin_action(
            user, profile=profile_name(body.profile), action="install", target=spec,
            status="failed",
            detail={"message": str(exc), "code": exc.code, "confirm": True,
                    "confirm_build_scripts": body.confirm_build_scripts},
        )
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        await audit_plugin_action(
            user, profile=profile_name(body.profile), action="install", target=spec,
            status="failed",
            detail={"message": str(exc), "confirm": True,
                    "confirm_build_scripts": body.confirm_build_scripts},
        )
        raise HTTPException(status_code=502, detail=f"安装控制调用失败：{exc}")
    await audit_plugin_action(
        user, profile=profile_name(body.profile), action="install", target=spec,
        status="ok" if (result or {}).get("application") != "failed" else "failed",
        detail={"result": result, "snapshot": snapshot["id"], "confirm": True,
                "confirm_build_scripts": body.confirm_build_scripts},
    )
    return {"ok": (result or {}).get("application") != "failed", "snapshot": snapshot, "result": result}


@route_plugins.post("/bundles/enabled", summary="[Build] 启用/停用 bundle")
async def bundle_enabled(
    body: EnabledIn,
    user: User = Depends(get_admin_user),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    require_confirm(body.confirm, "启用/停用 bundle")
    if not body.name:
        raise HTTPException(status_code=422, detail="缺少 bundle name")
    snapshot = await snapshot_profile(body.profile, user, label=f"bundle:{body.name}")
    try:
        result = await get_control(supervisor).call(
            body.profile, "pluginManager.setBundleEnabled", [body.name, body.enabled], timeout=300
        )
    except ControlError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"控制调用失败：{exc}")
    await audit_plugin_action(
        user, profile=profile_name(body.profile), action="bundle_enabled", target=body.name,
        status="ok",
        detail={"enabled": body.enabled, "result": result, "snapshot": snapshot["id"],
                "confirm": True},
    )
    return {"ok": True, "snapshot": snapshot, "result": result}


@route_plugins.post("/rows/enabled", summary="[Build] 启用/停用插件行")
async def row_enabled(
    body: EnabledIn,
    user: User = Depends(get_admin_user),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    require_confirm(body.confirm, "启用/停用插件行")
    if not body.entry_id:
        raise HTTPException(status_code=422, detail="缺少 entry_id")
    snapshot = await snapshot_profile(body.profile, user, label=f"plugin:{body.entry_id[:60]}")
    try:
        result = await get_control(supervisor).call(
            body.profile,
            "pluginManager.setPluginEnabled",
            [body.entry_id, body.enabled],
            timeout=300,
        )
    except ControlError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"控制调用失败：{exc}")
    await audit_plugin_action(
        user, profile=profile_name(body.profile), action="plugin_enabled", target=body.entry_id,
        status="ok",
        detail={"enabled": body.enabled, "snapshot": snapshot["id"], "confirm": True},
    )
    return {"ok": True, "snapshot": snapshot, "result": result}


@route_plugins.post("/bundles/remove", summary="[Build] 卸载 bundle")
async def remove_bundle(
    body: RemoveIn,
    user: User = Depends(get_admin_user),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    require_confirm(body.confirm, "卸载 bundle")
    snapshot = await snapshot_profile(body.profile, user, label=f"remove:{body.name}")
    try:
        result = await get_control(supervisor).call(
            body.profile, "pluginManager.removeBundle", [body.name], timeout=300
        )
    except ControlError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"控制调用失败：{exc}")
    await audit_plugin_action(
        user, profile=profile_name(body.profile), action="remove", target=body.name,
        status="ok",
        detail={"result": result, "snapshot": snapshot["id"], "confirm": True},
    )
    return {"ok": True, "snapshot": snapshot, "result": result}


@route_plugins.post("/bundles/update", summary="[Build] 更新 bundle")
async def update_bundle(
    body: UpdateIn,
    user: User = Depends(get_admin_user),
    supervisor: EngineSupervisor = Depends(get_supervisor),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    require_confirm(body.confirm, "更新 bundle")
    spec = body.spec
    if spec and spec.startswith(("./", "../")):
        spec = await _resolve_spec(spec, body.session_id, user, relation_db)
    snapshot = await snapshot_profile(body.profile, user, label=f"update:{body.name}@{body.version}")
    options: dict[str, Any] = {}
    if spec:
        options["spec"] = spec
    try:
        result = await get_control(supervisor).call(
            body.profile,
            "pluginManager.updateBundle",
            [body.name, body.version, options],
            timeout=900,
        )
    except ControlError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"控制调用失败：{exc}")
    await audit_plugin_action(
        user, profile=profile_name(body.profile), action="update", target=f"{body.name}@{body.version}",
        status="ok" if (result or {}).get("result", {}).get("application") != "failed" else "failed",
        detail={"result": result, "snapshot": snapshot["id"], "confirm": True},
    )
    return {"ok": True, "snapshot": snapshot, "result": result}


@route_plugins.post("/exemptions", summary="[Build] 设置版本豁免（需接受风险）")
async def set_exemption(
    body: ExemptionIn,
    user: User = Depends(get_admin_user),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    require_confirm(body.confirm, "设置版本豁免")
    if body.enabled and not body.accept_risk:
        raise HTTPException(
            status_code=422,
            detail="版本豁免可能导致崩溃或数据丢失；grant 必须显式 accept_risk=true",
        )
    snapshot = await snapshot_profile("active", user, label="exemption")
    try:
        result = await get_control(supervisor).call(
            "active",
            "pluginManager.setVersionExemption",
            [body.package_version, body.runtime_version, body.enabled, body.accept_risk],
            timeout=120,
        )
    except ControlError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    await audit_plugin_action(
        user, profile=lock.profile_active(), action="version_exemption",
        target=f"{body.package_version}@{body.runtime_version}",
        status="ok",
        detail={"enabled": body.enabled, "result": result, "snapshot": snapshot["id"],
                "confirm": True},
    )
    return {"ok": True, "result": result}


@route_plugins.get("/market", summary="[Build] 插件市场")
async def market(
    url: Optional[str] = Query(None),
    text: str = Query(""),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    user: User = Depends(get_admin_user),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    if url:
        validate_market_url(url)
    control = get_control(supervisor)
    try:
        indexes = await control.call("dev", "pluginMarket.listIndexes", [], timeout=60)
    except Exception as exc:  # noqa: BLE001
        indexes = {"error": f"{type(exc).__name__}: {exc}", "configured": read_market_indexes()}
    result = None
    if url:
        try:
            result = await control.call(
                "dev",
                "pluginMarket.search",
                [url, {"text": text, "offset": offset, "limit": limit, "sort": {"kind": "index"}}],
                timeout=120,
            )
        except ControlError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=502, detail=f"市场读取失败：{exc}")
    return {"indexes": indexes, "configured": read_market_indexes(), "result": result}


@route_plugins.put("/market/indexes", summary="[Build] 设置市场索引")
async def market_indexes(
    body: IndexesIn,
    user: User = Depends(get_admin_user),
):
    require_confirm(body.confirm, "更新市场索引")
    urls = await set_market_indexes(body.indexes, user)
    return {"ok": True, "indexes": urls}


def resolve_workspace_candidate(workspace_path: str | Path, spec: str) -> Path:
    root = Path(workspace_path).resolve()
    candidate = (root / spec).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=400, detail="插件路径不能离开构建工作区")
    return candidate


async def _resolve_spec(
    spec: str, session_id: Optional[str], user: User, db: AsyncSession
) -> str:
    if not spec.startswith(("./", "../")):
        return spec
    if not session_id:
        raise HTTPException(status_code=422, detail="相对路径需要 session_id")
    service = BuildService(db)
    session = await service.get_session(user, session_id)
    workspace = await db.get(BuildWorkspace, session.workspace_id)
    if workspace is None:
        raise HTTPException(status_code=404, detail="工作区不存在")
    candidate = resolve_workspace_candidate(workspace.path, spec)
    if not candidate.exists():
        raise HTTPException(status_code=404, detail=f"路径不存在：{spec}")
    return str(candidate)
