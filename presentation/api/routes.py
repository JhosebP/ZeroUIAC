"""HTTP routes that delegate exclusively to ZeroUIApplicationFacade."""

from fastapi import Request, APIRouter, HTTPException
from application.interaction.system_mode_manager import UnsafeSystemStateError


def create_router(facade):
    router = APIRouter()

    def invoke(request, operation):
        control = request.app.state.control
        with control.lock:
            if not control.valid(request.headers.get("authorization", "")):
                raise HTTPException(401, "Request denied")
            # Admission linearizes here. Never hold the credential lock over device I/O.
        return dispatch(operation)

    def dispatch(operation):
        try:
            return operation()
        except UnsafeSystemStateError:
            raise HTTPException(status_code=503, detail="Estado inseguro al liberar acciones") from None
        except Exception:
            raise HTTPException(
                status_code=500,
                detail="Internal ZeroUI operation failed",
            ) from None

    @router.get("/health")
    def health():
        return {"status": "ok", "service": "zeroui-ac"}

    @router.get("/status")
    def status(request: Request):
        return invoke(request, facade.get_system_status)

    @router.get("/session")
    def session(request: Request):
        return invoke(request, facade.get_session_metrics)

    @router.get("/adaptation")
    def adaptation(request: Request):
        return invoke(request, facade.get_adaptation_state)

    @router.get("/commands")
    def commands(request: Request):
        return invoke(request, facade.get_commands)

    @router.post("/system/suspend")
    def suspend(request: Request):
        return invoke(request, facade.suspend)

    @router.post("/system/activate")
    def activate(request: Request):
        return invoke(request, facade.activate)

    @router.post("/commands/show")
    def show_commands(request: Request):
        return invoke(request, facade.show_commands)

    @router.post("/commands/hide")
    def hide_commands(request: Request):
        return invoke(request, facade.hide_commands)

    return router
