"""In-memory constraints for one engine. No raw interaction payloads."""
from collections import deque
from copy import deepcopy
from dataclasses import asdict
from enum import Enum
from fractions import Fraction

from modules.adaptation.adaptive_actions import AdaptiveAction as Action
from modules.adaptation.adaptive_channel_weights import AdaptiveChannelWeights
from modules.adaptation.adaptive_parameters import AdaptiveParametersManager


class Verdict(str, Enum):
    ACCEPT = "acceptable"
    DETERIORATION = "deterioration"
    DISCARD = "incomparable"
    CRITICAL = "critical"


def configuration(applier):
    result = {}
    for name, manager in (("factors", applier.parameters_manager),
                          ("weights", applier.channel_weights)):
        try:
            result[name] = asdict(manager.snapshot()) if manager is not None else {}
        except Exception:
            result[name] = {}
    return result


def target(action):
    direction, source, field = action.value.split("_")
    is_factor = field == "sensitivity"
    return ("factors" if is_factor else "weights",
            source + "_sensitivity_factor" if is_factor else source,
            source, 1 if direction == "increase" else -1)


def expected_change(before, action, applier):
    result = deepcopy(before)
    if action != Action.NO_CHANGE:
        group, key, _, sign = target(action)
        manager = AdaptiveParametersManager if group == "factors" else AdaptiveChannelWeights
        result[group][key] = round(result[group][key] + sign * manager.STEP, 2)
    return result


def mask(snapshot, applier, available=None):
    """An enabled sensor alone does not demonstrate recent tracking."""
    evidence = snapshot.get("evidence", {})
    enabled = set(snapshot.get("channels") or ())
    try:
        observed = set(evidence.get("observed", ()) if available is None else available())
    except Exception:
        observed = set()
    current = configuration(applier)
    allowed = [Action.NO_CHANGE]
    rejected = {}
    for action in Action:
        if action == Action.NO_CHANGE:
            continue
        group, key, source, sign = target(action)
        value = current[group].get(key)
        if ("limb" if source == "gesture" else source) not in enabled:
            reason = "disabled_channel"
        elif source not in observed or value is None:
            reason = "unavailable"
        else:
            if group == "factors":
                manager = AdaptiveParametersManager
                bounds = manager.MIN_FACTOR, manager.MAX_FACTOR
            else:
                manager = AdaptiveChannelWeights
                bounds = manager.MIN_WEIGHT, manager.MAX_WEIGHT
            candidate = round(value + sign * manager.STEP, 2)
            if bounds[0] <= value <= bounds[1] and bounds[0] <= candidate <= bounds[1]:
                allowed.append(action)
                continue
            reason = "saturated" if value in bounds else "outside_limits"
        rejected[action.value] = reason
    return tuple(allowed), rejected


def observation(snapshot, profile=None):
    evidence = snapshot.get("evidence", {})
    return {"session": snapshot.get("session_id"), "profile": profile,
            "channels": sorted(getattr(c, "value", c) for c in snapshot.get("channels") or ()),
            **{key: deepcopy(evidence.get(key)) for key in (
                "signal_version", "generation", "sequence", "since", "window_start", "window_end",
                "opportunities", "pending_operations", "truncated", "expired",
                "eligible", "technical_gap", "gap_reason", "suspended", "groups", "observed")}}


def comparable(before, after):
    return (all(before[k] == after[k] for k in
                ("session", "channels", "signal_version", "generation"))
            and before["eligible"] and after["eligible"]
            and before["sequence"] < after["sequence"]
            and before["window_end"] <= after["window_end"]
            and bool(before["groups"]) and before["groups"].keys() == after["groups"].keys())


def valid_reference(view):
    if (view.get("eligible") is not True or not view.get("groups")
            or type(view.get("generation")) is not int
            or type(view.get("sequence")) is not int
            or type(view.get("opportunities")) is not int):
        return False
    if (not view.get("session") or not view.get("profile")
            or view.get("signal_version") != "008.3"
            or view["truncated"] or view["pending_operations"]
            or view["expired"] or view["technical_gap"] or view["suspended"]
            or not 0 <= view["window_end"] - view["window_start"] <= 30.000000001):
        return False
    total = 0
    for key, group in view["groups"].items():
        source, _, operation = key.partition("/")
        channel = "limb" if source == "gesture" else source
        if (not operation or channel not in view["channels"]
                or source not in view["observed"]):
            return False
        n, f = group.get("attempts"), group.get("failures")
        if type(n) is not int or type(f) is not int or n < 5 or not 0 <= f <= n:
            return False
        total += n
    if total != view["opportunities"]:
        return False

    return True


def automatic_review(before, after):
    """Evaluate all groups before deciding. Rates are exact, including 1/5."""
    if before.get("critical") or after.get("critical"):
        return Verdict.CRITICAL
    if (not valid_reference(before) or not valid_reference(after)
            or not comparable(before, after)
            or after.get("since") != before["sequence"]):
        return Verdict.DISCARD

    if (before["profile"] != after["profile"]
            or before["observed"] != after["observed"]):
        return Verdict.DISCARD

    increase = deterioration = improvement = False
    threshold = Fraction(1, 5)
    for key, old in before["groups"].items():
        new = after["groups"][key]
        base = Fraction(old["failures"], old["attempts"])
        rate = Fraction(new["failures"], new["attempts"])
        delta = rate - base
        increase |= delta > 0
        improvement |= delta <= -threshold
        deterioration |= new["failures"] >= 2 and delta >= threshold and rate >= 2 * base
    if deterioration and not improvement:
        return Verdict.DETERIORATION
    return Verdict.DISCARD if increase else Verdict.ACCEPT


class SessionVetoes:
    """One engine/profile. At most 12 directions x 17 legal start values."""

    def __init__(self):
        self.session = None
        self.entries = {}

    def for_session(self, session):
        if self.session != session:
            self.entries.clear()
            self.session = session

    def reject(self, pending):
        action = Action(pending["action"])
        if action == Action.NO_CHANGE:
            return
        before = pending["before"]
        self.for_session(before["session"])
        group, key, _, _ = target(action)
        value = pending["previous"][group][key]
        # State bins can change just because time passes, activity stops or
        # the rejected action fails. They are evidence, not an unlock key.
        self.entries[action, value] = {
            "session": self.session, "profile": before["profile"],
            "action": action.value, "value": value, "state": pending["initial_state"],
            "modalities": before["observed"], "reason": "deterioration",
        }

    def restrict(self, session, allowed, settings, rejected):
        self.for_session(session)
        result = []
        for action in allowed:
            if action != Action.NO_CHANGE:
                group, key, _, _ = target(action)
                if (action, settings[group][key]) in self.entries:
                    rejected[action.value] = "session_veto"
                    continue
            result.append(action)
        return tuple(result)


class SafetyJournal:
    def __init__(self, profile_id):
        self.profile = str(profile_id) if profile_id else "unassigned"
        self.history = deque(maxlen=64)
        self.current = None
        self.enabled = True
        self.blocked = False
        self.last = "waiting"

    def record(self, status, reason, **details):
        self.last = status
        self.history.append(deepcopy({"status": status, "reason": reason,
                                      "profile": self.profile, **(self.current or {}), **details}))

    def snapshot(self):
        return deepcopy({"enabled": self.enabled, "blocked": self.blocked,
                         "profile": self.profile, "last": self.last,
                         "provisional": self.current, "history": list(self.history)})
