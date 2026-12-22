"""Entrada de distribución y comprobación sin iniciar dispositivos."""
import os
from pathlib import Path
import sys
import tempfile


def check_markers():
    """Exercise the packaged lifecycle exclusively under a new synthetic root."""
    from hashlib import sha256
    from application.profiles.profile_lifecycle import ProfileLifecycle, ProfileRuntimeBlocked
    from infrastructure.persistence.json_repository import InvalidDocument, encode

    def blocked(life, expected):
        before = life._marker.path.read_bytes()
        for gate in (life.motor, life.stopped):
            try:
                with life.exclusive_context(), gate():
                    raise RuntimeError("Acceso inesperado")
            except expected:
                pass
            if life._marker.path.read_bytes() != before:
                raise RuntimeError("Se modificó el marcador bloqueado")

    with tempfile.TemporaryDirectory() as sandbox:
        legacy = ProfileLifecycle(Path(sandbox) / "legacy")
        marker = legacy._marker
        marker.path.parent.mkdir(parents=True)
        clean = encode({"schema_version": 1, "release_pending": False})
        marker.path.write_bytes(clean)
        with legacy.exclusive_context(), legacy.stopped():
            pass
        marker.path.write_bytes(encode({"schema_version": 1, "release_pending": True}))
        blocked(legacy, ProfileRuntimeBlocked)
        marker.backup.write_bytes(clean)
        marker.path.write_bytes(b"invalid")
        blocked(legacy, InvalidDocument)

        life = ProfileLifecycle(Path(sandbox) / "prospective")
        with life.exclusive_context(), life.motor() as mark:
            mark(release_pending=True)
        blocked(life, ProfileRuntimeBlocked)
        try:
            mark(release_pending=False)
        except ProfileRuntimeBlocked:
            pass
        else:
            raise RuntimeError("Escritor caducado aceptado")
        revision = sha256(life._marker.path.read_bytes()).hexdigest()
        life.prepare_incident(revision)
        state = life._marker.read_source()
        if (state["schema_version"] != 2 or state["release_pending"] is not True
                or state["audit"]["revision"] != revision):
            raise RuntimeError("Auditoría inconsistente")
        blocked(life, ProfileRuntimeBlocked)
    print("OK: v1, corrupción, escritor caducado y v2 con auditoría bloqueada")


def check(root):
    with tempfile.TemporaryDirectory() as temp:
        os.environ.update(LOCALAPPDATA=temp, MPLCONFIGDIR=temp, XDG_CACHE_HOME=temp)
        import cv2, mediapipe, numpy, sounddevice, pyautogui, tkinter, uvicorn
        import launcher, main
        from fastapi.testclient import TestClient
        from presentation.api.app import FRONTEND_DIR, create_app
        from presentation.api.security import HOST
        from infrastructure.persistence.storage_paths import StoragePaths
        from vosk import Model

        check_markers()
        www = root / "frontend/zeroui-dashboard/www"
        if FRONTEND_DIR != www or StoragePaths().root != Path(temp) / "ZeroUIAC":
            raise RuntimeError("Rutas incompatibles")
        if HOST != "127.0.0.1:8765" or not mediapipe.solutions.hands:
            raise RuntimeError("Servidor o visión incompatible")
        modules = Path(mediapipe.__file__).parent / "modules"
        for asset in ("face_landmark/face_landmark_front_cpu.binarypb",
                      "face_landmark/face_landmark_with_attention.tflite",
                      "face_detection/face_detection_short_range.tflite",
                      "hand_landmark/hand_landmark_tracking_cpu.binarypb",
                      "hand_landmark/hand_landmark_full.tflite",
                      "palm_detection/palm_detection_full.tflite",
                      "pose_landmark/pose_landmark_cpu.binarypb",
                      "pose_landmark/pose_landmark_full.tflite",
                      "pose_detection/pose_detection.tflite"):
            if not (modules / asset).stat().st_size:
                raise RuntimeError(asset)
        if not sounddevice.get_portaudio_version()[0] or not cv2.getBuildInformation():
            raise RuntimeError("Audio o vídeo")
        tkinter.Tcl().eval("info patchlevel")
        Model("resources/models/vosk-es")
        app = create_app(object(), storage_root=Path(temp))
        with TestClient(app, base_url="http://" + HOST, client=("127.0.0.1", 50000)) as client:
            if app.docs_url or app.openapi_url or client.get("/").content != (www / "index.html").read_bytes():
                raise RuntimeError("Frontend local incorrecto")
            for asset in www.rglob("*"):
                if asset.suffix in {".js", ".css", ".svg", ".png"} and client.get("/" + asset.relative_to(www).as_posix()).content != asset.read_bytes():
                    raise RuntimeError(asset.name)
            if client.get("/", headers={"host": "example.invalid"}).status_code not in (400, 403):
                raise RuntimeError("Host externo aceptado")
        print("OK: importaciones, Tcl, modelo, rutas, Host e índice ASGI")


if __name__ == "__main__":
    frozen = getattr(sys, "frozen", False)
    root = Path(sys._MEIPASS) if frozen else Path(__file__).resolve().parents[2]
    os.chdir(root)
    if sys.argv[1:] == ["--check"]:
        if not frozen:
            sys.path.insert(0, str(root))
        check(root)
    elif frozen and len(sys.argv) == 1:
        from launcher import launch
        raise SystemExit(launch())
    else:
        raise SystemExit("Uso: ZeroUIAC.exe [--check]")
