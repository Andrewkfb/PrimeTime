"""Swift-compatible JSON. Expected strings were measured with Swift 6.3's JSONEncoder/JSONDecoder on macOS."""
from __future__ import annotations

import unittest
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import IntEnum, StrEnum

from primetime import swiftjson
from primetime.swiftjson import DecodeError, decode, encode, encode_bytes, json_field, loads, to_json_value


class Kind(StrEnum):
    movie = "movie"
    show = "show"


class Level(IntEnum):
    low = 1
    high = 2


@dataclass
class Inner:
    name: str
    count: int | None = None


@dataclass
class Outer:
    title: str
    ref_id: int = json_field("refID")
    inner: Inner | None = None
    tags: list[str] = field(default_factory=list)
    kind: Kind = Kind.movie
    score: float | None = None


@dataclass
class Custom:
    value: int

    def to_json(self):
        return {"custom": self.value}


@dataclass
class WithRequiredDefault:
    version: int = json_field(required=True, default=1)
    note: str | None = None


@dataclass
class Batch:
    itemIDs: list[int]
    edits: list[Inner]
    apply: bool | None = None


@dataclass
class Doubles:
    value: float


@dataclass
class Payload:
    data: bytes
    when: datetime | None = None
    hidden: str = json_field(omit=True, default="x")


class EncodingTests(unittest.TestCase):
    def test_doubles_match_swift(self):
        values = [1.0, 0.1, -0.0, 1e-7, 1e20, 1e21, 123456789.123, 2.5e-5, 1 / 3, 100.0, 1e16,
                  12345678901234567890.0, 5e-324]
        self.assertEqual(encode(values),
                         "[1,0.1,-0,1e-07,1e+20,1e+21,123456789.123,2.5e-05,0.3333333333333333,100,1e+16,"
                         "1.2345678901234567e+19,5e-324]")
        values = [2**53 - 1, 2**53, 9.1e15, 1e15, 0.0001, 0.00001, 1.5, 4.35, 1e-4, 123.0, 2e300, float(2**63 - 1)]
        self.assertEqual(encode(values),
                         "[9007199254740991,9007199254740992,9.1e+15,1000000000000000,0.0001,1e-05,1.5,4.35,0.0001,"
                         "123,2e+300,9.223372036854776e+18]")
        self.assertEqual(encode([float(2**53 - 1), float(2**53), -9.1e15, 9007199254740994.0]),
                         "[9007199254740991,9007199254740992,-9.1e+15,9.007199254740994e+15]")

    def test_non_finite_doubles_are_rejected(self):
        for value in (float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                encode([value])

    def test_strings_escape_like_swift(self):
        text = "a/b\x00\x01\x08\x0c\n\r\t\x1f\x7f  é😀\"\\"
        self.assertEqual(encode([text]), '["a\\/b\\u0000\\u0001\\b\\f\\n\\r\\t\\u001f\x7f  é😀\\"\\\\"]')
        self.assertEqual(encode_bytes(["é"]), '["é"]'.encode())

    def test_sorted_keys_use_code_point_order(self):
        self.assertEqual(encode({"b": 1, "a": 2, "B": 3, "_": 4, "aa": 5, "é": 6}, sorted_keys=True),
                         '{"B":3,"_":4,"a":2,"aa":5,"b":1,"é":6}')
        self.assertEqual(encode({"é": 1, "éx": 2, "z": 3, "Z": 4}, sorted_keys=True),
                         '{"Z":4,"e\u0301x":2,"z":3,"é":1}')
        self.assertEqual(encode({"b": {"d": 1, "c": 2}, "a": [{"z": 1, "y": 2}]}, sorted_keys=True),
                         '{"a":[{"y":2,"z":1}],"b":{"c":2,"d":1}}')

    def test_data_dates_and_enums(self):
        self.assertEqual(encode({"x": bytes([0, 1, 2, 250, 251, 252, 253, 254, 255])}), '{"x":"AAEC+vv8\\/f7\\/"}')
        when = datetime(2026, 12, 11, 5, 51, 57, 900000, tzinfo=timezone.utc)
        self.assertEqual(encode([when]), '["2026-12-11T05:51:57Z"]')
        self.assertEqual(encode([Kind.show, Level.high, {Kind.movie: 1}]), '["show",2,{"movie":1}]')

    def test_dataclasses_encode_in_field_order_without_nil(self):
        value = Outer(title="T", ref_id=3, inner=Inner(name="n"), tags=["a/b"], score=2.0)
        self.assertEqual(encode(value), '{"title":"T","refID":3,"inner":{"name":"n"},"tags":["a\\/b"],'
                                        '"kind":"movie","score":2}')
        self.assertEqual(to_json_value(value)["score"], 2.0)
        self.assertEqual(encode([Custom(5), {"k": None}, None]), '[{"custom":5},{"k":null},null]')
        self.assertEqual(encode(Payload(data=b"\x01")), '{"data":"AQ=="}')

    def test_ints_stay_ints_and_bools_stay_bools(self):
        self.assertEqual(encode([True, False, 0, -5, 2**63 - 1]), "[true,false,0,-5,9223372036854775807]")


class ParsingTests(unittest.TestCase):
    def test_loads_matches_json_decoder(self):
        self.assertEqual(loads(b'{"a":1,"a":2}'), {"a": 1})  # the first duplicate wins, as in Swift
        self.assertEqual(loads(' {"x":[1,2.5,"y",null,true]} '), {"x": [1, 2.5, "y", None, True]})
        self.assertEqual(loads(b'"x"'), "x")
        for invalid in (b"", b"{bad", b"[NaN]", b"[Infinity]", b"[1e400]", b'{"a":1} x', b"\xff"):
            with self.assertRaises(DecodeError) as caught:
                loads(invalid)
            self.assertEqual(str(caught.exception),
                             "The given data was not valid input: The given data was not valid JSON.")


class DecodingTests(unittest.TestCase):
    def message(self, cls, text):
        with self.assertRaises(DecodeError) as caught:
            decode(cls, loads(text))
        return str(caught.exception)

    def test_hummingbird_messages_match_the_swift_server(self):
        # Measured against POST /api/library/batch on the Swift server.
        self.assertEqual(self.message(Batch, '{"itemIDs":[1,"x"],"edits":[]}'),
                         "Type mismatch for `itemIDs.1` key, expected `Int` type.")
        self.assertEqual(self.message(Batch, '{"itemIDs":null,"edits":[]}'), "Value not found for `itemIDs` key.")
        self.assertEqual(self.message(Batch, '{"itemIDs":[1.5],"edits":[]}'),
                         "The given data was not valid input: The given data was not valid JSON.")
        self.assertEqual(self.message(Batch, '{"itemIDs":{},"edits":[]}'),
                         "Type mismatch for `itemIDs` key, expected `Array<Any>` type.")
        self.assertEqual(self.message(Batch, '{"itemIDs":[1],"edits":[{"name":3}]}'),
                         "Type mismatch for `edits.0.name` key, expected `String` type.")
        self.assertEqual(self.message(Batch, '{"itemIDs":[1],"edits":[{}]}'), "Coding key `name` not found.")
        self.assertEqual(self.message(Batch, "[1]"),
                         "Type mismatch for `` key, expected `Dictionary<String, Any>` type.")
        self.assertEqual(self.message(Batch, '{"itemIDs":[],"edits":[],"apply":1}'),
                         "Type mismatch for `apply` key, expected `Bool` type.")
        self.assertEqual(self.message(Batch, '{"itemIDs":[null],"edits":[]}'), "Value not found for `itemIDs.0` key.")
        self.assertEqual(self.message(Batch, '{"itemIDs":["1"],"edits":[]}'),
                         "Type mismatch for `itemIDs.0` key, expected `Int` type.")
        self.assertEqual(self.message(Batch, '{"itemIDs":[true],"edits":[]}'),
                         "Type mismatch for `itemIDs.0` key, expected `Int` type.")
        self.assertEqual(self.message(Batch, '{"itemIDs":[9223372036854775808],"edits":[]}'),
                         "The given data was not valid input: The given data was not valid JSON.")
        self.assertEqual(self.message(Batch, '{"itemIDs":[1],"edits":[5]}'),
                         "Type mismatch for `edits.0` key, expected `Dictionary<String, Any>` type.")
        self.assertEqual(self.message(Batch, '"x"'), "Type mismatch for `` key, expected `Dictionary<String, Any>` type.")
        self.assertEqual(self.message(Outer, '{"title":"t","refID":1,"kind":"zzz"}'),
                         "The given data was not valid input: Cannot initialize Kind from invalid String value zzz")

    def test_integral_numbers_decode_as_int_and_any_number_as_double(self):
        batch = decode(Batch, loads('{"itemIDs":[2.0,1e0,-0],"edits":[],"edits":5}'))
        self.assertEqual(batch.itemIDs, [2, 1, 0])
        self.assertTrue(all(type(i) is int for i in batch.itemIDs))
        self.assertEqual(batch.apply, None)
        self.assertEqual(decode(Doubles, loads('{"value":3}')).value, 3.0)
        self.assertIs(type(decode(Doubles, loads('{"value":3}')).value), float)
        self.assertEqual(self.message(Doubles, '{"value":"3"}'), "Type mismatch for `value` key, expected `Double` type.")
        self.assertEqual(self.message(Doubles, '{"value":true}'), "Type mismatch for `value` key, expected `Double` type.")

    def test_optional_renamed_nested_and_unknown_keys(self):
        value = decode(Outer, loads('{"title":"t","refID":4,"inner":{"name":"n","count":2},"extra":1,"score":null}'))
        self.assertEqual(value, Outer(title="t", ref_id=4, inner=Inner(name="n", count=2)))
        self.assertEqual(self.message(Outer, '{"title":"t"}'), "Coding key `refID` not found.")
        self.assertEqual(self.message(Outer, '{"title":"t","refID":1,"tags":null}'), "Value not found for `tags` key.")
        self.assertEqual(decode(list[Kind], ["show"]), [Kind.show])
        self.assertEqual(decode(dict[str, int], {"a": 1}), {"a": 1})
        self.assertEqual(decode(Level, 2), Level.high)

    def test_required_defaults_data_and_custom_decoders(self):
        self.assertEqual(self.message(WithRequiredDefault, "{}"), "Coding key `version` not found.")
        self.assertEqual(decode(WithRequiredDefault, {"version": 1}).version, 1)
        payload = decode(Payload, {"data": "AQ==", "when": "2026-12-11T05:51:57Z", "hidden": "ignored"})
        self.assertEqual((payload.data, payload.when.year, payload.hidden), (b"\x01", 2026, "x"))
        self.assertEqual(self.message(Payload, '{"data":"!!"}'),
                         "The given data was not valid input: Encountered Data is not valid Base64.")

        @dataclass
        class Wrapped:
            n: int

            @classmethod
            def from_json(cls, value):
                return cls(n=int(value["wrapped"]))
        self.assertEqual(decode(list[Wrapped], [{"wrapped": 3}]), [Wrapped(3)])

    def test_decode_error_path_and_kind(self):
        with self.assertRaises(DecodeError) as caught:
            decode(Batch, {"itemIDs": [1], "edits": [{"name": 1}]})
        self.assertEqual(caught.exception.kind, "typeMismatch")
        self.assertEqual(caught.exception.path, ["edits", 0, "name"])
        self.assertIsInstance(caught.exception, ValueError)
        self.assertEqual(swiftjson.DecodeError.data_corrupted().kind, "dataCorrupted")


if __name__ == "__main__":
    unittest.main()
