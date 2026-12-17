import json
import pytest
from unittest.mock import patch

from application.security.control import Control
from application.profiles.profile_service import ProfileService
from infrastructure.persistence.json_repository import JsonRepository
from presentation.api.app import create_app
from tests.control_client import linked


@pytest.fixture
def admin(tmp_path):
    control = Control("admin", scope="administration")
    app = create_app(None, control=control, storage_root=tmp_path)
    c = linked(app)
    c.catalog = lambda: c.get("/api/profiles").json()
    c.edit = lambda path, **fields: c.post("/api/profiles" + path,
        json=dict(revision=c.catalog()["revision"], **fields))
    c.control = control
    return c


def create(c, mode="manual"):
    result = c.edit("", name="Prueba", mode=mode)
    assert result.status_code == 201, result.text
    return "/" + result.json()["profile_id"]


@pytest.mark.parametrize("ascii_only", [True, False])
def test_unicode(admin, ascii_only):
    raw = json.dumps(dict(revision=None, name="🟢"*120, mode="manual"), ensure_ascii=ascii_only)
    response = admin.post("/api/profiles", content=raw, headers={"Content-Type": "application/json"})
    assert response.status_code == 201
    assert admin.catalog()["profiles"][0]["name"] == "🟢"*120
    assert admin.edit("", name="x"*121, mode="manual").status_code == 422


def test_administration(admin):
    c = admin
    path = create(c)
    uid = path[1:]
    assert c.edit("/selection", profile_id=uid, confirmed=True).status_code == 409
    assert c.edit(path+"/rename", name="Ana").is_success
    detail = c.get("/api/profiles"+path).json()
    assert detail["profile"]["name"] == "Ana"
    assert c.edit(path+"/manual", channels=["voice"], settings=detail["settings"]).is_success
    assert c.edit("/selection", profile_id=uid, confirmed=True).is_success
    assert c.catalog()["selected_id"] == uid
    assert c.edit(path+"/channels", channels=["head"]).status_code == 422
    assert c.edit(path+"/channels", channels=["voice", "head"]).is_success
    assert c.catalog()["selected_id"] is None
    assert c.edit(path+"/enabled", enabled=False).is_success
    assert not c.catalog()["profiles"][0]["enabled"]
    assert c.edit("/selection", profile_id=None, confirmed=False).status_code == 422


def test_conflict_and_lease(admin, tmp_path):
    path = create(admin)
    url = "/api/profiles"+path+"/rename"
    assert admin.post(url, json=dict(name="x")).status_code == 422
    assert admin.post(url, json=dict(name="x", revision=None)).status_code == 409
    with ProfileService(tmp_path).lifecycle.motor():
        assert admin.edit(path+"/rename", name="x").status_code == 409
    assert admin.catalog()["profiles"][0]["name"] == "Prueba"


def test_close_before_publish(admin, tmp_path):
    path = create(admin)
    publish = JsonRepository._replace

    def close(repo, dest, raw):
        if dest.name == "registry.json":
            admin.control.boundary.close(withdraw=True)
        return publish(repo, dest, raw)

    with patch.object(JsonRepository, "_replace", close):
        assert admin.edit(path+"/rename", name="stale").status_code == 401
    assert ProfileService(tmp_path).list_profiles()[0].name == "Prueba"


def test_partial_manual_preserves_base_and_rejects_unknown_fields(admin):
    path = create(admin)
    url = path + "/manual"
    assert admin.edit(url, channels=["voice"], settings={"microphone_gain": 1.25}).is_success
    detail = admin.get("/api/profiles" + path).json()
    assert detail["settings"]["sensitivity_x"] == 2 and detail["settings"]["microphone_gain"] == 1.25
    for bad in ({"dead_zone": None}, {"sensitivity_y": False}, {"epsilon": 0.1}, {"path": "private"}):
        assert admin.edit(url, channels=["voice"], settings=bad).status_code == 422
    assert admin.catalog()["revision"] == detail["revision"]


@pytest.mark.parametrize("size,expected", [(1024, 200), (1025, 413)])
def test_exact_body_limit(admin, size, expected):
    uid = create(admin)
    data = json.dumps(dict(enabled=True, revision=admin.catalog()["revision"])).ljust(size)
    result = admin.post("/api/profiles" + uid + "/enabled", content=data,
                        headers={"Content-Type": "application/json"})
    assert result.status_code == expected


def test_stale_view_and_unknown_owner(admin):
    path = create(admin)
    previous = admin.catalog()["revision"]
    assert admin.edit(path+"/rename", name="updated").is_success
    response = admin.post("/api/profiles"+path+"/rename", json={"revision": previous, "name": "old"})
    assert response.status_code == 409
    assert admin.catalog()["profiles"][0]["name"] == "updated"
    assert admin.get("/api/profiles/not-a-uuid").status_code == 422
