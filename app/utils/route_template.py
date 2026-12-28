from collections.abc import MutableMapping
from typing import Any


def route_template(scope: MutableMapping[str, Any], default: str = "") -> str:
    """Return the matched route's full path template, e.g. `/v1/chat/{token}`.

    FastAPI keeps included routers nested, so `scope["route"].path` omits the
    prefixes they were included with. The full template lives in FastAPI's
    effective route context; routes registered directly on the app, and plain
    Starlette routes, have only `scope["route"]`.
    """
    fastapi_scope = scope.get("fastapi") or {}
    context = fastapi_scope.get("effective_route_context")
    path = getattr(context, "path", None) or getattr(scope.get("route"), "path", None)
    return path or default
