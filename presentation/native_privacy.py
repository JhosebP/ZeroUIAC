"""Native console companion. All Tk operations stay on the UI thread."""
from contextlib import contextmanager
from threading import Event, Thread
from application.security.consent import Consent


def _ask_permission(root, title, message):
    """Called synchronously by the Tk owner after its attention request."""
    import tkinter as tk
    from tkinter import messagebox

    try:
        previous = root.attributes("-topmost")
    except (AttributeError, tk.TclError):
        previous = None  # Keep the existing lift/taskbar fallback.
    elevate = previous in (0, "0")
    try:
        if elevate:
            root.attributes("-topmost", True)
            root.update_idletasks()
        return messagebox.askyesno(title, message, parent=root, default="no") is True
    finally:
        # A failed restoration aborts permission and propagates to panel cleanup.
        if elevate:
            root.attributes("-topmost", previous)


def _panel(control, stop, ready, consent=None, *, capture=None):
    import tkinter as tk
    from tkinter import ttk
    from presentation.neutral_preview import request_attention

    root = tk.Tk()
    timer = preview = None
    callback_failed = False
    try:
        root.title("ZeroUI-AC · Privacidad local")
        root.withdraw()
        admin = control.scope == "administration"
        if admin:
            root.title("ZeroUI-AC · Administración de perfiles")
        reasons = {
            "microphone": "Micrófono para comandos, reactivación y dictado en la ventana activa.",
            "camera": "Cámara para seguimiento de movimientos y vista previa.",
        }

        def ask(device):
            return _ask_permission(root, "Permiso para esta ejecución",
                reasons[device] + "\nProcesamiento local incluso en suspensión. "
                "Puede retirar el permiso cerrando este panel y finalizar el motor. ¿Autoriza?")

        if admin:
            ttk.Label(root, text="Aprobar permite consultar y editar todos los perfiles locales.\n"
                      "Motor detenido. Cierra este panel para volver al inicio.", padding=10).pack()
        ttk.Label(root, text="Panel web local · http://127.0.0.1:8765/", padding=8).pack()
        info = ttk.Label(root, padding=10)
        info.pack()
        shown = [None]

        def button(label, fn):
            widget = ttk.Button(root, text=label, command=fn)
            widget.pack(fill="x", pady=4, ipady=12)
            widget.bind("<Return>", lambda event: event.widget.invoke())
            return widget

        def decide(allow):
            control.decide(shown[0], allow, replace=True)

        def leave():
            if consent:
                consent.withdraw()
            else:
                control.revoke(close=True)
            root.quit()

        def open_dashboard():
            import webbrowser
            webbrowser.open("http://127.0.0.1:8765/")

        button("Abrir panel web local", open_dashboard)
        button("Abrir o renovar vinculación (60 s)", control.open_window)
        approve = button("Aprobar y sustituir sesión si existe", lambda: decide(True))
        button("Rechazar solicitud", lambda: decide(False))
        button("Revocar control web", control.revoke)
        button("Retirar permisos y salir" if consent else "Cerrar vinculación", leave).focus_set()
        root.protocol("WM_DELETE_WINDOW", leave)

        def ask_camera(name):
            # Only on the Tk owner, once per request. Do not force keyboard
            # focus or make the panel permanently topmost.
            request_attention(root)
            approved = _ask_permission(root, "Medir posición neutral",
                f"Perfil {name}. ¿Autorizas usar solo la cámara para medir tu posición neutral?\n"
                "Verás una imagen local en directo. No se guardará ni se enviará al navegador. "
                "Puedes ocultarla o cancelar con Esc. Cierra el panel para retirar el permiso.")
            return approved and not stop.is_set()

        def tick():
            nonlocal timer, preview
            timer = None
            if stop.is_set() or (admin and control.closed):
                root.quit()
                return
            if capture:
                if preview and not preview.refresh():
                    preview = None
                ticket = capture.prompt(ask_camera, preview=True)
                if ticket is not None and capture.preview_current(ticket):
                    from presentation.neutral_preview import NeutralPreview
                    preview = NeutralPreview(root, capture, ticket)
            session, phase, code = control.status()
            shown[0] = code if phase == "pending" else None
            approve.configure(state="normal" if shown[0] else "disabled")
            message = f"Control {session} · Solicitud {phase}\nCompare el código con su panel antes de aprobar {shown[0] or ''}"
            if consent:
                if consent.suspended:
                    message += "\nInteracción suspendida. Sigue autorizado el procesamiento de sensores."
                for name, record in consent.snapshot().items():
                    message += f"\n{name} · {record['state']}"
            if capture and capture.worker and capture.worker.is_alive():
                message += "\nCámara en medición. Cerrar detiene la captura."
            info.configure(text=message)
            timer = root.after(60 if preview else 150, tick)

        def callback_error(exc_type, value, traceback):
            nonlocal callback_failed
            callback_failed = True
            root.quit()

        root.report_callback_exception = callback_error
        if consent:
            # The owner window is visible before any modal permission dialog.
            request_attention(root)
            if not consent.request(ask):
                return
        else:
            root.deiconify()
        tick()
        ready.set()
        if timer is not None:
            root.mainloop()
        if callback_failed:
            raise RuntimeError("Error de evento del panel de privacidad.")
    finally:
        try:
            if not stop.is_set() and consent and not consent.withdrawn.is_set():
                consent.withdraw()
        finally:
            # Break both Python cycles (root -> handler -> root and tick ->
            # tick -> widgets). Tcl must not survive until GC on another thread.
            tick = None
            vars(root).pop("report_callback_exception", None)
            try:
                if timer is not None:
                    root.after_cancel(timer)
            finally:
                try:
                    if preview:
                        preview.cancel()
                        preview = None
                finally:
                    root.destroy()


@contextmanager
def native_panel(control, consent=None):
    stop, ready, failed, finished = Event(), Event(), Event(), Event()

    def run():
        try:
            _panel(control, stop, ready, consent)
        except Exception as error:
            failed.set()
            print(f"Panel de privacidad no disponible ({type(error).__name__}).")
            if consent:
                consent.withdraw()
        finally:
            try:
                control.revoke(close=True)
            finally:
                ready.set()
                finished.set()

    worker = Thread(target=run, name="Privacidad", daemon=False)
    worker.start()
    try:
        ready.wait()
        if failed.is_set():
            raise RuntimeError("Error de inicio del panel de privacidad.")
        yield
    finally:
        stop.set()
        try:
            control.revoke(close=True)
        finally:
            # Repeated Ctrl+C must not interrupt a live Thread.join on Windows.
            while not finished.is_set():
                try:
                    finished.wait(0.2)
                except KeyboardInterrupt:
                    print("Esperando el cierre del panel de privacidad.")
            worker.join()
    if failed.is_set():
        raise RuntimeError("Error de cierre del panel de privacidad.")


@contextmanager
def authorize(context, visual):
    consent = Consent(context, visual)
    with native_panel(consent.control, consent):
        yield consent
