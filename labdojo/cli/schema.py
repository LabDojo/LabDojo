"""Validation for the subset of JSON Schema used by the action log."""

import json
from math import isfinite
import re


TYPE_CHECKS = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: type(v) is int,
    "number": lambda v: type(v) in (int, float) and isfinite(v),
    "boolean": lambda v: type(v) is bool,
    "null": lambda v: v is None,
}


def schema_errors(value, schema, path="$"):
    """Validate the subset of JSON Schema 2020-12 used by this server's input schemas."""
    if "oneOf" in schema:
        branches = schema["oneOf"]
        results = [schema_errors(value, branch, path) for branch in branches]
        valid = [errors for errors in results if not errors]
        if len(valid) == 1:
            return []
        if len(valid) > 1:
            return [f"{path}: matches more than one allowed form"]
        # Report the branch selected by an action constant or a distinguishing key.
        for branch, errors in zip(branches, results, strict=True):
            action = branch.get("properties", {}).get("action", {}).get("const")
            if isinstance(value, dict) and action is not None and value.get("action") == action:
                return errors
        if isinstance(value, dict) and "action" in value:
            allowed = [b["properties"]["action"]["const"] for b in branches if "action" in b.get("properties", {})]
            if allowed:
                return [f"{path}.action: must be one of {allowed}"]
        return min(results, key=len)
    kind = schema.get("type")
    if kind and not TYPE_CHECKS[kind](value):
        return [f"{path}: expected {kind}"]
    errors = []
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: must equal {json.dumps(schema['const'])}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: must be one of {schema['enum']}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            errors.append(f"{path}: must not be empty")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: does not match {schema['pattern']}")
    if TYPE_CHECKS["number"](value):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: must be >= {schema['minimum']}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{path}: needs at least {schema['minItems']} item(s)")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: allows at most {schema['maxItems']} item(s)")
        if schema.get("uniqueItems") and len({json.dumps(v, sort_keys=True) for v in value}) != len(value):
            errors.append(f"{path}: items must be unique")
        if "items" in schema:
            for index, item in enumerate(value):
                errors += schema_errors(item, schema["items"], f"{path}[{index}]")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        errors += [f"{path}: missing required field '{key}'" for key in schema.get("required", []) if key not in value]
        if schema.get("additionalProperties") is False:
            errors += [f"{path}: unexpected field '{key}'" for key in value if key not in properties]
        for key, item in value.items():
            if key in properties:
                errors += schema_errors(item, properties[key], f"{path}.{key}")
    return errors
