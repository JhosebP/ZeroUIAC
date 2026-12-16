from fastapi.testclient import TestClient


def local(app):
    return TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 4123))


def linked(app):
    client = local(app)
    control = app.state.control
    control.open_window()
    body = client.post("/api/link").json()
    assert control.decide(body["code"], True)
    token = client.post("/api/exchange", json=body).json()["token"]
    client.headers["Authorization"] = "Bearer " + token
    return client
