from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock
import pytest

from tests.control_client import linked, local
from application.security.control import Control
from presentation.api.app import create_app
from presentation.api.server import LocalApiServer


@pytest.mark.parametrize("path", ["status", "session", "adaptation", "commands",
                                  "system/suspend", "system/activate", "commands/show", "commands/hide", "revoke"])
def test_no_grant(path):
    facade = Mock()
    client = local(create_app(facade))
    request = client.post if "/" in path or path == "revoke" else client.get
    for headers in ([], [("Authorization", "Bearer invalid")], [("Authorization", "x")] * 2):
        assert request("/api/" + path, headers=headers).status_code == 401
    assert not facade.mock_calls


@pytest.mark.parametrize("headers", [
    [("Host", "other")], [("Host", "127.0.0.1:8765")] * 2, [("Host", "127.0.0.1:8100")],
    [("Origin", "null")], [("Origin", "http://localhost:8100")], [("Origin", "https://external.invalid")],
    [("Origin", "http://127.0.0.1:8765")] * 2, [("X-Forwarded-Host", "other")],
])
def test_boundary(headers):
    facade = Mock()
    client = linked(create_app(facade))
    for method in (client.post, client.options):
        response = method("/api/system/suspend", headers=headers)
        assert response.status_code in (400, 403)
        assert "access-control-allow-origin" not in response.headers
    assert not facade.mock_calls


@pytest.mark.parametrize("path", ["docs", "redoc", "openapi.json", "docs/oauth2-redirect"])
def test_reserved(path):
    assert local(create_app(Mock())).get("/" + path, headers={"Accept": "text/html"}).status_code == 404


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "localhost", "192.0.2.1", "127.0.0.1 "])
def test_bind(host):
    with pytest.raises(ValueError):
        LocalApiServer(None, host=host)
    server = LocalApiServer(None)
    server.host = host
    with pytest.raises(ValueError):
        server.start()


def test_grant(caplog):
    facade = Mock()
    app = create_app(facade)
    control = app.state.control
    client = local(app)
    assert client.post("/api/link").status_code == 403
    control.open_window()
    body = client.post("/api/link").json()
    assert set(body) == {"code", "proof"}
    assert client.post("/api/link").status_code == 403
    assert not control.decide("wrong", True)
    assert client.post("/api/exchange", json=body).status_code == 202
    assert control.decide(body["code"], True)
    assert client.post("/api/exchange", json=dict(body, proof="alien")).status_code == 403
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: client.post("/api/exchange", json=body), range(2)))
    assert sorted(r.status_code for r in responses) == [200, 403]
    reply = next(r for r in responses if r.status_code == 200)
    token = reply.json()["token"]
    assert reply.headers["cache-control"] == "no-store"
    assert all(s not in caplog.text for s in (*body.values(), token))
    header = "Bearer " + token
    assert not Control(control.context).valid(header)
    control.open_window()
    other = control.request()[1]
    assert not control.decide(other["code"], True)
    assert control.valid(header)
    assert control.decide(other["code"], True, replace=True)
    assert control.valid(header)
    replacement = control.exchange(**other)[1]["token"]
    assert not control.valid(header)
    client.headers["Authorization"] = "Bearer " + replacement
    assert client.post("/api/revoke").status_code == 200
    assert client.get("/api/status").status_code == 401
    assert not facade.mock_calls


def test_deadline():
    now = 1
    service = Control(None, lambda: now)
    service.open_window()
    req = service.request()[1]
    assert service.decide(req["code"], True)
    now += 60
    assert service.exchange(**req)[0] == 403
    assert service.status()[1] == "expired"
    service.open_window()
    req = service.request()[1]
    assert service.decide(req["code"], False)
    for _ in range(10):
        assert service.exchange(**req)[0] == 403
    assert service.exchange(**req)[0] == 429
    service.revoke(close=True)
    service.open_window()
    assert service.request()[0] == 403


def test_payload():
    facade = Mock()
    client = linked(create_app(facade))
    endpoint = "/api/system/suspend"
    assert client.post(endpoint, content=iter([b"x"*600]*2)).status_code == 413
    assert client.post(endpoint, json={"profile_id": "other"}).status_code == 400
    assert client.post(endpoint, content="secret").status_code == 415
    assert client.get("/api/session?profile=unassigned").status_code == 400
    assert not facade.mock_calls


def test_revoke_during_dispatch():
    from threading import Event
    entered, finish = Event(), Event()

    def status():
        entered.set()
        assert finish.wait(3)
        return {"active": True}

    facade = Mock()
    facade.get_system_status.side_effect = status
    client = linked(create_app(facade))
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(client.get, "/api/status")
        try:
            assert entered.wait(3)
            assert client.post("/api/revoke").status_code == 200
            assert client.post("/api/system/activate").status_code == 401
        finally:
            finish.set()
        assert task.result().status_code == 200
    facade.activate.assert_not_called()


@pytest.mark.parametrize("filename", ["user.json", "a.lock", "a.bak", "bad.tmp", "x.quarantine", ".env"])
def test_private_assets(filename, tmp_path, monkeypatch):
    monkeypatch.setattr("presentation.api.app.FRONTEND_DIR", tmp_path)
    (tmp_path / "index.html").write_text("public")
    (tmp_path / filename).write_text("private")
    response = local(create_app(Mock())).get("/" + filename, headers={"Accept": "text/html"})
    assert response.status_code == 404 and "private" not in response.text


def test_context_revocation():
    app = create_app(Mock())
    control = app.state.control
    control.open_window()
    body = control.request()[1]
    control.decide(body["code"], True)
    LocalApiServer(app).stop()
    assert control.exchange(**body)[0] == 403
    assert control.closed


def test_production_shell():
    client = local(create_app(Mock()))
    assert client.get("/api/health").json() == {"status": "ok", "service": "zeroui-ac"}
    assert client.get("/api/health?secret=value").status_code == 400
    assert "frame-ancestors 'none'" in client.get("/").headers["content-security-policy"]


def test_revoke_during_admitted_control():
    from threading import Event
    entered, finish = Event(), Event()
    facade = Mock()

    def suspend():
        entered.set()
        assert finish.wait(3)
        return {"suspended": True}

    facade.suspend.side_effect = suspend
    client = linked(create_app(facade))
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(client.post, "/api/system/suspend")
        try:
            assert entered.wait(3)
            assert client.post("/api/revoke").status_code == 200
            assert client.post("/api/system/suspend").status_code == 401
        finally:
            finish.set()
        assert task.result().json() == {"suspended": True}
    facade.suspend.assert_called_once()


def test_denials_do_not_trigger_expiry(tmp_path, monkeypatch):
    from tests.test_adaptive_safety import pending, VOICE
    monkeypatch.setattr("application.interaction.multimodal_coordinator.threading.Timer", Mock())
    replay = pending(tmp_path)
    replay.now = 3600
    agent = replay.runtime.q_agent
    agent.set_q_value(("synthetic",), VOICE, 3)
    before = agent.get_persistence_snapshot(), replay.tracker.snapshot()
    facade = Mock()
    facade.get_system_status.side_effect = replay.mode.processing
    client = local(create_app(facade))
    for _ in range(10):
        assert client.get("/api/status").status_code == 401
    assert not facade.mock_calls
    assert (agent.get_persistence_snapshot(), replay.tracker.snapshot()) == before
    assert replay.runtime.checkpoint.weights.snapshot().voice == 1.05
