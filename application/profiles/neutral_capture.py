"""Camera-only, single-use measurements. The native owner alone may approve."""
from contextlib import ExitStack
from dataclasses import dataclass
import secrets
from threading import Thread
import time

from infrastructure.persistence.json_repository import StorageConflict


class MeasurementConflict(StorageConflict):
    def __init__(self, expired=False):
        self.code = "measurement_expired" if expired else "measurement_invalid"
        super().__init__(self.code)


class MeasurementExpired(RuntimeError):
    # OSError (including TimeoutError) belongs to the storage lease's I/O
    # failure contract. This timeout concerns only the measurement.
    pass


class CameraUnavailable(RuntimeError):
    pass


PREPARATION_SECONDS = 5


@dataclass
class _Preview:
    # Never store Tk objects or callbacks here. Access under Control.lock.
    frame: bytes | None = None
    hidden: bool = False
    detected: bool = False
    start_at: float | None = None
    cancelled: bool = False


class _CapturePermit:
    def __init__(self, capture, ticket):
        self.capture = capture
        self.ticket = ticket

    def __call__(self):
        c = self.capture
        with c.control.lock:
            return bool(c._current() and c.request_id is self.ticket and c.state == "pending"
                        and not (c.preview and c.preview.cancelled))

    def report(self, phase):
        with self.capture.control.lock:
            if self.capture.request_id is self.ticket:
                self.capture.phase = phase
                if phase == "releasing" and self.capture.preview:
                    self.capture.preview.frame = None

    def may_sample(self):
        # Check before camera.read: a blocked read cannot turn a frame from
        # the preparation interval into the first measurement.
        c = self.capture
        with c.control.lock:
            if not self():
                return None
            return c.preview is None or (c.preview.start_at is not None and c.clock() >= c.preview.start_at)

    def preview_frame(self, frame, detected, ready):
        import cv2
        c = self.capture
        with c.control.lock:
            if not self():
                return False
            view = c.preview
            if view is None:
                return True
            visible = not view.hidden
        image = None
        if visible:
            height, width = frame.shape[:2]
            scale = min(480 / width, 300 / height, 1)
            small = cv2.resize(frame, (max(1, int(width * scale)), max(1, int(height * scale))),
                               interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".ppm", small)
            if not ok:
                raise RuntimeError("Preview unavailable")
            image = buf.tobytes()
        with c.control.lock:
            if not self():
                return False
            view.detected = detected
            view.frame = None if view.hidden else image
            c.phase = ("searching" if not detected else
                       "measuring" if ready else "positioning")
            return ready


def acquire(resources, permitted):
    # Deferred imports: opening the catalog needs neither a camera nor an engine.
    import cv2
    from modules.vision.face_tracker import FaceTracker
    from modules.vision.head_pose import HeadPoseEstimator

    if not permitted():
        raise PermissionError
    camera = cv2.VideoCapture()
    def release_camera():
        camera.release()
        if camera.isOpened() is True:
            raise RuntimeError("Camera release unconfirmed")

    resources.callback(release_camera)
    if not permitted():
        raise PermissionError
    try:
        if not camera.open(0, cv2.CAP_DSHOW):
            raise CameraUnavailable
    except cv2.error as exc:
        raise CameraUnavailable from exc
    if not permitted():
        raise PermissionError
    face = FaceTracker()
    resources.callback(face.close)
    pose = HeadPoseEstimator()
    if isinstance(permitted, _CapturePermit):
        permitted.report("searching")
    samples = []
    clock = permitted.capture.clock if isinstance(permitted, _CapturePermit) else time.monotonic
    deadline = clock() + 15
    while clock() < deadline:
        ready = permitted.may_sample() if isinstance(permitted, _CapturePermit) else (True if permitted() else None)
        if ready is None:
            raise PermissionError
        ok, frame = camera.read()
        if not ok or not permitted() or clock() >= deadline:
            break
        frame = cv2.flip(frame, 1)
        landmarks = face.get_landmarks(face.process_frame(frame))
        if isinstance(permitted, _CapturePermit) and not permitted.preview_frame(
                frame, landmarks is not None, ready):
            continue
        if landmarks is None:
            continue
        height, width = frame.shape[:2]
        sample = pose.estimate(landmarks, width, height)
        if sample is not None:
            if not samples and isinstance(permitted, _CapturePermit):
                permitted.report("measuring")
            samples.append({axis: sample[axis] for axis in ("yaw", "pitch", "roll")})
            if len(samples) == 10:
                if permitted() and clock() < deadline:
                    return samples
                break
    if clock() >= deadline:
        raise MeasurementExpired("Measurement expired")
    raise RuntimeError("Incomplete measurement")


class NeutralCapture:
    def __init__(self, control, profiles, *, clock=time.monotonic):
        self.control = control
        self.profiles = profiles
        self.clock = clock
        self.worker = None
        self.preview = None
        self.owner = None
        self.request_id = None
        self.state = "idle"
        self.samples = self.reference = None
        self.deadline = 0
        self.phase = None
        self.asked = False
        self.release_unknown = False
        control.on_grant_change = self.cancel

    def cancel(self):
        with self.control.lock:
            self.name = None
            self.preview = None
            self.owner = self.request_id = self.samples = self.reference = None
            self.state = "idle"
            self.phase = None

    def _current(self):
        if self.owner and (self.control.closed or self.owner[0] != self.control.grant_id
                           or self.clock() >= self.deadline):
            self.cancel()
            self.state = "expired"
        return self.owner

    def request(self, grant, uid, revision):
        with self.profiles.lifecycle.stopped():
            reg = self.profiles.snapshot()
            profile = self.profiles._find(reg, uid)
            if reg.revision != revision:
                raise StorageConflict
            purpose = "assisted" if profile.draft else "manual"
            if profile.draft and (not profile.draft.preferences or
                                  not any(c.value == "head" for c in profile.draft.preferences.channels)):
                raise StorageConflict
            with self.control.lock:
                if (self.control.closed or grant != self.control.grant_id or self.release_unknown
                        or (self.worker and self.worker.is_alive())
                        or (self._current() and self.state == "pending")):
                    raise StorageConflict
                self.cancel()
                self.owner = grant, uid, revision, purpose
                self.request_id = object()
                self.name = profile.name
                self.phase = "permission"
                self.state, self.asked, self.deadline = "pending", False, self.clock() + 60

    def preview_current(self, ticket):
        with self.control.lock:
            return bool(self._current() and self.request_id is ticket and self.preview
                        and self.state == "pending" and not self.preview.cancelled)

    def hide_preview(self, ticket, hidden):
        with self.control.lock:
            if self.preview_current(ticket):
                self.preview.hidden = hidden
                self.preview.frame = None

    def cancel_preview(self, ticket):
        with self.control.lock:
            if self.preview_current(ticket):
                self.preview.cancelled = True
                self.preview.frame = None
                self.phase = "releasing"

    def take_preview(self, ticket):
        with self.control.lock:
            if not self.preview_current(ticket):
                return None
            p = self.preview
            image, p.frame = p.frame, None
            remaining = None if p.start_at is None else max(0, p.start_at - self.clock())
            return self.phase, p.detected, remaining, image

    def preview_displayed(self, ticket):
        with self.control.lock:
            if self.preview_current(ticket) and self.preview.detected and self.preview.start_at is None:
                self.preview.start_at = self.clock() + PREPARATION_SECONDS

    def prompt(self, ask, *, preview=False):
        # Called by Tk on its owner thread. No lock held over the dialog.
        with self.control.lock:
            if not self._current() or self.asked or self.state != "pending":
                return
            self.asked = True
            ticket, name = self.request_id, self.name
        approved = ask(name)
        with self.control.lock:
            if not self._current() or self.request_id is not ticket:
                return
            if not approved:
                self.state = "denied"
                return
            self.preview = _Preview() if preview else None
            self.phase = "preparing"
            self.deadline = self.clock() + 30
            self.worker = Thread(target=self._measure, args=(ticket,), name="Neutral", daemon=True)
            self.worker.start()
            return ticket

    def _measure(self, ticket):
        permitted = _CapturePermit(self, ticket)

        try:
            with self.profiles.lifecycle.motor() as mark:
                if not permitted() or self.profiles.snapshot().revision != self.owner_revision(ticket):
                    raise StorageConflict
                mark(release_pending=True)
                resources = ExitStack()
                try:
                    samples = acquire(resources, permitted)
                finally:
                    try:
                        try:
                            permitted.report("releasing")
                        finally:
                            resources.close()
                        mark(release_pending=False)
                    except Exception:
                        with self.control.lock:
                            self.release_unknown = True
                        raise
            outcome = "ready"
        except Exception as error:
            outcome = ("unavailable" if isinstance(error, CameraUnavailable) else
                       "expired" if isinstance(error, MeasurementExpired) else "failed")
            if permitted() or self.release_unknown:
                print(f"Medición neutral incompleta ({type(error).__name__}).")

        # Only publish after release and lease exit. A late worker cannot
        # complete an invalidated request, even if it has ten valid poses.
        with self.control.lock, self.control.boundary.lock:
            if not self._current() or self.request_id is not ticket:
                return
            if self.release_unknown:
                outcome = "failed"
            elif self.preview and self.preview.cancelled:
                outcome = "cancelled"
            self.preview = None
            if outcome == "ready":
                self.samples = samples
                self.reference = secrets.token_urlsafe(24)
                self.deadline = self.clock() + 60
            self.state = outcome

    def owner_revision(self, ticket):
        with self.control.lock:
            if not self._current() or self.request_id is not ticket:
                raise StorageConflict
            return self.owner[2]

    def status(self, grant, uid):
        with self.control.lock:
            owner = self._current()
            if self.release_unknown:
                return {"state": "failed", "release_unknown": True}
            if not owner or owner[:2] != (grant, uid):
                return {"state": "expired" if self.state == "expired" else "idle"}
            return {
                "state": self.state, "reference": self.reference,
                "phase": self.phase if self.state == "pending" else None,
                "remaining_ms": max(0, int((self.deadline - self.clock()) * 1000))
                if self.state == "ready" else None,
                "release_unknown": self.release_unknown,
            }

    def consume(self, grant, uid, revision, purpose, reference):
        with self.control.lock:
            owner = self._current()
            if owner and owner[:2] == (grant, uid) and owner[2] != revision:
                raise StorageConflict
            if (owner != (grant, uid, revision, purpose) or self.state != "ready"
                    or not reference.isascii() or not secrets.compare_digest(reference, self.reference)):
                raise MeasurementConflict(expired=self.state == "expired")
            samples = self.samples
            self.cancel()
            return samples

    def close(self):
        self.cancel()
        if self.worker is not None:
            self.worker.join(timeout=5)
        if self.release_unknown or (self.worker and self.worker.is_alive()):
            raise RuntimeError("Camera release unconfirmed")
