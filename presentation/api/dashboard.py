"""Sensor, fatigue and adaptation projections of the current run only."""
from typing import Annotated, Literal
from fastapi import APIRouter, Request, HTTPException
from pydantic import Field

from application.interaction.system_mode_manager import UnsafeSystemStateError
from presentation.api.contracts import DTO, Context, invoke


Unit = Annotated[float, Field(ge=0, le=1)]
Component = Literal["duration", "voice_error", "action_interval", "movement", "switching"]


class Fatigue(DTO):
    level: Literal["low", "medium", "high", "unavailable"]
    score: Unit | None
    components: dict[Component, Unit]
    coverage: Literal["full", "partial", "unavailable", "unknown"]


class Device(DTO):
    device: Literal["camera", "microphone"]
    required: bool
    authorized: bool
    available: bool | None
    state: str
    capture_observed: bool
    interaction_suspended: bool
    withdrawn: bool
    release_unknown: bool


class Devices(DTO):
    devices: list[Device]


class Change(DTO):
    enabled: bool


class Factors(DTO):
    head_sensitivity_factor: float
    limb_sensitivity_factor: float


class Weights(DTO):
    head: float
    limb: float
    voice: float
    gesture: float


class Values(DTO):
    factors: Factors
    weights: Weights


class Safety(DTO):
    enabled: bool
    effective: bool
    blocked: bool
    policy_configured: bool
    state: Literal["waiting", "disabled", "policy_pending", "provisional", "restore_error", "unavailable"]
    provisional_action: str | None
    last: str | None
    base_x: float
    base_y: float
    confirmed: Values | None
    applied: Values | None


def context_view(context):
    return Context(scope="engine", mode=context.mode, profile_name=context.profile_name,
                   channels=sorted(c.value for c in context.channels),
                   capabilities=["controls", "adaptation", "devices", "history", "fatigue"])


def live_fatigue(view):
    estimate = view and view["fatigue"]
    if not estimate or not estimate.available:
        return Fatigue(level="unavailable", score=None, components={}, coverage="unavailable")
    parts = {key: getattr(estimate, key + "_component") for key in estimate.available_components}
    return Fatigue(level=estimate.level, score=estimate.score, components=parts,
                   coverage="full" if len(parts) == 5 else "partial")


def dashboard_router(facade, context, consent):
    router = APIRouter()

    @router.get("/devices", response_model=Devices)
    def devices(request: Request):
        def read(_):
            records = consent.snapshot()
            return Devices(devices=[Device(device=d, **records.get(d, dict(
                required=False, authorized=False, available=None, state="no requerido",
                interaction_suspended=consent.suspended, withdrawn=consent.withdrawn.is_set(),
                capture_observed=False, release_unknown=False))) for d in ("microphone", "camera")])
        return invoke(request, read)

    @router.get("/fatigue", response_model=Fatigue)
    def fatigue(request: Request):
        return invoke(request, lambda _: live_fatigue(facade.session_signals()))

    def safety(enabled=None):
        try:
            current, values = facade.dashboard_safety(enabled)
        except UnsafeSystemStateError:
            raise HTTPException(503, "unsafe_state") from None
        except RuntimeError:
            raise HTTPException(409, "suspended") from None
        pending = current.get("provisional")
        base = context.calibration.get_profile()
        return Safety(enabled=current["enabled"], effective=current.get("effective", False),
                      blocked=current.get("blocked", False), state=current["state"],
                      policy_configured=current.get("policy_configured", False),
                      provisional_action=pending["action"] if pending else None,
                      last=current.get("last"), base_x=base.sensitivity_x, base_y=base.sensitivity_y,
                      confirmed=pending["previous"] if pending else values,
                      applied=pending["provisional"] if pending else values)

    @router.get("/adaptation/safety", response_model=Safety)
    def adaptation(request: Request):
        return invoke(request, lambda _: safety())

    @router.post("/adaptation/enabled", response_model=Safety)
    def enable(request: Request, body: Change):
        return invoke(request, lambda _: safety(body.enabled))

    return router
