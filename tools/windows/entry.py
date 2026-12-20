"""Entrada de distribución y comprobación sin iniciar dispositivos."""
import os
from pathlib import Path
import sys
import tempfile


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
    elif frozen:
        from launcher import launch
        raise SystemExit(launch())
    else:
        raise SystemExit("En fuentes use --check")
