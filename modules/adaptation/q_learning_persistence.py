from pathlib import Path
from threading import RLock

from infrastructure.persistence.json_repository import InvalidDocument, JsonRepository
from infrastructure.persistence.schema import number, object_data, version
from infrastructure.persistence.storage_paths import StoragePaths
from modules.adaptation.adaptive_actions import AdaptiveAction
from modules.adaptation.adaptive_state import AdaptiveStateBuilder


SCHEMA_VERSION = 1
LEVELS = ("low", "medium", "high")
STATE_VALUES = (
    LEVELS, LEVELS, LEVELS,
    (*AdaptiveStateBuilder.SOURCE_KEYS, "mixed", "none"),
    ("short", "medium", "long"),
)
ACTIONS = {action.value: action for action in AdaptiveAction}


def validate_learning(data):
    version(data, SCHEMA_VERSION)
    if data.keys() - {"schema_version", "epsilon", "q_table"}:
        raise InvalidDocument("Unknown Q-learning field.")
    epsilon = data.get("epsilon")
    if epsilon is not None:
        number(epsilon, minimum=0, maximum=1)
    rows = data.get("q_table", [])
    if not isinstance(rows, list):
        raise InvalidDocument("Expected a Q-table array.")
    seen = set()
    for row in rows:
        object_data(row)
        if row.keys() - {"state", "values"}:
            raise InvalidDocument("Unknown Q-table row field.")
        state = row.get("state")
        if not isinstance(state, list) or len(state) != len(STATE_VALUES) or any(
            item not in allowed for item, allowed in zip(state, STATE_VALUES)
        ):
            raise InvalidDocument("Invalid Q-state dimensions or categories.")
        key = tuple(state)
        if key in seen:
            raise InvalidDocument("Duplicate Q-state.")
        seen.add(key)
        for action, value in object_data(row.get("values")).items():
            if action not in ACTIONS:
                raise InvalidDocument("Unknown Q-action.")
            number(value)
    return {"schema_version": SCHEMA_VERSION, "epsilon": epsilon, "q_table": rows}


class QLearningPersistence:
    SCHEMA_VERSION = SCHEMA_VERSION

    def __init__(self, file_path=None, *, storage_root=None):
        paths = StoragePaths(storage_root) if file_path is None or storage_root is not None else None
        self.file_path = Path(file_path) if file_path is not None else paths.learning
        self._store = JsonRepository(
            self.file_path, paths.root if paths else self.file_path.parent, validate_learning,
        )
        self._revision = None
        self._lock = RLock()

    def save(self, agent):
        if agent is None:
            raise ValueError("A Q-learning agent is required.")
        with self._lock:
            table, epsilon = agent.get_persistence_snapshot()
            data = {
                "schema_version": self.SCHEMA_VERSION,
                "epsilon": epsilon,
                "q_table": [
                    {"state": list(state), "values": {
                        action.value: value for action, value in values.items()
                    }}
                    for state, values in table.items()
                ],
            }
            self._revision = self._store.save(data, expected=self._revision)
        return True

    def load(self, agent):
        if agent is None:
            raise ValueError("A Q-learning agent is required.")
        with self._lock:
            data, revision = self._store.load()
            if data is not None:
                table = {
                    tuple(row["state"]): {
                        ACTIONS[action]: value for action, value in row["values"].items()
                    }
                    for row in data["q_table"]
                }
                agent.restore_persistence_snapshot(table, data["epsilon"])
            self._revision = revision
            return data is not None
