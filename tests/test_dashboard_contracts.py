import pytest
from unittest.mock import Mock
from presentation.api.app import create_app
from application.security.control import Control
from tests.control_client import linked, local


@pytest.mark.parametrize("scope,method,path", [
    ("engine", "GET", "profiles"), ("engine", "POST", "profiles"),
    ("administration", "GET", "history"), ("administration", "GET", "status"),
    ("administration", "POST", "system/activate"),
    ("administration", "GET", "devices"), ("administration", "GET", "commands"),
])
def test_scope(scope, method, path):
    facade = Mock()
    app = create_app(facade, control=Control(object(), scope=scope))
    assert local(app).get("/api/context").status_code == 401
    client = linked(app)
    assert client.get("/api/context").json()["scope"] == scope
    assert client.request(method, "/api/" + path).status_code == 403
    assert not facade.mock_calls


def test_explicit_bodies_only():
    client = linked(create_app(Mock()))
    for path in ("system/activate", "link", "new-action"):
        assert client.post("/api/" + path, json={"enabled": True}).status_code == 400
    assert client.post("/api/history/detail", content=b"x"*1025).status_code == 413
    assert client.post("/api/history/page", content=b'{"a":1,"a":2}',
                       headers={"Content-Type": "application/json"}).status_code == 400
    assert client.get("/api/context?other=1").status_code == 400
