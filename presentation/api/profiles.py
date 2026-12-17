"""Administrative projections. Never return a registry or a raw calibration."""
from contextlib import contextmanager
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, model_validator, PositiveFloat, PositiveInt

from application.profiles.profile_service import ProfileService
from presentation.api.contracts import ChannelName, DTO, Revision, invoke


class Name(Revision):
    name: str


class Create(Name):
    mode: Literal["manual", "assisted"]


class Enabled(Revision):
    enabled: bool


class Selection(Revision):
    profile_id: str | None
    confirmed: bool


class Channels(Revision):
    channels: list[ChannelName] = Field(min_length=1, max_length=3)


class Settings(DTO):
    sensitivity_x: PositiveFloat
    sensitivity_y: PositiveFloat
    dead_zone: float = Field(ge=0)
    selected_limb: Literal["izquierda", "derecha"]
    microphone_gain: PositiveFloat
    microphone_sample_rate: PositiveInt

    @classmethod
    def project(cls, calibration):
        return cls(**{k: getattr(calibration, k) for k in cls.model_fields})


class SettingsPatch(DTO):
    sensitivity_x: PositiveFloat | None = None
    sensitivity_y: PositiveFloat | None = None
    dead_zone: float | None = Field(default=None, ge=0)
    selected_limb: Literal["izquierda", "derecha"] | None = None
    microphone_gain: PositiveFloat | None = None
    microphone_sample_rate: PositiveInt | None = None

    @model_validator(mode="after")
    def reject_explicit_null(self):
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Invalid setting")
        return self


class Manual(Channels):
    settings: SettingsPatch
    neutral_ref: str | None = None


ReviewKey = Literal["neutral", "range", "gain", "sample_rate", "limb"]


class Confirm(Revision):
    resolutions: dict[ReviewKey, Literal["current", "draft"]] = Field(default_factory=dict)


class Draft(DTO):
    review_fields: list[ReviewKey]
    channels: list[ChannelName]
    available: list[ChannelName]
    pending: list[str]
    settings: Settings
    neutral_recorded: bool


class Choices(Revision):
    available: list[ChannelName]
    selected: list[ChannelName]


class Voice(Revision):
    gain: PositiveFloat
    sample_rate: PositiveInt


class Limb(Revision):
    lateralidad: Literal["izquierda", "derecha"]


class Pose(Revision):
    reference: str


class Capture(Revision):
    kind: Literal["neutral"]


class CaptureStatus(DTO):
    phase: Literal["permission", "preparing", "searching", "positioning", "measuring", "releasing"] | None = None
    remaining_ms: int | None = Field(default=None, ge=0, le=60000)
    release_unknown: bool = False
    state: Literal["idle", "pending", "ready", "denied", "cancelled", "failed", "unavailable", "expired"]
    reference: str | None = None


class Pending(DTO):
    pending: bool


class Row(DTO):
    id: str
    name: str
    enabled: bool
    mode: Literal["manual", "assisted"]
    status: Literal["ready", "pending"]
    has_draft: bool


class Catalog(Revision):
    selected_id: str | None
    selection_uncertain: bool
    profiles: list[Row]


class Detail(Revision):
    draft: Draft | None
    profile: Row
    channels: list[ChannelName]
    settings: Settings
    neutral_recorded: bool


class Ack(DTO):
    saved: bool
    profile_id: str | None


def key(value):
    try:
        parsed = UUID(value)
        if str(parsed) == value:
            return parsed
    except ValueError:
        pass
    raise HTTPException(422, "invalid_id")


def row(profile):
    return Row(id=str(profile.profile_id), name=profile.name, enabled=profile.enabled,
               mode=profile.mode.value, status=profile.status.value, has_draft=profile.draft is not None)


def admin_router(control, root, capture):
    router = APIRouter(prefix="/profiles")

    def service(grant):
        @contextmanager
        def publication():
            # Only the atomic primary rename runs inside this admission gate.
            with control.lock, control.boundary.lock:
                if control.closed or control.grant_id != grant:
                    raise HTTPException(401, "Request denied")
                yield
        return ProfileService(root, publication=publication)

    @router.get("", response_model=Catalog)
    def catalog(request: Request):
        def read(grant):
            reg = service(grant).snapshot()
            return Catalog(revision=reg.revision, selection_uncertain=reg.recovery_id is not None,
                           selected_id=str(reg.selected_id) if reg.selected_id else None,
                           profiles=[row(p) for p in reg.profiles.values()])
        return invoke(request, read)

    @router.get("/{id}", response_model=Detail)
    def detail(request: Request, id: str):
        def read(grant):
            profiles = service(grant)
            reg = profiles.snapshot()
            profile = profiles._find(reg, key(id))
            draft = profile.draft
            progress = None if not draft else Draft(
                review_fields=profiles.review_fields(profile),
                channels=[c.value for c in draft.preferences.channels] if draft.preferences else [],
                available=[c.value for c in draft.available], pending=list(draft.pending_steps()),
                settings=Settings.project(draft.calibration), neutral_recorded=draft.calibration.is_calibrated)
            return Detail(draft=progress, revision=reg.revision, profile=row(profile),
                          channels=[c.value for c in profile.preferences.channels],
                          neutral_recorded=profile.calibration.is_calibrated,
                          settings=Settings.project(profile.calibration))
        return invoke(request, read)

    @router.post("", response_model=Ack, status_code=201)
    def create(request: Request, body: Create):
        def save(grant):
            profile = service(grant).create(body.name, body.mode, revision=body.revision)
            return Ack(saved=True, profile_id=str(profile.profile_id))
        return invoke(request, save)

    @router.post("/selection", response_model=Ack)
    def selection(request: Request, body: Selection):
        def save(grant):
            if not body.confirmed:
                raise HTTPException(422, "confirmation_required")
            profiles = service(grant)
            uid = None if body.profile_id is None else key(body.profile_id)
            if uid:
                p = profiles.get(uid)
                if not p.enabled or p.status.value != "ready":
                    raise HTTPException(409, "not_ready")
            profiles.select(uid, revision=body.revision)
            return Ack(saved=True, profile_id=body.profile_id)
        return invoke(request, save)

    def mutate(request, id, body, operation):
        def save(grant):
            profiles = service(grant)
            uid = key(id)
            if isinstance(body, Channels) and profiles.get(uid).draft is not None:
                raise HTTPException(409, "draft_open")
            operation(profiles, uid, grant)
            return Ack(saved=True, profile_id=id)
        return invoke(request, save)

    @router.post("/{id}/rename", response_model=Ack)
    def rename(request: Request, id: str, body: Name):
        return mutate(request, id, body, lambda p, uid, _: p.rename(uid, body.name, revision=body.revision))

    @router.post("/{id}/enabled", response_model=Ack)
    def enable(request: Request, id: str, body: Enabled):
        return mutate(request, id, body, lambda p, uid, _: p.set_enabled(uid, body.enabled, revision=body.revision))

    @router.post("/{id}/channels", response_model=Ack)
    def channels(request: Request, id: str, body: Channels):
        return mutate(request, id, body, lambda p, uid, _: p.update_preferences(
            uid, body.channels, revision=body.revision))

    @router.post("/{id}/manual", response_model=Ack)
    def manual(request: Request, id: str, body: Manual):
        def save(p, uid, grant):
            neutral = None
            if body.neutral_ref is not None:
                if "head" not in body.channels:
                    raise HTTPException(422, "head_required")
                neutral = p.measured_neutral(capture.consume(
                    grant, uid, body.revision, "manual", body.neutral_ref))
            p.configure_manual(uid, body.channels, revision=body.revision,
                               neutral=neutral, **body.settings.model_dump(exclude_unset=True))
        return mutate(request, id, body, save)

    @router.post("/{id}/capture", response_model=Pending, status_code=202)
    def request_measurement(request: Request, id: str, body: Capture):
        def start(grant):
            capture.request(grant, key(id), body.revision)
            return Pending(pending=True)
        return invoke(request, start)

    @router.get("/{id}/capture", response_model=CaptureStatus)
    def status(request: Request, id: str):
        return invoke(request, lambda g: capture.status(g, key(id)))

    @router.post("/{id}/assisted/begin", response_model=Ack)
    def begin(request: Request, id: str, body: Revision):
        return mutate(request, id, body, lambda p, uid, _: p.begin_assisted(uid, revision=body.revision))

    @router.post("/{id}/assisted/channels", response_model=Ack)
    def choose(request: Request, id: str, body: Choices):
        return mutate(request, id, body, lambda p, uid, _: p.choose_assisted_channels(
            uid, body.available, body.selected, revision=body.revision))

    @router.post("/{id}/assisted/voice", response_model=Ack)
    def voice(request: Request, id: str, body: Voice):
        return mutate(request, id, body, lambda p, uid, _: p.configure_assisted_voice(
            uid, body.gain, body.sample_rate, revision=body.revision))

    @router.post("/{id}/assisted/limb", response_model=Ack)
    def limb(request: Request, id: str, body: Limb):
        return mutate(request, id, body, lambda p, uid, _: p.configure_assisted_limb(
            uid, body.lateralidad, revision=body.revision))

    @router.post("/{id}/assisted/pose", response_model=Ack)
    def pose(request: Request, id: str, body: Pose):
        return mutate(request, id, body, lambda p, uid, g: p.record_assisted_pose(
            uid, capture.consume(g, uid, body.revision, "assisted", body.reference),
            revision=body.revision))

    @router.post("/{id}/assisted/verify", response_model=Ack)
    def verify(request: Request, id: str, body: Revision):
        return mutate(request, id, body, lambda p, uid, _: p.verify_assisted(uid, revision=body.revision))

    @router.post("/{id}/assisted/confirm", response_model=Ack)
    def confirm(request: Request, id: str, body: Confirm):
        return mutate(request, id, body, lambda p, uid, _: p.confirm_assisted(
            uid, revision=body.revision, resolutions=body.resolutions))

    @router.post("/{id}/assisted/cancel", response_model=Ack)
    def cancel(request: Request, id: str, body: Revision):
        return mutate(request, id, body, lambda p, uid, _: p.cancel_assisted(uid, revision=body.revision))

    return router
