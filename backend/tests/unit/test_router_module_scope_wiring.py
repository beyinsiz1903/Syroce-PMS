import asyncio
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, HTTPException

from bootstrap import router_registry


def _dependency_for(module_path: str):
    dependencies = router_registry._router_dependencies(module_path, None)
    assert len(dependencies) == 1
    return dependencies[0].dependency


def _request(path: str, method: str = "GET"):
    return SimpleNamespace(method=method, url=SimpleNamespace(path=path))


def test_dedicated_router_gets_module_scope_dependency():
    dependency = _dependency_for("routers.procurement")

    allowed = asyncio.run(
        dependency(
            request=_request("/api/procurement/orders"),
            current_user={
                "role": "staff",
                "module_scopes": ["procurement"],
            },
        )
    )
    assert allowed["module_scopes"] == ["procurement"]

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            dependency(
                request=_request("/api/procurement/orders"),
                current_user={
                    "role": "staff",
                    "module_scopes": ["stock"],
                },
            )
        )
    assert exc.value.status_code == 403
    assert exc.value.detail == "MODULE_ACCESS_DENIED"


def test_hr_router_delegates_read_only_profile_authorization_to_record_level_rbac():
    dependency = _dependency_for("domains.hr.router")
    user = {"id": "user-1", "role": "staff", "module_scopes": []}

    assert (
        asyncio.run(
            dependency(
                request=_request("/api/hr/staff/user-1/profile"),
                current_user=user,
            )
        )
        is user
    )

    # A linked staff_members record has a different id from the login user. The
    # profile endpoint authorizes it by user id/e-mail after the module layer.
    assert (
        asyncio.run(
            dependency(
                request=_request("/api/hr/staff/linked-staff-id/profile"),
                current_user=user,
            )
        )
        is user
    )

    for path, method in (
        ("/api/hr/staff/user-1/profile", "POST"),
        ("/api/hr/staff/user-1", "GET"),
        ("/api/hr/staff/user-1/profile/history", "GET"),
    ):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                dependency(
                    request=_request(path, method),
                    current_user=user,
                )
            )
        assert exc.value.status_code == 403
        assert exc.value.detail == "MODULE_ACCESS_DENIED"


def test_provider_and_public_webhook_routers_are_not_user_scope_wrapped():
    assert router_registry._router_dependencies('domains.pms.pos_fnb_router.guest_menu', None) == []
    assert router_registry._router_dependencies("domains.channel_manager.providers.hotelrunner_webhook", None) == []
    assert router_registry._router_dependencies("domains.channel_manager.providers.exely.exely_webhook_router", None) == []
    assert router_registry._router_dependencies("domains.contact_center.voice_router", None) == []


def test_fnb_configuration_uses_pos_scope_without_granting_hr():
    user = {'role': 'staff', 'module_scopes': ['pos']}
    dependency = router_registry._router_dependencies('domains.hr.router', None, 'fnb_router')[0].dependency
    assert asyncio.run(dependency(request=_request('/api/fnb/recipes'), current_user=user)) is user
    hr_dependency = _dependency_for('domains.hr.router')
    with pytest.raises(HTTPException) as exc:
        asyncio.run(hr_dependency(request=_request('/api/hr/staff'), current_user=user))
    assert exc.value.status_code == 403


def test_pos_v2_and_extension_mounts_are_licensed_too():
    for path in ('domains.pms.pos_fnb_router_v2', 'domains.pms.pos_extensions.pos_print_spool'):
        dependencies = router_registry._router_dependencies(path, None)
        assert len(dependencies) == 2  # licensed module + user module scope


def test_declared_dependencies_are_preserved_when_module_scope_is_added():
    marker = object()
    dependencies = router_registry._router_dependencies("domains.pms.maintenance_router", [marker])
    assert dependencies[0] is marker
    assert len(dependencies) == 2


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/housekeeping/status-change-logs"),
        ("POST", "/housekeeping/lost-found/item"),
        ("GET", "/housekeeping/lost-found/items"),
        ("GET", "/housekeeping/task-assignments"),
    ],
)
def test_legacy_housekeeping_actions_use_housekeeping_scope(method, path):
    mounted = APIRouter()
    for module, attr, _, prefix, dependencies in router_registry._EXTRACTED_ROUTERS:
        if module in {"domains.pms.pos_router", "domains.pms.pos_router.housekeeping"}:
            mounted.include_router(
                router_registry._safe_import(module, attr),
                prefix=prefix or "",
                dependencies=router_registry._router_dependencies(module, dependencies, attr),
            )

    request = _request(f"/api{path}", method)
    matching = [route for route in mounted.routes if route.path == request.url.path and method in route.methods]
    assert len(matching) == 1
    module_dependency = matching[0].dependencies[0].dependency
    housekeeper = {"role": "housekeeping", "module_scopes": ["housekeeping"]}
    assert asyncio.run(module_dependency(request=request, current_user=housekeeper)) is housekeeper

    pos_user = {"role": "front_desk", "module_scopes": ["pos"]}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(module_dependency(request=request, current_user=pos_user))
    assert exc.value.status_code == 403


def test_expected_qa_modules_have_backend_router_or_endpoint_enforcement():
    router_scopes = set(router_registry.ROUTER_MODULE_SCOPES.values())
    # `tasks` and `stock` live in mixed legacy routers and are intentionally
    # enforced at endpoint level instead of wrapping the entire router.
    assert {
        "cashier",
        "channel_manager",
        "finance",
        "frontdesk",
        "hr",
        "maintenance",
        "pos",
        "procurement",
        "reports",
        "sales",
    }.issubset(router_scopes)
