"""Human-curated annotation fields shared by API, portability and curation.

No prose splitting or business-fact inference happens here. An absent patch
field preserves its stored value; an explicit null clears that field only.
"""
from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field, field_validator

TABLE_FIELDS = ("business_description", "synonyms", "grain", "semantic_role",
                "business_domains", "extended_annotation")
COLUMN_FIELDS = ("business_description", "synonyms", "semantic_role", "unit",
                 "temporal_role", "value_semantics", "extended_annotation")


def string_list(value: Any) -> Any:
    if value is None:
        return None
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise ValueError("must be a list of nonblank strings")
    return value


def validate_value_semantics(value: Any) -> Any:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("value_semantics must be a JSON object")
    def check_json(obj):
        if isinstance(obj, dict):
            if any(not isinstance(k, str) for k in obj):
                raise ValueError("JSON object keys must be strings")
            for v in obj.values():
                check_json(v)
        elif isinstance(obj, list):
            for v in obj:
                check_json(v)
        elif obj is not None and type(obj) not in (str, int, float, bool):
            raise ValueError("only JSON values are allowed")
    check_json(value)
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("only finite JSON values are allowed") from exc
    for key in ("valid_values", "known_invalid_values"):
        if key in value and (not isinstance(value[key], list) or
                             any(isinstance(x, (list, dict)) for x in value[key])):
            raise ValueError(f"{key} must be a list of JSON scalars")
    for key, kind in (("sentinel_values", str), ("boolean_encoding", bool)):
        if key in value and (not isinstance(value[key], dict) or
                             any(type(v) is not kind for v in value[key].values())):
            raise ValueError(f"{key} must map strings to {kind.__name__} values")
    if "code_domain" in value and (not isinstance(value["code_domain"], str) or
                                    not value["code_domain"].strip()):
        raise ValueError("code_domain must be a nonblank string")
    return value


class CommonMetadata(BaseModel):
    business_description: str | None = None
    synonyms: list[str] | None = None
    semantic_role: str | None = Field(default=None, max_length=100)
    extended_annotation: str | None = None

    _synonyms_valid = field_validator("synonyms", mode="before")(string_list)

    @field_validator("semantic_role", mode="before", check_fields=False)
    @classmethod
    def role_valid(cls, value):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError("role must be a nonblank string or null")
        return value


class TableMetadata(CommonMetadata):
    grain: str | None = None
    business_domains: list[str] | None = None
    _domains_valid = field_validator("business_domains", mode="before")(string_list)


class ColumnMetadata(CommonMetadata):
    unit: str | None = Field(default=None, max_length=255)
    temporal_role: str | None = Field(default=None, max_length=100)
    value_semantics: dict[str, Any] | None = None
    _semantics_valid = field_validator("value_semantics", mode="before")(validate_value_semantics)
    _temporal_valid = field_validator("temporal_role", mode="before")(CommonMetadata.role_valid.__func__)


def metadata_values(row, fields) -> dict:
    return {name: getattr(row, name, None) if row is not None else None for name in fields}


def metadata_patch(payload, fields) -> dict:
    return {name: getattr(payload, name) for name in fields if name in payload.model_fields_set}


def has_metadata(row, fields) -> bool:
    return any(bool(v) for v in metadata_values(row, fields).values())


def apply_metadata(row, payload, fields, *, merge=False) -> bool:
    changed = False
    for name, value in metadata_patch(payload, fields).items():
        # Portable merge never destroys human metadata with an empty value.
        if merge and not value:
            continue
        if getattr(row, name, None) != value:
            setattr(row, name, value)
            changed = True
    return changed
