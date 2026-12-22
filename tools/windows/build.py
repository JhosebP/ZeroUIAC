"""Preparación y construcción desde la raíz, sin instalar paquetes."""
from hashlib import file_digest
from importlib import metadata, util
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
import time
import certifi

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MODEL = Path("resources/models/vosk-es")
WEB = Path("frontend/zeroui-dashboard/www")
FILES = """README am/final.mdl conf/mfcc.conf conf/model.conf graph/disambig_tid.int
graph/Gr.fst graph/HCLr.fst graph/phones/word_boundary.int ivector/final.dubm
ivector/final.ie ivector/final.mat ivector/global_cmvn.stats ivector/online_cmvn.conf
ivector/splice.conf""".split()
BAD = re.compile(r"(?i)(^|/)(\.git|\.venv|node_modules|__pycache__|profiles|sessions|logs|\.env.*|release_pending.*|credentials.*|tokens?\.json|user_calibration\.json|q_learning\.json)(/|$)|\.(pem|key|pfx|bak|log|lock|map)$")


def require(ok, item):
    if not ok:
        raise RuntimeError(str(item))


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def inventory(folder):
    result = {}
    for path in sorted(folder.rglob("*")):
        name = path.relative_to(folder).as_posix()
        require(not path.lstat().st_file_attributes & 1024, name)
        if name == "_internal/certifi/cacert.pem":
            require(digest(path) == digest(Path(certifi.where()))
                    and b"PRIVATE KEY" not in path.read_bytes(), name)
        else:
            require(not BAD.search(name), name)
        require(path.name.lower() not in {"motor-state.json", "motor-lease",
                "execution-context-lease", "profiles.json", "calibration.json"}, name)
        if path.is_file():
            result[name] = (path.stat().st_size, digest(path))
    return result


def inputs():
    names = [MODEL / f for f in FILES]
    web = inventory(ROOT / WEB)
    require({"index.html", "3rdpartylicenses.txt", "assets/icon/favicon.png", "assets/shapes.svg"} <= web.keys(), "www incompleto")
    index = (ROOT / WEB / "index.html").read_text("utf8")
    reachable = set()
    pending = set(re.findall(r"[\w-]+\.js", index))
    while pending:
        name = pending.pop()
        require(name in web, name)
        reachable.add(name)
        refs = re.findall(r"chunk-[\w-]+\.js", (ROOT / WEB / name).read_text("utf8"))
        pending.update(set(refs) - reachable)
    for name in web:
        require(re.fullmatch(r"(?:main|chunk)-[\w-]+\.js|styles-[\w-]+\.css|index\.html|3rdpartylicenses\.txt|assets/(?:icon/favicon\.png|shapes\.svg)", name), name)
        if name.endswith(".js") and name not in reachable:
            print("Excluido sin referencia:", name)
            continue
        names.append(WEB / name)
    for pattern in (r"main-[\w-]+\.js", r"styles-[\w-]+\.css"):
        require(re.search(pattern, index), pattern)
    for ref in re.findall(r'(?:src|href)="([^"]+)"', index):
        require(ref == "/" or ref.lstrip("/") in web, ref)
    require(set(inventory(ROOT / MODEL)) == set(FILES), "Modelo inesperado")
    for name in names:
        path = ROOT / name
        require(path.resolve() == path and path.stat().st_size, name)
    for pkg, patterns in {
        "mediapipe": ["modules/face_landmark/*.binarypb", "modules/hand_landmark/*.binarypb",
                      "modules/palm_detection/*.tflite", "modules/face_detection/*.tflite"],
        "_sounddevice_data": ["portaudio-binaries/libportaudio64bit.dll"],
        "vosk": ["libvosk.dll"],
    }.items():
        base = Path(next(iter(util.find_spec(pkg).submodule_search_locations)))
        for pattern in patterns:
            require(any(f.stat().st_size for f in base.glob(pattern)), pattern)
    subprocess.run([sys.executable, "-B", HERE / "entry.py", "--check"], check=True)
    print(len(names), "recursos", sum((ROOT / n).stat().st_size for n in names), "bytes")
    return names


def build(names, out):
    require(util.find_spec("PyInstaller"), "Falta PyInstaller")
    out.mkdir(parents=True, exist_ok=False)
    args = [sys.executable, "-B", "-m", "PyInstaller", "--onedir", "--console",
            "--name", "ZeroUIAC", "--paths", str(ROOT), "--specpath", str(out),
            "--workpath", str(out / "work"), "--distpath", str(out / "dist"),
            "--collect-data", "mediapipe", "--collect-binaries", "mediapipe",
            "--collect-binaries", "vosk", "--collect-binaries", "_sounddevice_data",
            "--collect-submodules", "uvicorn", "--exclude-module", "pytest",
            "--exclude-module", "inspect_recovery", "--exclude-module", "prepare_incident",
            "--hidden-import", "_cffi_backend", "--noupx"]
    for name in names:
        args.extend(["--add-data", f"{ROOT / name}:{name.parent}"])
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, LOCALAPPDATA=tmp, MPLCONFIGDIR=tmp, PYINSTALLER_CONFIG_DIR=tmp)
        subprocess.run([*args, HERE / "entry.py"], check=True, cwd=ROOT, env=env)
    folder = out / "dist/ZeroUIAC"
    exe = folder / "ZeroUIAC.exe"
    for name in names:
        require(digest(folder / "_internal" / name) == digest(ROOT / name), name)
    shutil.copy(HERE / "USO.md", folder)
    notices = folder / "licenses"
    notices.mkdir()
    shutil.copy(Path(sys.base_prefix) / "LICENSE.txt", notices / "Python.txt")
    shutil.copy(HERE / "TERCEROS.md", folder)
    info = []
    for dist in metadata.distributions():
        meta = dist.metadata
        declared = meta.get("License-Expression") or meta.get("License") or ", ".join(
            c.split(" :: ")[-1] for c in meta.get_all("Classifier", []) if c.startswith("License"))
        label = declared if declared and len(declared) < 110 else "Consultar texto original"
        info.append(f"{dist.name} {dist.version} | {label}")
        for f in dist.files or ():
            if ".dist-info/" in str(f) and f.name.lower().startswith(("license", "copying", "notice")):
                dest = notices / dist.name / Path(*f.parts[1:])
                require(dest.resolve().is_relative_to(notices.resolve()), f)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(dist.locate_file(f), dest)
    (notices / "ENTORNO.txt").write_text("\n".join(sorted(info)), "utf8")
    before = inventory(folder)
    started = time.monotonic()
    subprocess.run([exe, "--check"], cwd=out, check=True)
    print("EXE --check 0", round(time.monotonic() - started, 3), "s")
    require(before == inventory(folder), "Cambios durante comprobación")
    (out / "SHA256SUMS.txt").write_text("".join(f"{h}  {n}\n" for n, (_, h) in before.items()), "utf8")
    archive = Path(shutil.make_archive(str(out / "ZeroUIAC-RC-002"), "zip", folder.parent, folder.name))
    with zipfile.ZipFile(archive) as z:
        require(z.testzip() is None, "CRC ZIP incorrecto")
        expected = {"ZeroUIAC/" + name: pair for name, pair in before.items()}
        members = [m for m in z.infolist() if not m.is_dir()]
        require(len(members) == len(expected), "Cantidad ZIP")
        for member in members:
            with z.open(member) as stream:
                require((member.file_size, file_digest(stream, "sha256").hexdigest())
                        == expected[member.filename], member.filename)
        print(len(members), "archivos ZIP comprobados")
    print(exe, digest(exe), sum(size for size, _ in before.values()), "bytes en carpeta")
    print(archive, archive.stat().st_size, digest(archive))


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        inputs()
        print("PyInstaller disponible:", bool(util.find_spec("PyInstaller")))
    elif len(sys.argv) == 3 and sys.argv[1] == "--build":
        destination = Path(sys.argv[2]).resolve()
        require(not destination.exists(), "Destino existente. No se sobrescribe.")
        build(inputs(), destination)
    else:
        raise SystemExit("--check | --build DIRECTORIO_NUEVO")
