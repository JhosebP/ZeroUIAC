"""One complete generation per profile. Only the stopped engine writes to disk."""
from copy import deepcopy
from dataclasses import asdict

from infrastructure.persistence.json_repository import InvalidDocument, JsonRepository
from infrastructure.persistence.schema import number, object_data, version
from modules.adaptation.adaptive_parameters import AdaptiveParametersSnapshot
from modules.adaptation.adaptive_channel_weights import ChannelWeightsSnapshot
from modules.adaptation.q_learning_persistence import ACTIONS, validate_learning


def _validate_settings(data, snapshot, minimum, maximum, step):
    if object_data(data).keys() != snapshot.__annotations__.keys():
        raise InvalidDocument("Ajustes adaptativos incompletos.")
    for value in data.values():
        number(value, minimum=minimum, maximum=maximum)
        if value != round(minimum + round((value - minimum) / step) * step, 2):
            raise InvalidDocument("Paso adaptativo inválido.")


class ProfileLearning:
    def __init__(self, paths, profile_id, parameters, weights):
        self.profile_id = profile_id
        self.parameters = parameters
        self.weights = weights
        path = paths.profile_root(profile_id) / "adaptation" / "learning.json"
        self.store = JsonRepository(path, paths.root, self._validate)
        self._revision = None
        self._confirmed = None
        self._agent = None

    def _validate(self, data):
        version(data, 1)
        if (data.keys() != {"schema_version", "profile_id", "learning", "parameters", "weights"}
                or data["profile_id"] != str(self.profile_id)):
            raise InvalidDocument("Documento de aprendizaje incompleto o de otro perfil.")
        learning = object_data(data["learning"])
        if learning.keys() != {"schema_version", "q_table", "epsilon"}:
            raise InvalidDocument("Aprendizaje incompleto.")
        validate_learning(learning)
        number(learning["epsilon"], minimum=0.02, maximum=0.10)
        for row in learning["q_table"]:
            if row["values"].keys() != ACTIONS.keys():
                raise InvalidDocument("Fila Q incompleta.")
        p, w = self.parameters, self.weights
        _validate_settings(data["parameters"], AdaptiveParametersSnapshot, p.MIN_FACTOR, p.MAX_FACTOR, p.STEP)
        _validate_settings(data["weights"], ChannelWeightsSnapshot, w.MIN_WEIGHT, w.MAX_WEIGHT, w.STEP)
        return data

    def load(self, agent):
        data, revision = self.store.load()
        if (self._agent is not None or agent.get_q_table_snapshot()
                or agent.epsilon != 0.10 or agent.epsilon_min != 0.02):
            raise InvalidDocument("Se requiere un agente nuevo por ejecución.")
        self._agent = agent
        self._revision = revision
        if data is not None:
            learning = data["learning"]
            table = {
                tuple(row["state"]): {ACTIONS[k]: v for k, v in row["values"].items()}
                for row in learning["q_table"]
            }
            agent.restore_persistence_snapshot(table, learning["epsilon"])
            self.parameters.restore(AdaptiveParametersSnapshot(**data["parameters"]))
            self.weights.restore(ChannelWeightsSnapshot(**data["weights"]))
        self.confirm(agent)
        return data is not None

    def confirm(self, agent):
        # Called under the runtime lock after reward and decay, before the next action.
        self._require_agent(agent)
        table, epsilon = agent.get_persistence_snapshot()
        self._confirmed = {
            "schema_version": 1, "profile_id": str(self.profile_id),
            "learning": {
                "schema_version": 1, "epsilon": epsilon,
                "q_table": [{"state": list(state), "values": {a.value: v for a, v in row.items()}}
                            for state, row in table.items()],
            },
            "parameters": asdict(self.parameters.snapshot()),
            "weights": self.weights.snapshot().as_dict(),
        }

    @property
    def generation(self):
        # A token for the runtime transaction. Confirm replaces, never edits, this object.
        return deepcopy(self._confirmed)

    def restore_generation(self, generation):
        self._confirmed = generation
        self.parameters.restore(AdaptiveParametersSnapshot(**generation["parameters"]))
        self.weights.restore(ChannelWeightsSnapshot(**generation["weights"]))

    def _require_agent(self, agent):
        if agent is None or agent is not self._agent:
            raise InvalidDocument("El agente no corresponde a la ejecución activa.")

    def save(self, agent):
        self._require_agent(agent)
        self._revision = self.store.save(self._confirmed, expected=self._revision)
        return True
