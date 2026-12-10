from fastapi.routing import APIRoute

from app.api.version import router


def test_version_route_has_no_dependencies():
    version_route = next(
        route
        for route in router.routes
        if isinstance(route, APIRoute) and route.path == "/version"
    )
    assert version_route.dependant.dependencies == []
