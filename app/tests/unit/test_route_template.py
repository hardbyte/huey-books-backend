import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from starlette.types import Receive, Scope, Send

from app.utils.route_template import route_template


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("/v1/chat/secret-token/history", "/v1/chat/{token}/history"),
        ("/direct/7", "/direct/{item_id}"),
        ("/nowhere", "<unmatched>"),
    ],
)
def test_template_includes_every_router_prefix_and_no_parameter_values(url, expected):
    seen = []

    class Recorder:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            await self.app(scope, receive, send)
            if scope["type"] == "http":
                seen.append(route_template(scope, "<unmatched>"))

    chat = APIRouter(prefix="/chat")
    chat.add_api_route("/{token}/history", lambda token: token)
    v1 = APIRouter()
    v1.include_router(chat)
    app = FastAPI()
    app.include_router(v1, prefix="/v1")
    app.add_api_route("/direct/{item_id}", lambda item_id: item_id)
    app.add_middleware(Recorder)

    TestClient(app).get(url)

    assert seen == [expected]
