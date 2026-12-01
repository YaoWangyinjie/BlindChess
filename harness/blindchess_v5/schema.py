"""Strict validator for the small JSON Schema subset emitted by v5.

Unknown validation keywords raise instead of silently accepting unsupported
constraints. This avoids an uninstalled optional SDK dependency in the judge.
"""
import re


def valid(value, schema):
    supported = {"type", "enum", "anyOf", "properties", "required", "additionalProperties",
                 "items", "minimum", "maximum", "minItems", "maxItems", "pattern", "description", "title"}
    unknown = set(schema) - supported
    if unknown:
        raise ValueError("Unsupported schema keywords: " + str(sorted(unknown)))
    if "anyOf" in schema:
        return any(valid(value, choice) for choice in schema["anyOf"])
    kind = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "null": type(None)}
    if kind is not None and (kind not in types or type(value) is not types[kind]):
        return False
    if "enum" in schema and not any(type(value) is type(v) and value == v for v in schema["enum"]):
        return False
    if kind == "object":
        props = schema.get("properties", {})
        if not set(schema.get("required", [])) <= set(value):
            return False
        if schema.get("additionalProperties") is False and set(value) - set(props):
            return False
        return all(valid(v, props[k]) for k, v in value.items() if k in props)
    if kind == "array":
        return (schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", float("inf"))
                and all(valid(v, schema.get("items", {})) for v in value))
    if kind == "integer":
        return schema.get("minimum", -float("inf")) <= value <= schema.get("maximum", float("inf"))
    if kind == "string" and "pattern" in schema:
        return re.search(schema["pattern"], value) is not None
    return True
