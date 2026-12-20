"""Camera release confirmation with doubles and temporary storage only."""
import json
from unittest.mock import Mock

import pytest

import launcher
import main
from application.interaction import multimodal_vision_service as vision
from application.profiles.profile_lifecycle import ProfileRuntimeBlocked
from tests.test_profile_execution import env, select, voice

_run_visual = vision.MultimodalVisionService.run


def marker(env):
    path = env.paths.root / "profiles" / "motor-state.json"
    return json.loads(path.read_bytes())["release_pending"]


def engine_with_camera(env, monkeypatch, cv):
    cv.waitKey.return_value = ord("q")
    cv.VideoCapture.return_value.read.return_value = (True, object())

    def interact(v, runtime):
        with monkeypatch.context() as local:
            local.setattr(vision, "cv2", cv)
            local.setattr(v, "process_frame", lambda frame: None)
            _run_visual(v)

    env.interact = interact


def test_camera_release_confirmed_returns_clean_q(env, monkeypatch):
    select(env.service)
    cv = Mock()
    camera = cv.VideoCapture.return_value
    camera.isOpened.side_effect = [True, False]
    engine_with_camera(env, monkeypatch, cv)
    result = main.main()
    assert result == 0
    assert result.reason == main.EXIT_Q and result.return_to_menu
    camera.release.assert_called_once()
    assert camera.isOpened.call_count == 2
    assert marker(env) is False
    snapshot = env.consent.snapshot()["camera"]
    assert snapshot["state"] == "cerrado" and snapshot["release_unknown"] is False
    assert launcher._context_is_released()


def test_camera_still_open_after_release_is_failure_and_blocks_next_session(env, monkeypatch, capsys):
    select(env.service)
    cv = Mock()
    camera = cv.VideoCapture.return_value
    camera.isOpened.side_effect = [True, True]
    engine_with_camera(env, monkeypatch, cv)
    result = main.main()
    assert result == 4 and result.reason == main.EXIT_RELEASE_UNKNOWN
    assert not result.return_to_menu
    camera.release.assert_called_once()
    assert camera.isOpened.call_count == 2
    assert marker(env) is True
    snapshot = env.consent.snapshot()["camera"]
    assert snapshot["state"] == "liberación sin confirmar" and snapshot["release_unknown"] is True
    output = capsys.readouterr().out
    assert "ERROR DE CIERRE (visión)" in output
    assert "ZeroUI-AC finalizado." not in output
    assert not launcher._context_is_released()
    with pytest.raises(ProfileRuntimeBlocked):
        with env.service.lifecycle.motor():
            pass
    assert main.main() == 1
    assert cv.VideoCapture.call_count == 1
    assert marker(env) is True


def test_camera_release_exception_is_failure(env, monkeypatch, capsys):
    select(env.service)
    cv = Mock()
    camera = cv.VideoCapture.return_value
    camera.isOpened.side_effect = [True]
    camera.release.side_effect = RuntimeError("synthetic release error")
    engine_with_camera(env, monkeypatch, cv)
    result = main.main()
    assert result == 4 and result.reason == main.EXIT_RELEASE_UNKNOWN
    camera.release.assert_called_once()
    camera.isOpened.assert_called_once()
    assert marker(env) is True
    assert env.consent.snapshot()["camera"]["release_unknown"] is True
    assert "ERROR DE CIERRE (visión)" in capsys.readouterr().out


def test_camera_post_release_check_exception_is_failure(env, monkeypatch, capsys):
    select(env.service)
    cv = Mock()
    camera = cv.VideoCapture.return_value
    camera.isOpened.side_effect = [True, RuntimeError("synthetic check error")]
    engine_with_camera(env, monkeypatch, cv)
    result = main.main()
    assert result == 4 and result.reason == main.EXIT_RELEASE_UNKNOWN
    camera.release.assert_called_once()
    assert camera.isOpened.call_count == 2
    assert marker(env) is True
    snapshot = env.consent.snapshot()["camera"]
    assert snapshot["state"] == "liberación sin confirmar" and snapshot["release_unknown"] is True
    assert "ERROR DE CIERRE (visión)" in capsys.readouterr().out


def test_camera_release_state_uncertain_is_failure(env, monkeypatch, capsys):
    select(env.service)
    cv = Mock()
    camera = cv.VideoCapture.return_value
    camera.isOpened.side_effect = [True, None]
    engine_with_camera(env, monkeypatch, cv)
    result = main.main()
    assert result == 4 and result.reason == main.EXIT_RELEASE_UNKNOWN
    camera.release.assert_called_once()
    assert marker(env) is True
    snapshot = env.consent.snapshot()["camera"]
    assert snapshot["state"] == "liberación sin confirmar" and snapshot["release_unknown"] is True
    assert "ERROR DE CIERRE (visión)" in capsys.readouterr().out


def test_other_resource_failure_retains_marker_with_camera_closed(env, monkeypatch, capsys):
    select(env.service)
    cv = Mock()
    camera = cv.VideoCapture.return_value
    camera.isOpened.side_effect = [True, False]
    engine_with_camera(env, monkeypatch, cv)
    voice.MicrophoneStream.return_value.stop.side_effect = RuntimeError("synthetic mic release")
    result = main.main()
    assert result == 4 and result.reason == main.EXIT_RELEASE_UNKNOWN
    camera.release.assert_called_once()
    assert env.consent.snapshot()["camera"]["state"] == "cerrado"
    assert env.consent.snapshot()["camera"]["release_unknown"] is False
    assert env.consent.snapshot()["microphone"]["release_unknown"] is True
    assert marker(env) is True
    output = capsys.readouterr().out
    assert "liberación de micrófono sin confirmar" in output
    assert "ZeroUI-AC finalizado." not in output
