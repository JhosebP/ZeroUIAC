"""Bounded primary-only archive views scoped to the execution and control grant."""
import hmac
import secrets
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from infrastructure.persistence.json_repository import InvalidDocument, UnsafePath, StorageConflict
from modules.adaptation.session_persistence import COUNT_METRICS, NUMERIC_METRICS, RATES
from presentation.api.contracts import DTO, invoke
from presentation.api.dashboard import Fatigue


class PageRequest(DTO):
    limit: int = Field(ge=1, le=20)
    cursor: str | None = Field(max_length=96)


class DetailRequest(DTO):
    session_id: str = Field(pattern="^[A-Za-z0-9_-]{1,128}$")


class Summary(DTO):
    session_id: str
    started_at: str
    ended_at: str
    duration_seconds: float | None
    active_seconds: float | None
    suspended_seconds: float | None
    idle_seconds: float | None
    total_events: int | None
    error_events: int | None
    fatigue: Fatigue


class Detail(Summary):
    metrics: dict[str, float | int]


class Page(DTO):
    items: list[Summary]
    next_cursor: str | None
    excluded_count: int


def history_router(context):
    router = APIRouter(prefix="/history")
    secret = secrets.token_bytes(32)
    storage = context.sessions

    def read(identifier, *, detail=False):
        if identifier.casefold() in {context.session_id.casefold(), "learning", "registry", "motor-state",
                                     "q_learning", "user_calibration"}:
            return None
        try:
            doc = storage.read_closed(identifier, context.profile_id, context.directory)
        except (InvalidDocument, UnsafePath):
            return None
        if not doc or datetime.fromisoformat(doc["ended_at"]) > datetime.now(timezone.utc):
            return None
        metrics = doc["metrics"]
        fatigue = doc["fatigue"]
        common = dict(session_id=identifier, started_at=doc["started_at"], ended_at=doc["ended_at"],
                      duration_seconds=metrics.get("duration_seconds"), total_events=metrics.get("total_events"),
                      active_seconds=metrics.get("active_seconds"),
                      suspended_seconds=metrics.get("suspended_seconds"),
                      idle_seconds=metrics.get("idle_seconds"),
                      error_events=metrics.get("error_events"), fatigue=Fatigue(
                          level=fatigue["level"], score=fatigue["score"],
                          components=fatigue.get("components", {}),
                          coverage=fatigue.get("coverage", "unknown")))
        if not detail:
            return Summary(**common)
        allowed = COUNT_METRICS | NUMERIC_METRICS | RATES | set(getattr(storage, "COUNTERS", ()))
        return Detail(**common, metrics={k: v for k, v in metrics.items() if k in allowed})

    @router.post("/page", response_model=Page)
    def page(request: Request, body: PageRequest):
        def load(grant):
            ids = storage.closed_ids(context.profile_id, context.directory)
            signature = hmac.new(secret, digestmod="sha256")
            signature.update(f"{grant}:{body.limit}:".encode())
            signature.update(",".join(ids).encode())

            def cursor(index):
                tag = signature.copy()
                tag.update(f":{index}".encode())
                return f"{index}.{tag.hexdigest()}"

            index = 0
            if body.cursor is not None:
                prefix = body.cursor.partition(".")[0]
                if (not body.cursor.isascii() or not prefix.isdigit()
                        or not hmac.compare_digest(cursor(int(prefix)), body.cursor)):
                    raise StorageConflict
                index = int(prefix)
            window = ids[index:index+body.limit]
            items = [entry for i in window if (entry := read(i)) is not None]
            end = index + len(window)
            return Page(items=items, next_cursor=cursor(end) if end < len(ids) else None,
                        excluded_count=len(window)-len(items))
        return invoke(request, load)

    @router.post("/detail", response_model=Detail)
    def detail(request: Request, body: DetailRequest):
        def load(_):
            item = read(body.session_id, detail=True)
            if item is None:
                raise HTTPException(404, "not_found")
            return item
        return invoke(request, load)

    return router
