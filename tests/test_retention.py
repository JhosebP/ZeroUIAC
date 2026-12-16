from datetime import datetime, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from application.security.retention import preview
from application.profiles.execution_context import ProfileSessions
from infrastructure.persistence.storage_paths import StoragePaths
from modules.adaptation.session_persistence import SessionPersistence


@pytest.mark.parametrize("personal", [True, False])
def test_preview(tmp_path, personal):
    paths = StoragePaths(tmp_path)
    owner = uuid4() if personal else None
    folder = paths.profile_root(owner) if personal else paths.unassigned
    store = ProfileSessions(paths, owner, None) if personal else SessionPersistence(storage_root=paths.root)
    ctx = SimpleNamespace(profile_id=owner, directory=folder, sessions=store, session_id="active")
    store.base_directory.mkdir(parents=True)
    for name in ("old", "recent", "active", "alien", "future", "learning", "invalid"):
        doc = dict(session_id=name, schema_version=1, started_at="2025-01-01T00:00:00Z",
                   ended_at={"future": "2027-01-01T00:00:00Z", "recent": "2025-12-31T00:00:00Z",
                             "invalid": "no date"}.get(name, "2025-01-02T00:00:00Z"),
                   metrics={}, fatigue={"score": None, "level": "unavailable"})
        if personal:
            doc.update(profile_id=str(owner), metrics=dict.fromkeys(store.COUNTERS, 0))
        if name == "alien":
            doc["profile_id"] = str(uuid4())
        (store.base_directory / (name + ".json")).write_text(json.dumps(doc))
    for name in ("old.json.bak", "x.lock", "x.tmp", "x.corrupt"):
        (store.base_directory / name).write_bytes(b"private")
    paths.learning.parent.mkdir(parents=True)
    paths.learning.write_bytes(b"history")
    paths.calibration.parent.mkdir(parents=True)
    paths.calibration.write_bytes(b"config")

    def capture():
        return {p: p.read_bytes() for p in paths.root.rglob("*") if p.is_file()}

    before = capture()
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = preview(paths, ctx, 30, now=now)
    assert [r["path"] for r in rows if r["status"] == "candidate"] == ["sessions/old.json"]
    assert sum(r["status"] == "invalid" for r in rows) == 3
    assert not any(r["status"] == "candidate" for r in preview(paths, ctx, None, now=now))
    with pytest.raises(ValueError):
        preview(paths, ctx, -1)
    ctx.directory = tmp_path
    with pytest.raises(ValueError):
        preview(paths, ctx, 1)
    assert before == capture()
