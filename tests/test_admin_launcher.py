from unittest.mock import Mock

import pytest

import launcher
from application.profiles.profile_service import ProfileService
from infrastructure.persistence.json_repository import StorageBusy
from tests.control_client import linked


def test_contexts_close_before_switch(monkeypatch, tmp_path):
    import main
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(launcher, "choose", Mock(side_effect=["admin", "engine"]))
    server = Mock()
    monkeypatch.setattr(launcher, "LocalApiServer", server)

    def panel(control, stop, ready, *, capture):
        nonlocal client
        assert control.scope == "administration"
        client = linked(server.call_args.args[0])
        assert client.get("/api/context").json()["capabilities"] == ["profiles"]

    client = None
    monkeypatch.setattr(launcher, "_panel", panel)

    def engine():
        server.return_value.stop.assert_called_once()
        assert client.get("/api/context").status_code == 401
        return 0

    monkeypatch.setattr(main, "main", engine)
    assert launcher.launch() == 0


def test_admin_checks_lease_before_binding(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    server = Mock()
    monkeypatch.setattr(launcher, "LocalApiServer", server)
    with ProfileService().lifecycle.motor():
        with pytest.raises(StorageBusy):
            launcher.administer()
    server.assert_not_called()


def test_independent_engine_blocked_during_administration(monkeypatch, tmp_path):
    import main
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(main.StoragePaths, "legacy_state_requires_import", lambda *a: False)
    run = Mock(return_value=0)
    monkeypatch.setattr(main, "_run_engine", run)
    server = Mock()
    monkeypatch.setattr(launcher, "LocalApiServer", server)

    def panel(control, stop, ready, *, capture):
        client = linked(server.call_args.args[0])
        assert main.main() == 1
        assert main.main(unassigned=True) == 1
        run.assert_not_called()
        assert client.get("/api/context").status_code == 200
        with ProfileService().lifecycle.stopped():
            pass
        with ProfileService().lifecycle.motor():
            pass  # The separate resource lease remains available for neutral capture.

    monkeypatch.setattr(launcher, "_panel", panel)
    assert launcher.administer()
    with ProfileService().lifecycle.exclusive_context():
        pass
