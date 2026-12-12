"""Swift-compatible JSON (Python-only module).

Encodes like Foundation's `JSONEncoder` as Hummingbird and PrimeTime configure it, and decodes like `JSONDecoder`
with synthesized `Codable`, so API responses, backups, `credentials.json` and anything hashed stay byte-compatible
with the Swift server.

Encoding (`encode`, `encode_bytes`):

- compact separators, non-ASCII written raw, `/` escaped as `\\/`, control characters as `\\b \\f \\n \\r \\t` or
  lowercase `\\u00xx` (U+007F, U+2028 and U+2029 stay raw);
- doubles exactly like Swift: integral values up to 2**53 print as integers (`-0.0` as `-0`), larger integral values
  below 1e16 in exponent form (`9.1e+15`), everything else as Python's shortest `repr` (`1e-05`, `1e+16`);
- `sorted_keys=True` is `.sortedKeys` (Unicode code point order);
- `bytes` as standard base64 (Swift `Data`), `datetime` as ISO 8601 (`2026-12-11T05:51:57Z`, UTC, whole seconds),
  enums as their value, dataclasses via `to_json_value`.

Dataclasses play the role of `Codable` structs:

- `to_json_value(obj)` gives fields in declaration order and omits `None` (synthesized `encodeIfPresent`). A field
  is renamed with `json_field("swiftName")` (or `field(metadata={"json": "swiftName"})`) and left out entirely with
  `json_field(omit=True)`. An object with a `to_json()` method is encoded from what that returns.
- `decode(cls, value)` builds `cls` from parsed JSON. Fields without a default are required, `X | None` fields may be
  missing or null, unknown keys are ignored, primitives are type-checked the way `JSONDecoder` checks them (an
  integral number decodes as `int`, `1.5` does not; any number decodes as `float`; `bool` is never a number).
  A field with a Python default that Swift nevertheless requires (Swift `var formatVersion = 1`) is declared with
  `json_field(required=True, default=...)`. A class with a `from_json(value)` classmethod decodes through it.
- `loads(data)` parses like `JSONDecoder`: NaN/Infinity and out-of-range numbers are rejected and the first of
  duplicate keys wins. Every failure is a `DecodeError` whose `str()` is Hummingbird's 400 message.
"""
from __future__ import annotations

import base64
import binascii
import dataclasses
import functools
import json
import math
import re
import types
import typing
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from primetime.util import iso8601_datetime

__all__ = [
    "DecodeError",
    "decode",
    "encode",
    "encode_bytes",
    "json_field",
    "loads",
    "to_json_value",
]

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
_TWO_53 = float(2**53)
_INVALID_JSON = "The given data was not valid JSON."


# MARK: Errors


class DecodeError(ValueError):
    """A Swift `DecodingError`. `kind` is `dataCorrupted`, `keyNotFound`, `valueNotFound` or `typeMismatch`;
    `path` holds the coding path (keys and array indexes). `str(error)` is the message Hummingbird's
    `Request.decode` puts in its 400 response."""

    def __init__(self, kind: str, *, path: list[str | int] | None = None, key: str | None = None,
                 expected: str | None = None, debug: str | None = None):
        super().__init__(kind)
        self.kind = kind
        self.path: list[str | int] = path if path is not None else []
        self.key = key
        self.expected = expected
        self.debug = debug

    @classmethod
    def data_corrupted(cls, debug: str = _INVALID_JSON) -> DecodeError:
        return cls("dataCorrupted", debug=debug)

    @classmethod
    def key_not_found(cls, key: str) -> DecodeError:
        return cls("keyNotFound", key=key)

    @classmethod
    def value_not_found(cls) -> DecodeError:
        return cls("valueNotFound")

    @classmethod
    def type_mismatch(cls, expected: str) -> DecodeError:
        return cls("typeMismatch", expected=expected)

    @property
    def coding_path(self) -> str:
        return ".".join(str(part) for part in self.path)

    def __str__(self) -> str:
        if self.kind == "dataCorrupted":
            return f"The given data was not valid input: {self.debug}"
        if self.kind == "keyNotFound":
            return f"Coding key `{self.key}` not found."
        if self.kind == "valueNotFound":
            return f"Value not found for `{self.coding_path}` key."
        return f"Type mismatch for `{self.coding_path}` key, expected `{self.expected}` type."


def json_field(key: str | None = None, *, required: bool = False, omit: bool = False, **kwargs: Any) -> Any:
    """`dataclasses.field` with Swift coding options: `key` renames the JSON key, `required` makes a field with a
    Python default still required when decoding, `omit` leaves the field out of JSON entirely."""
    metadata = dict(kwargs.pop("metadata", None) or {})
    if key is not None:
        metadata["json"] = key
    if required:
        metadata["json_required"] = True
    if omit:
        metadata["json_omit"] = True
    return dataclasses.field(metadata=metadata, **kwargs)


# MARK: Encoding

# Floats that Python's encoder would print differently from Swift are replaced by marker strings, which are then
# swapped for the Swift spelling. The marker holds a per-process random token, so no real string can collide.
_TOKEN = uuid.uuid4().hex
_MARKER = re.compile(r'"\\u0000swiftjson-' + _TOKEN + r'-(\d+)\\u0000"')

_plain_encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False, check_circular=False)
_sorted_encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False, check_circular=False,
                                   sort_keys=True)


def encode(value: Any, *, sorted_keys: bool = False) -> str:
    """Swift `JSONEncoder` output (Hummingbird's encoder, with `.sortedKeys` when asked) as text."""
    raws: list[str] = []
    tree = _prepare(value, raws)
    text = (_sorted_encoder if sorted_keys else _plain_encoder).encode(tree)
    if raws:
        text = _MARKER.sub(lambda match: raws[int(match.group(1))], text)
    # `/` only occurs inside strings in JSON text, so escaping it afterwards is safe.
    return text.replace("/", "\\/")


def encode_bytes(value: Any, *, sorted_keys: bool = False) -> bytes:
    """`encode` as UTF-8 bytes (Swift `Data`)."""
    return encode(value, sorted_keys=sorted_keys).encode("utf-8")


def to_json_value(obj: Any) -> Any:
    """The plain JSON tree (dicts, lists, str, int, float, bool, None) that `obj` encodes as."""
    return _prepare(obj, None)


def _swift_double(value: float, raws: list[str]) -> Any:
    if not math.isfinite(value):
        raise ValueError("Unable to encode a non-finite Double as JSON.")
    if value.is_integer():
        magnitude = abs(value)
        if magnitude <= _TWO_53:
            if value == 0 and math.copysign(1.0, value) < 0:
                return _raw("-0", raws)
            return int(value)
        if magnitude < 1e16:
            # Python prints these positionally; Swift uses the shortest digits in exponent form.
            digits = repr(magnitude).split(".")[0]
            significant = digits.rstrip("0")
            mantissa = significant[0] + ("." + significant[1:] if len(significant) > 1 else "")
            sign = "-" if value < 0 else ""
            return _raw(f"{sign}{mantissa}e+{len(digits) - 1:02d}", raws)
    return value


def _raw(text: str, raws: list[str]) -> str:
    raws.append(text)
    return f"\x00swiftjson-{_TOKEN}-{len(raws) - 1}\x00"


def _prepare(obj: Any, raws: list[str] | None) -> Any:
    kind = type(obj)
    if kind is str or kind is int or kind is bool or obj is None:
        return obj
    if kind is float:
        return obj if raws is None else _swift_double(obj, raws)
    if kind is dict:
        return {_key(key): _prepare(item, raws) for key, item in obj.items()}
    if kind is list or kind is tuple:
        return [_prepare(item, raws) for item in obj]
    return _prepare_other(obj, raws)


def _key(key: Any) -> str:
    if type(key) is str:
        return key
    if isinstance(key, Enum):
        return str(key.value)
    if isinstance(key, str):
        return str.__str__(key)
    if isinstance(key, int) and not isinstance(key, bool):
        return str(int(key))
    raise TypeError(f"Cannot encode a {type(key).__name__} dictionary key as JSON.")


_FIELD_CACHE: dict[type, list[tuple[str, str]]] = {}


def _encoded_fields(cls: type) -> list[tuple[str, str]]:
    fields = _FIELD_CACHE.get(cls)
    if fields is None:
        fields = [(f.name, f.metadata.get("json", f.name)) for f in dataclasses.fields(cls)
                  if not f.metadata.get("json_omit")]
        _FIELD_CACHE[cls] = fields
    return fields


#: How each type outside the fast path of `_prepare` encodes, decided once per type by `_plan`: `_TO_JSON`,
#: `_DATETIME`, a dataclass's `_encoded_fields`, or `_GENERIC` (the checks in `_prepare_generic`).
_PLANS: dict[type, Any] = {}
_TO_JSON = object()
_DATETIME = object()
_GENERIC = object()


def _plan(kind: type) -> Any:
    if isinstance(kind, type) and issubclass(kind, type):
        plan = _GENERIC  # The object is itself a class.
    elif callable(getattr(kind, "to_json", None)):
        plan = _TO_JSON
    elif kind is datetime:
        plan = _DATETIME
    elif dataclasses.is_dataclass(kind) and not issubclass(kind, (Enum, bool, str, int, float)):
        plan = _dataclass_encoder(kind)
    else:
        plan = _GENERIC
    _PLANS[kind] = plan
    return plan


def _prepare_other(obj: Any, raws: list[str] | None) -> Any:
    kind = type(obj)
    plan = _PLANS.get(kind)
    if plan is None:
        plan = _plan(kind)
    if plan is _GENERIC:
        return _prepare_generic(obj, raws)
    if plan is _TO_JSON:
        to_json = getattr(obj, "to_json", None)
        if to_json is not None and callable(to_json):
            return _prepare(to_json(), raws)
        return _prepare_generic(obj, raws)
    if plan is _DATETIME:
        return _iso8601(obj)
    return plan(obj, raws)


def _dataclass_encoder(cls: type) -> Callable[[Any, list[str] | None], dict[str, Any]]:
    """A function that encodes `cls` instances like the dataclass branch of `_prepare_generic` (fields in declaration
    order, `None` omitted), generated once per class so encoding many instances skips the per-field loop."""
    lines = ["def encode(obj, raws):", "    result = {}"]
    for name, key in _encoded_fields(cls):
        lines += [f"    value = obj.{name}",
                  "    if value is not None:",
                  "        kind = type(value)",
                  f"        result[{key!r}] = value if kind is str or kind is int or kind is bool "
                  "else _prepare(value, raws)"]
    lines.append("    return result")
    namespace: dict[str, Any] = {"_prepare": _prepare}
    exec("\n".join(lines), namespace)  # noqa: S102 - field names come from the dataclass definition
    return namespace["encode"]


@functools.lru_cache(maxsize=8192)
def _iso8601(value: datetime) -> str:
    """`iso8601_datetime`, cached: guide responses repeat the same start and end dates many times."""
    return iso8601_datetime(value)


def _prepare_generic(obj: Any, raws: list[str] | None) -> Any:
    to_json = getattr(obj, "to_json", None)
    if to_json is not None and callable(to_json) and not isinstance(obj, type):
        return _prepare(to_json(), raws)
    if isinstance(obj, Enum):
        return _prepare(obj.value, raws)
    if isinstance(obj, bool):
        return bool(obj)
    if isinstance(obj, str):
        return str.__str__(obj)
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return float(obj) if raws is None else _swift_double(float(obj), raws)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        result = {}
        for name, key in _encoded_fields(type(obj)):
            value = getattr(obj, name)
            if value is not None:
                result[key] = _prepare(value, raws)
        return result
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(obj)).decode("ascii")
    if isinstance(obj, datetime):
        return iso8601_datetime(obj)
    if isinstance(obj, Mapping):
        return {_key(key): _prepare(item, raws) for key, item in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_prepare(item, raws) for item in obj]
    raise TypeError(f"Cannot encode {type(obj).__name__} as JSON.")


# MARK: Parsing


def _first_wins(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key not in result:
            result[key] = value
    return result


def _reject_constant(name: str) -> Any:
    raise ValueError(name)


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(text)
    return value


_parser = json.JSONDecoder(object_pairs_hook=_first_wins, parse_constant=_reject_constant, parse_float=_finite_float)


def loads(data: bytes | bytearray | memoryview | str) -> Any:
    """Parse JSON the way `JSONDecoder` reads it, raising `DecodeError` (dataCorrupted) for invalid input.
    Large integers parse as Python ints; `decode` rejects those outside Int64 like Swift does."""
    try:
        if isinstance(data, (bytes, bytearray, memoryview)):
            raw = bytes(data)
            data = raw.decode(json.detect_encoding(raw))
        return _parser.decode(data)
    except (ValueError, UnicodeDecodeError, RecursionError, LookupError):
        raise DecodeError.data_corrupted() from None


# MARK: Decoding

_Decoder = typing.Callable[[Any], Any]
_DECODERS: dict[Any, _Decoder] = {}


def decode(cls: Any, value: Any) -> Any:
    """Build `cls` (a dataclass, enum, primitive or `list[...]`/`dict[str, ...]`/`X | None` of those) from a parsed
    JSON value, like synthesized `Decodable`. Raises `DecodeError`."""
    return _decoder(cls)(value)


def _decoder(tp: Any) -> _Decoder:
    try:
        return _DECODERS[tp]
    except (KeyError, TypeError):
        pass
    result = _build_decoder(tp)
    try:
        _DECODERS[tp] = result
    except TypeError:
        pass
    return result


def _decode_str(value: Any) -> str:
    if type(value) is str:
        return value
    if value is None:
        raise DecodeError.value_not_found()
    raise DecodeError.type_mismatch("String")


def _decode_int(value: Any) -> int:
    kind = type(value)
    if kind is int:
        if _INT64_MIN <= value <= _INT64_MAX:
            return value
        raise DecodeError.data_corrupted()
    if kind is float:
        if value.is_integer() and _INT64_MIN <= value < 2.0**63:
            return int(value)
        raise DecodeError.data_corrupted()
    if value is None:
        raise DecodeError.value_not_found()
    raise DecodeError.type_mismatch("Int")


def _decode_float(value: Any) -> float:
    kind = type(value)
    if kind is float:
        return value
    if kind is int:
        return float(value)
    if value is None:
        raise DecodeError.value_not_found()
    raise DecodeError.type_mismatch("Double")


def _decode_bool(value: Any) -> bool:
    if value is True or value is False:
        return value
    if value is None:
        raise DecodeError.value_not_found()
    raise DecodeError.type_mismatch("Bool")


def _decode_bytes(value: Any) -> bytes:
    text = _decode_str(value)
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise DecodeError.data_corrupted("Encountered Data is not valid Base64.") from None


def _decode_datetime(value: Any) -> datetime:
    text = _decode_str(value)
    try:
        if not text.endswith("Z") or "T" not in text:
            raise ValueError(text)
        parsed = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise DecodeError.data_corrupted("Expected date string to be ISO8601-formatted.") from None
    return parsed.replace(tzinfo=timezone.utc)


def _decode_any(value: Any) -> Any:
    return value


def _build_decoder(tp: Any) -> _Decoder:
    if tp is Any or tp is object:
        return _decode_any
    if tp is str:
        return _decode_str
    if tp is bool:
        return _decode_bool
    if tp is int:
        return _decode_int
    if tp is float:
        return _decode_float
    if tp is bytes:
        return _decode_bytes
    if tp is datetime:
        return _decode_datetime
    origin = typing.get_origin(tp)
    if origin is typing.Union or origin is types.UnionType:
        args = [arg for arg in typing.get_args(tp) if arg is not type(None)]
        inner = _decoder(args[0]) if len(args) == 1 else _union_decoder(args)
        if len(args) == len(typing.get_args(tp)):
            return inner

        def optional(value: Any) -> Any:
            return None if value is None else inner(value)
        return optional
    if origin is list:
        (element,) = typing.get_args(tp) or (Any,)
        return _list_decoder(_decoder(element))
    if origin is dict:
        args = typing.get_args(tp) or (str, Any)
        return _dict_decoder(_decoder(args[1]))
    if tp is list:
        return _list_decoder(_decode_any)
    if tp is dict:
        return _dict_decoder(_decode_any)
    if isinstance(tp, type):
        from_json = getattr(tp, "from_json", None)
        if from_json is not None and callable(from_json):
            return from_json
        if issubclass(tp, Enum):
            return _enum_decoder(tp)
        if dataclasses.is_dataclass(tp):
            return _dataclass_decoder(tp)
    raise TypeError(f"swiftjson cannot decode {tp!r}")


def _union_decoder(options: list[Any]) -> _Decoder:
    decoders = [_decoder(option) for option in options]

    def union(value: Any) -> Any:
        error: DecodeError | None = None
        for decoder in decoders:
            try:
                return decoder(value)
            except DecodeError as failure:
                error = error or failure
        assert error is not None
        raise error
    return union


def _list_decoder(element: _Decoder) -> _Decoder:
    def decode_list(value: Any) -> list[Any]:
        if type(value) is not list:
            if value is None:
                raise DecodeError.value_not_found()
            raise DecodeError.type_mismatch("Array<Any>")
        result = []
        for index, item in enumerate(value):
            try:
                result.append(element(item))
            except DecodeError as error:
                error.path.insert(0, index)
                raise
        return result
    return decode_list


def _dict_decoder(element: _Decoder) -> _Decoder:
    def decode_dict(value: Any) -> dict[str, Any]:
        if type(value) is not dict:
            if value is None:
                raise DecodeError.value_not_found()
            raise DecodeError.type_mismatch("Dictionary<String, Any>")
        result = {}
        for key, item in value.items():
            try:
                result[key] = element(item)
            except DecodeError as error:
                error.path.insert(0, key)
                raise
        return result
    return decode_dict


def _enum_decoder(cls: type[Enum]) -> _Decoder:
    values = [member.value for member in cls]
    raw_type = int if values and all(type(v) is int for v in values) else str
    raw = _decode_int if raw_type is int else _decode_str
    type_name = "Int" if raw_type is int else "String"

    def decode_enum(value: Any) -> Enum:
        primitive = raw(value)
        try:
            return cls(primitive)
        except ValueError:
            raise DecodeError.data_corrupted(
                f"Cannot initialize {cls.__name__} from invalid {type_name} value {primitive}") from None
    return decode_enum


def _dataclass_decoder(cls: type) -> _Decoder:
    hints = typing.get_type_hints(cls)
    specs = []
    for f in dataclasses.fields(cls):
        if not f.init or f.metadata.get("json_omit"):
            continue
        hint = hints.get(f.name, Any)
        args = typing.get_args(hint)
        optional = (typing.get_origin(hint) in (typing.Union, types.UnionType)) and type(None) in args
        has_default = f.default is not dataclasses.MISSING or f.default_factory is not dataclasses.MISSING
        required = bool(f.metadata.get("json_required")) or (not has_default and not optional)
        specs.append((f.name, f.metadata.get("json", f.name), hint, optional, has_default, required))
    # Field decoders are resolved on first use, so classes may refer to each other.
    resolved: list[tuple[str, str, _Decoder, bool, bool, bool]] = []

    def decode_dataclass(value: Any) -> Any:
        if not resolved:
            resolved.extend((name, key, _decoder(hint), optional, has_default, required)
                            for name, key, hint, optional, has_default, required in specs)
        if type(value) is not dict:
            if value is None:
                raise DecodeError.value_not_found()
            raise DecodeError.type_mismatch("Dictionary<String, Any>")
        arguments = {}
        for name, key, decoder, optional, has_default, required in resolved:
            if key not in value:
                if required:
                    raise DecodeError.key_not_found(key)
                if not has_default:
                    arguments[name] = None
                continue
            item = value[key]
            if item is None and optional:
                arguments[name] = None
                continue
            try:
                arguments[name] = decoder(item)
            except DecodeError as error:
                error.path.insert(0, key)
                raise
        return cls(**arguments)
    return decode_dataclass
