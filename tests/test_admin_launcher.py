from unittest.mock import Mock

import pytest

import launcher
from application.profiles.profile_service import ProfileService
from infrastructure.persistence.json_repository import StorageBusy
from infrastructure.persistence.storage_paths import StoragePaths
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


def test_engine_q_returns_to_menu_without_auto_start(monkeypatch, tmp_path):
    import main
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    choose = Mock(side_effect=["engine", None])
    monkeypatch.setattr(launcher, "choose", choose)
    engine = Mock(return_value=main.EngineExit(0, main.EXIT_Q))
    monkeypatch.setattr(main, "main", engine)
    assert launcher.launch() == 0
    assert choose.call_count == 2
    assert engine.call_count == 1


def test_engine_q_can_return_again_for_a_new_session(monkeypatch, tmp_path):
    import main
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    choose = Mock(side_effect=["engine", "engine", None])
    monkeypatch.setattr(launcher, "choose", choose)
    engine = Mock(side_effect=[main.EngineExit(0, main.EXIT_Q),
                               main.EngineExit(0, main.EXIT_Q)])
    monkeypatch.setattr(main, "main", engine)
    assert launcher.launch() == 0
    assert choose.call_count == 3
    assert engine.call_count == 2


@pytest.mark.parametrize("result, expected", [
    (0, 0),
    ("withdraw", (0, "withdraw")),
    ("interrupt", (0, "interrupt")),
    ("unknown", (0, "unknown")),
    ("blocked", (1, "blocked")),
    ("error", (2, "error")),
    ("persistence", (3, "persistence")),
    ("release", (4, "release_unknown")),
])
def test_non_q_exits_finish_without_returning_to_menu(monkeypatch, tmp_path, result, expected):
    import main
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    if isinstance(result, tuple):
        status, reason = result
        outcome = main.EngineExit(status, reason)
    elif isinstance(result, str):
        if result == "withdraw":
            outcome = main.EngineExit(0, main.EXIT_WITHDRAW)
        elif result == "interrupt":
            outcome = main.EngineExit(0, main.EXIT_INTERRUPT)
        elif result == "unknown":
            outcome = main.EngineExit(0, main.EXIT_UNKNOWN)
        elif result == "blocked":
            outcome = main.EngineExit(1, main.EXIT_BLOCKED)
        elif result == "error":
            outcome = main.EngineExit(2, main.EXIT_ERROR)
        elif result == "persistence":
            outcome = main.EngineExit(3, main.EXIT_PERSISTENCE)
        else:
            outcome = main.EngineExit(4, main.EXIT_RELEASE_UNKNOWN)
    else:
        outcome = result
    choose = Mock(side_effect=["engine"])
    monkeypatch.setattr(launcher, "choose", choose)
    monkeypatch.setattr(main, "main", Mock(return_value=outcome))
    expected_status = expected[0] if isinstance(expected, tuple) else expected
    assert launcher.launch() == expected_status
    assert choose.call_count == 1


def test_q_does_not_return_to_menu_if_context_release_unconfirmed(monkeypatch, tmp_path):
    import main
    from tkinter import messagebox
    from application.profiles.profile_lifecycle import ProfileLifecycle
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    choose = Mock(side_effect=["engine", "admin"])
    root = StoragePaths().root

    def engine():
        lifecycle = ProfileLifecycle(root)
        with lifecycle.motor() as mark:
            mark(release_pending=True)
        return main.EngineExit(0, main.EXIT_Q)

    monkeypatch.setattr(launcher, "choose", choose)
    monkeypatch.setattr(main, "main", engine)
    error = Mock()
    monkeypatch.setattr(messagebox, "showerror", error)
    assert launcher.launch() == 1
    assert choose.call_count == 1
    error.assert_called_once()
    lifecycle = ProfileLifecycle(root)
    with pytest.raises(Exception):
        with lifecycle.stopped():
            pass
