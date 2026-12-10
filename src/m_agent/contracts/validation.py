"""Runtime validation for the immutable protocol schemas."""

from __future__ import annotations

import json
import math
import types
from dataclasses import fields, is_dataclass
from datetime import datetime
from functools import lru_cache
from typing import Literal, Union, get_args, get_origin, get_type_hints

from .data import SchemaRef


def to_data(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: to_data(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, tuple):
        return [to_data(item) for item in value]
    if isinstance(value, dict):
        return {key: to_data(item) for key, item in value.items()}
    return value


def encode(value: object) -> bytes:
    return json.dumps(to_data(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


@lru_cache(maxsize=128)
def _hints(model: type) -> dict:
    return get_type_hints(model)


def validate(value: object, annotation: object, path: str = "value") -> None:
    origin, args = get_origin(annotation), get_args(annotation)
    if origin in (types.UnionType, Union):
        for alternative in args:
            try:
                validate(value, alternative, path)
                return
            except ValueError:
                pass
        raise ValueError(f"{path} has an invalid type or value")
    if origin is Literal:
        if not any(type(value) is type(item) and value == item for item in args):
            raise ValueError(f"{path} is not an allowed value")
    elif origin is tuple:
        if type(value) is not tuple or len(value) > 1024:
            raise ValueError(f"{path} must be a bounded tuple")
        if len(args) == 2 and args[1] is Ellipsis:
            for item in value:
                validate(item, args[0], path)
        else:
            if len(value) != len(args):
                raise ValueError(f"{path} has an invalid length")
            for item, expected in zip(value, args):
                validate(item, expected, path)
    elif annotation is type(None):
        if value is not None:
            raise ValueError(f"{path} must be null")
    elif annotation is datetime:
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise ValueError(f"{path} must be a timezone-aware datetime")
    elif annotation in (str, int, bool, float):
        if type(value) is not annotation:
            raise ValueError(f"{path} must be {annotation.__name__}")
        if annotation is str and len(value.encode("utf-8")) > 131072:
            raise ValueError(f"{path} is too large")
        if annotation is float and not math.isfinite(value):
            raise ValueError(f"{path} must be finite")
    elif isinstance(annotation, type) and is_dataclass(annotation):
        if type(value) is not annotation:
            raise ValueError(f"{path} must be {annotation.__name__}")
        if not annotation.__dataclass_params__.frozen:
            raise ValueError(f"{path} must use an immutable schema")
        for field in fields(annotation):
            validate(getattr(value, field.name), _hints(annotation)[field.name],
                     f"{path}.{field.name}")
    elif annotation is object:
        return  # Business arguments are validated against their declared schema.
    else:
        raise ValueError(f"Unsupported schema annotation: {annotation}")


def identifier(value: object, label: str = "identifier") -> None:
    if type(value) is not str or not value.strip() or len(value.encode("utf-8")) > 128:
        raise ValueError(f"{label} must contain 1..128 UTF-8 bytes")


def nonblank(value: str, max_bytes: int, label: str = "text") -> None:
    if not value.strip() or len(value.encode("utf-8")) > max_bytes:
        raise ValueError(f"{label} must be nonblank and at most {max_bytes} UTF-8 bytes")


class SchemaCatalog:
    """Maps declared schema references to explicit, frozen data classes."""

    def __init__(self) -> None:
        self._models: dict[SchemaRef, type] = {}

    def register(self, ref: SchemaRef, model: type) -> None:
        validate(ref, SchemaRef)
        identifier(ref.name, "schema name")
        if not isinstance(model, type) or not is_dataclass(model) or not model.__dataclass_params__.frozen:
            raise ValueError("Schemas must be frozen data classes")
        if ref in self._models:
            raise ValueError(f"Schema already registered: {ref.name}")
        _hints(model)
        self._models[ref] = model

    def resolve(self, ref: SchemaRef) -> type:
        try:
            return self._models[ref]
        except KeyError:
            raise ValueError(f"Unknown schema: {ref.name}@{ref.version}") from None

    def validate(self, ref: SchemaRef, value: object) -> None:
        validate(value, self.resolve(ref))


def builtin_schemas() -> SchemaCatalog:
    from . import data

    catalog = SchemaCatalog()
    for model in (data.UserTextInput, data.InputReceived, data.TimeArguments,
                  data.TimeValue, data.SpeechArguments, data.SpeechValue,
                  data.MemoryWriteArguments, data.MemoryWriteValue,
                  data.RetrievalArguments, data.RetrievalValue):
        catalog.register(SchemaRef(model.__name__), model)
    return catalog
