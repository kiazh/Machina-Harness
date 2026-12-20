"""Strict JSON Schema subset validation for Context OS tool arguments.

Supports the keywords used by the tool catalog (type incl. type lists,
properties, required, additionalProperties, enum, numeric/string/array/object
bounds, pattern, items). Unknown keywords are rejected while building schemas
so a schema bug fails at import time instead of silently validating permissively.
"""

from __future__ import annotations

import math
import re
from typing import Any

__all__ = ["SchemaError", "ValidationError", "validate_arguments", "validate_value"]

_SUPPORTED_KEYWORDS = frozenset(
    {
        "type",
        "description",
        "title",
        "properties",
        "required",
        "additionalProperties",
        "enum",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "pattern",
        "minItems",
        "maxItems",
        "items",
        "maxProperties",
        "default",
    }
)
_TYPES = frozenset({"object", "array", "string", "integer", "number", "boolean", "null"})


class SchemaError(RuntimeError):
    """The tool schema itself is invalid (developer error)."""


class ValidationError(ValueError):
    """Arguments failed schema validation."""

    def __init__(self, message: str, *, field: str = "") -> None:
        super().__init__(message)
        self.field = field


def _check_schema(schema: Any, path: str) -> None:
    if not isinstance(schema, dict):
        raise SchemaError(f"schema at {path} must be a mapping")
    unknown = set(schema) - _SUPPORTED_KEYWORDS
    if unknown:
        raise SchemaError(f"schema at {path} has unsupported keywords: {sorted(unknown)}")
    schema_type = schema.get("type")
    if isinstance(schema_type, str):
        if schema_type not in _TYPES:
            raise SchemaError(f"schema at {path} has unknown type {schema_type!r}")
    elif isinstance(schema_type, list):
        if not schema_type or any(t not in _TYPES for t in schema_type):
            raise SchemaError(f"schema at {path} has invalid type list")
    elif schema_type is not None:
        raise SchemaError(f"schema at {path} type must be string or list")
    if "pattern" in schema:
        try:
            re.compile(schema["pattern"])
        except re.error as error:
            raise SchemaError(f"schema at {path} has invalid pattern: {error}") from None
    if "properties" in schema:
        if not isinstance(schema["properties"], dict):
            raise SchemaError(f"schema at {path} properties must be a mapping")
        for key, sub in schema["properties"].items():
            _check_schema(sub, f"{path}.properties.{key}")
    if "items" in schema:
        _check_schema(schema["items"], f"{path}.items")
    required = schema.get("required")
    if required is not None:
        if not isinstance(required, list) or any(not isinstance(item, str) for item in required):
            raise SchemaError(f"schema at {path} required must be a string list")
        props = schema.get("properties", {})
        for name in required:
            if name not in props:
                raise SchemaError(f"schema at {path} requires undeclared property {name!r}")
    enum = schema.get("enum")
    if enum is not None and (not isinstance(enum, list) or not enum):
        raise SchemaError(f"schema at {path} enum must be a non-empty list")


def _describe_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and not (isinstance(value, float) and (math.isnan(value) or math.isinf(value)))
        )
    if expected == "null":
        return value is None
    return False


def validate_value(value: Any, schema: dict[str, Any], *, path: str = "") -> Any:
    """Validate *value* against *schema*; return the value unchanged or raise ValidationError."""
    _check_schema(schema, path or "$")
    label = path or "arguments"
    schema_type = schema.get("type")
    if schema_type is not None:
        allowed = [schema_type] if isinstance(schema_type, str) else list(schema_type)
        if not any(_matches_type(value, item) for item in allowed):
            expected = "|".join(allowed)
            raise ValidationError(f"{label} must be of type {expected}", field=label)
    if "enum" in schema and value not in schema["enum"]:
        allowed_text = ", ".join(repr(item) for item in schema["enum"])
        raise ValidationError(f"{label} must be one of: {allowed_text}", field=label)
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise ValidationError(
                f"{label} must be at least {schema['minLength']} characters", field=label
            )
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise ValidationError(
                f"{label} must be at most {schema['maxLength']} characters", field=label
            )
        if "pattern" in schema:
            pattern = schema["pattern"]
            if pattern.startswith("^") and pattern.endswith("$"):
                matched = re.fullmatch(pattern[1:-1], value) is not None
            else:
                matched = re.search(pattern, value) is not None
            if not matched:
                raise ValidationError(f"{label} does not match the required format", field=label)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ValidationError(f"{label} must be >= {schema['minimum']}", field=label)
        if "maximum" in schema and value > schema["maximum"]:
            raise ValidationError(f"{label} must be <= {schema['maximum']}", field=label)
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise ValidationError(
                f"{label} must have at least {schema['minItems']} items", field=label
            )
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ValidationError(
                f"{label} must have at most {schema['maxItems']} items", field=label
            )
        if "items" in schema:
            for index, item in enumerate(value):
                validate_value(item, schema["items"], path=f"{label}[{index}]")
    if isinstance(value, dict):
        if "maxProperties" in schema and len(value) > schema["maxProperties"]:
            raise ValidationError(
                f"{label} must have at most {schema['maxProperties']} keys", field=label
            )
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        for name in required:
            if name not in value:
                raise ValidationError(
                    f"missing required field: {name}", field=f"{path}.{name}" if path else name
                )
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            child_path = f"{path}.{key}" if path else key
            if key in properties:
                validate_value(item, properties[key], path=child_path)
            elif additional is False:
                raise ValidationError(f"unknown field: {key}", field=child_path)
            elif isinstance(additional, dict):
                validate_value(item, additional, path=child_path)
    return value


def validate_arguments(schema: dict[str, Any], arguments: Any) -> dict[str, Any]:
    """Validate tool call arguments as an object and return them."""
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ValidationError("arguments must be an object", field="arguments")
    validate_value(arguments, schema, path="")
    return arguments
