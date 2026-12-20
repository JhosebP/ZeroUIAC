from types import SimpleNamespace

import pytest

from tests.test_profile_execution import env, main, select, train, Action
from tests.control_client import linked
from presentation.api.dashboard import live_fatigue

compose = main.build_local_api


@pytest.fixture
def engine(env, monkeypatch):
    def build(**kwargs):
        facade, app = compose(**kwargs)
        env.app = app
        return facade, app
    monkeypatch.setattr(main, "build_local_api", build)
    main.AnnotationOverlay.return_value.commands_visible = False
    return env


def test_real_dashboard(engine):
    select(engine.service)
    engine.interact = lambda v, r: train(r, Action.INCREASE_VOICE_WEIGHT)
    assert main.main() == 0
    baseline = engine.runs[0].q_agent.get_persistence_snapshot()
    assert baseline[0] and baseline[1] < .10

    def interact(v, r):
        c = linked(engine.app)
        assert c.get("/api/context").json()["profile_name"] == "Synthetic"
        assert c.get("/api/devices").json()["devices"][1]["required"]
        assert c.get("/api/fatigue").json()["coverage"] in ("partial", "unavailable")
        before = r.q_agent.get_persistence_snapshot()
        assert before == baseline
        train(r, Action.INCREASE_VOICE_WEIGHT)
        view = c.get("/api/adaptation/safety").json()
        assert view["base_x"] == 3
        assert view["confirmed"]["weights"]["voice"] == 1.05
        assert view["applied"]["weights"]["voice"] == 1.10
        assert "history" not in view
        url = "/api/adaptation/enabled"
        assert c.post(url, json={"enabled": 0}).status_code == 422
        assert c.post(url, json={"enabled": False}).json()["state"] == "disabled"
        assert r.q_agent.get_persistence_snapshot() == before
        assert r.system_mode_manager.is_active()
        assert c.post("/api/system/suspend").is_success
        paused = c.get("/api/session").json()
        assert "idle_seconds" not in paused
        assert paused["active_seconds"] + paused["suspended_seconds"] == pytest.approx(
            paused["duration_seconds"])
        assert c.post(url, json={"enabled": True}).status_code == 409
        assert c.post("/api/system/activate").is_success
        assert c.get("/api/session").json()["idle_seconds"] >= 0
        assert c.post(url, json={"enabled": True}).json()["effective"]
        assert c.get("/api/commands").json()["system"]
        v.consent.withdraw()
        assert c.post(url, json={"enabled": True}).status_code == 401
    engine.interact = interact
    assert main.main() == 0


def test_partial_zero():
    est = SimpleNamespace(available=True, available_components=("duration",), duration_component=0.,
                          level="low", score=0.)
    result = live_fatigue({"fatigue": est})
    assert result.components == {"duration": 0} and result.coverage == "partial"
    assert live_fatigue(None).score is None
