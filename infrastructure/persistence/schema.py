import math

from infrastructure.persistence.json_repository import InvalidDocument, UnsupportedVersion


def object_data(value):
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise InvalidDocument("Expected a JSON object with string keys.")
    return value


def version(data, current, *, unversioned=False):
    object_data(data)
    if "schema_version" not in data and unversioned:
        return
    value = data.get("schema_version")
    if type(value) is not int or value != current:
        raise UnsupportedVersion("Missing or unsupported JSON schema version.")


def number(value, *, minimum=None, maximum=None):
    if type(value) not in (int, float):
        raise InvalidDocument("Expected a finite JSON number.")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise InvalidDocument("Expected a finite JSON number.")
    if (minimum is not None and value < minimum) or (
        maximum is not None and value > maximum
    ):
        raise InvalidDocument("JSON number is outside its domain.")
    return value


def nonnegative_int(value):
    if type(value) is not int or value < 0:
        raise InvalidDocument("Expected a non-negative integer.")
    return value
