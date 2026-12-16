"""Read-only preview for a trusted execution context. Never recover or lock a file."""
from datetime import datetime, timedelta, timezone
from stat import S_ISREG

from infrastructure.persistence.json_repository import JsonRepository, decode
from modules.adaptation.session_persistence import validate_session_id


def preview(paths, context, days, *, now=None):
    if days is not None and (type(days) is not int or not 1 <= days <= 36500):
        raise ValueError("Invalid retention interval")
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise ValueError("UTC offset required")
    root = paths.unassigned if context.profile_id is None else paths.profile_root(context.profile_id)
    folder = root / "sessions"
    if root != context.directory or folder != context.sessions.base_directory:
        raise ValueError("Context mismatch")
    owner = str(context.profile_id) if context.profile_id else None
    results = []
    try:
        for node in (*reversed(folder.parents), folder):
            JsonRepository._check_node(node)
        files = sorted(folder.iterdir())
    except (OSError, ValueError) as error:
        return [{"path": "sessions", "status": type(error).__name__}]
    for path in files:
        row = {"path": "sessions/" + path.name, "status": "excluded"}
        results.append(row)
        try:
            if path.suffix != ".json" or path.stem.casefold() in {
                "learning", "registry", "user_calibration", "motor-state", "q_learning",
                context.session_id.casefold()
            }:
                continue
            validate_session_id(path.stem)
            JsonRepository._check_node(path)
            info = path.lstat()
            if not S_ISREG(info.st_mode):
                continue
            row["bytes"] = info.st_size
            doc = context.sessions._validate_summary(decode(path.read_bytes()))
            ended = datetime.fromisoformat(doc["ended_at"])
            if doc.get("profile_id") != owner or doc["session_id"] != path.stem or ended > now:
                row["status"] = "invalid"
            else:
                row["status"] = "candidate" if days and ended < now - timedelta(days=days) else "keep"
        except OSError:
            row["status"] = "access_error"
        except (ValueError, TypeError, OverflowError, RecursionError, KeyError, AttributeError):
            row["status"] = "invalid"
    return results
