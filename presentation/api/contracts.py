"""Closed schemas for local dashboard operations. No persistence types."""
from typing import Literal
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from application.profiles.neutral_capture import MeasurementConflict
from application.profiles.profile_lifecycle import ProfileRuntimeBlocked
from application.profiles.profile_service import ProfileNotFound, ProfileStepConflict
from infrastructure.persistence.json_repository import (
    InvalidDocument, StorageBusy, StorageConflict, StorageError,
)


class DTO(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


ChannelName = Literal["voice", "head", "limb"]


class Context(DTO):
    scope: Literal["engine", "administration"]
    mode: Literal["personalized", "unassigned"] | None
    profile_name: str | None
    channels: list[ChannelName]
    capabilities: list[str]


class Revision(DTO):
    revision: str | None = Field(pattern="^[a-f0-9]{64}$")


def admit(request: Request):
    control = request.app.state.control
    with control.lock:
        if not control.valid(request.headers.get("authorization", "")):
            raise HTTPException(401, "Request denied")
        return control.grant_id


def invoke(request, operation):
    grant = admit(request)
    try:
        return operation(grant)
    except HTTPException:
        raise
    except ProfileNotFound:
        raise HTTPException(404, "not_found") from None
    except ProfileRuntimeBlocked:
        raise HTTPException(503, "release_pending") from None
    except StorageBusy:
        raise HTTPException(409, "busy") from None
    except MeasurementConflict as error:
        raise HTTPException(409, error.code) from None
    except StorageConflict:
        raise HTTPException(409, "revision_conflict") from None
    except ProfileStepConflict:
        raise HTTPException(409, "invalid_step") from None
    except InvalidDocument:
        raise HTTPException(422, "invalid_settings") from None
    except (StorageError, OSError):
        raise HTTPException(503, "storage_unavailable") from None
    except Exception:
        raise HTTPException(500, "operation_failed") from None
