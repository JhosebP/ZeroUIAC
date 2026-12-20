"""Interactive local entry point. Existing main.py and --unassigned stay independent."""
from threading import Event
from uuid import uuid4

from application.profiles.profile_lifecycle import ProfileLifecycle
from application.profiles.profile_service import ProfileService
from application.security.control import Control
from infrastructure.persistence.json_repository import StorageError
from infrastructure.persistence.storage_paths import StoragePaths
from presentation.api.app import create_app
from presentation.api.server import LocalApiServer
from presentation.native_privacy import _panel


def choose():
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    chosen = None
    try:
        root.title("ZeroUI-AC")
        root.minsize(400, 230)

        def select(value):
            nonlocal chosen
            chosen = value
            root.quit()

        ttk.Label(root, text="ZeroUI-AC · Acceso local", padding=16).pack()
        for key, title in (("admin", "Administrar perfiles"), ("engine", "Iniciar ZeroUI-AC")):
            button = ttk.Button(root, text=title, command=lambda value=key: select(value))
            button.pack(fill="x", padx=20, pady=6, ipady=13)
            button.bind("<Return>", lambda event: event.widget.invoke())
            if key == "admin":
                button.focus_set()
        root.protocol("WM_DELETE_WINDOW", root.quit)
        root.mainloop()
        return chosen
    finally:
        root.destroy()


def administer():
    paths = StoragePaths()
    profiles = ProfileService(paths.root)
    with profiles.lifecycle.exclusive_context():
        return _administer_locked(paths, profiles)


def _administer_locked(paths, profiles):
    with profiles.lifecycle.stopped():
        pass  # Check the marker now. Each edit takes its own nonrecursive lease.
    control = Control(uuid4(), scope="administration")
    stop = Event()
    app = create_app(None, control=control, storage_root=paths.root)
    server = LocalApiServer(app, on_error=stop.set)
    try:
        if not server.start():
            return False
        _panel(control, stop, Event(), capture=app.state.capture)
    finally:
        control.boundary.close(withdraw=True)
        control.revoke(close=True)
        try:
            app.state.capture.close()
        finally:
            server.stop()
    return not stop.is_set()


def _context_is_released():
    lifecycle = ProfileLifecycle(StoragePaths().root)
    try:
        with lifecycle.exclusive_context(), lifecycle.stopped():
            return True
    except (StorageError, RuntimeError):
        return False


def launch():
    while True:
        choice = choose()
        if choice is None:
            return 0
        if choice == "engine":
            from main import EXIT_Q, main
            result = main()
            status = int(result)
            if status == 0 and getattr(result, "reason", None) == EXIT_Q:
                if _context_is_released():
                    continue
                from tkinter import messagebox
                messagebox.showerror("ZeroUI-AC",
                    "No se pudo confirmar la liberación del contexto. Revise el cierre anterior.")
                return 1
            return status
        try:
            if not administer():
                raise RuntimeError("Server unavailable")
        except (StorageError, RuntimeError, OSError):
            from tkinter import messagebox
            messagebox.showerror("ZeroUI-AC", "Administración no disponible. Revise el cierre anterior y el puerto local.")
            return 1


if __name__ == "__main__":
    raise SystemExit(launch())
