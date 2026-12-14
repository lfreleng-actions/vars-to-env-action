# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz JSON round trips and the JavaScript string, key and number helpers."""

from __future__ import annotations

import json
import math
import re
import struct
import sys
import tempfile
from pathlib import Path
from typing import TypeAlias, cast

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vars_to_env.javascript import (  # noqa: E402
    js_keys,
    js_number,
    js_quote,
    js_stringify,
    js_trim,
    json_parse,
)

JS_WHITESPACE = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
    "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)

JsonValue: TypeAlias = (
    None | bool | float | str | list["JsonValue"] | dict[str, "JsonValue"]
)
NUMBER_TEXT = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?(e[+-][0-9]+)?")
MAX_ARRAY_INDEX = 2**32 - 2
SEEDS = (
    b"{}",
    b'{"b":[1e21,-0,null,true,"\\ud800"],"2":1,"1":2}',
    b"NaN",
    b"1" * 5000,
    b"[" * 240 + b"0" + b"]" * 240,
    b'{"a":' * 400 + b"0" + b"}" * 400,
    b"1.0\x00-0.0",
    b"\xff",
    b"\xfe",
    b"\xfd",
    b'["\\ud800\xfe"]',
)


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not valid JSON")


def _normalise_surrogate_pairs(text: str) -> str:
    """Compare equivalent UTF-16 surrogate pairs as the same Unicode scalar."""
    result: list[str] = []
    index = 0
    while index < len(text):
        first = ord(text[index])
        if (
            0xD800 <= first <= 0xDBFF
            and index + 1 < len(text)
            and 0xDC00 <= ord(text[index + 1]) <= 0xDFFF
        ):
            second = ord(text[index + 1])
            result.append(chr(0x10000 + ((first - 0xD800) << 10) + second - 0xDC00))
            index += 2
        else:
            result.append(text[index])
            index += 1
    return "".join(result)


def _strict_json(text: str) -> JsonValue:
    """Decode JSON with JavaScript's rejection of Python's extra constants."""
    return cast(
        JsonValue, json.loads(text, parse_int=float, parse_constant=_reject_constant)
    )


def _same_json(left: JsonValue, right: JsonValue) -> bool:
    """Compare nested JSON values without Python's bool/int equality shortcut."""
    pending: list[tuple[JsonValue, JsonValue]] = [(left, right)]
    while pending:
        first, second = pending.pop()
        if type(first) is float and not math.isfinite(first):
            if second is not None:
                return False
        elif type(first) is not type(second):
            return False
        elif isinstance(first, list) and isinstance(second, list):
            if type(first) is not list or type(second) is not list:
                return False
            if len(first) != len(second):
                return False
            pending.extend(zip(first, second, strict=True))
        elif isinstance(first, dict) and isinstance(second, dict):
            if type(first) is not dict or type(second) is not dict:
                return False
            first_items = {
                _normalise_surrogate_pairs(key): item for key, item in first.items()
            }
            second_items = {
                _normalise_surrogate_pairs(key): item for key, item in second.items()
            }
            if first_items.keys() != second_items.keys():
                return False
            pending.extend((first_items[key], second_items[key]) for key in first_items)
        elif isinstance(first, str) and isinstance(second, str):
            if _normalise_surrogate_pairs(first) != _normalise_surrogate_pairs(second):
                return False
        elif first != second:
            return False
    return True


def _same_parsed_json(left: JsonValue, right: JsonValue) -> bool:
    """Compare parsed JSON values, keeping JSON types and surrogate text exact."""
    pending: list[tuple[JsonValue, JsonValue]] = [(left, right)]
    while pending:
        first, second = pending.pop()
        if type(first) is not type(second):
            return False
        if isinstance(first, list) and isinstance(second, list):
            if len(first) != len(second):
                return False
            pending.extend(zip(first, second, strict=True))
        elif isinstance(first, dict) and isinstance(second, dict):
            first_items = {
                _normalise_surrogate_pairs(key): item for key, item in first.items()
            }
            second_items = {
                _normalise_surrogate_pairs(key): item for key, item in second.items()
            }
            if first_items.keys() != second_items.keys():
                return False
            pending.extend((first_items[key], second_items[key]) for key in first_items)
        elif isinstance(first, str) and isinstance(second, str):
            if _normalise_surrogate_pairs(first) != _normalise_surrogate_pairs(second):
                return False
        elif first != second:
            return False
    return True


def verify_parsed_value(
    source: str, result: JsonValue | ValueError | RecursionError
) -> None:
    """Compare parser success, refusal, and value against strict JSON decoding."""
    try:
        expected = cast(
            JsonValue,
            json.loads(source, parse_int=float, parse_constant=_reject_constant),
        )
    except ValueError as error:
        if not isinstance(result, (ValueError, RecursionError)):
            raise AssertionError("invalid JSON was accepted") from error
        return
    except RecursionError as error:
        if isinstance(result, (ValueError, RecursionError)):
            return
        raise AssertionError("overly nested JSON was accepted") from error
    if isinstance(result, (ValueError, RecursionError)):
        raise AssertionError("valid JSON was refused")
    if not _same_parsed_json(expected, result):
        raise AssertionError("parsing changed the JSON value")


def verify_quoted_string(source: str, result: str) -> None:
    """Require a JSON string whose decoded value is exactly the source."""
    if type(result) is not str:
        raise AssertionError("string quoting did not return text")
    try:
        decoded = cast(object, json.loads(result, parse_constant=_reject_constant))
    except ValueError as error:
        raise AssertionError("string quoting did not produce strict JSON") from error
    if type(decoded) is not str or _normalise_surrogate_pairs(decoded) != (
        _normalise_surrogate_pairs(source)
    ):
        raise AssertionError("quoted string did not round-trip exactly")


def _reference_trim(text: str) -> str:
    """Trim the ECMAScript whitespace set without using production helpers."""
    start = 0
    end = len(text)
    while start < end and text[start] in JS_WHITESPACE:
        start += 1
    while end > start and text[end - 1] in JS_WHITESPACE:
        end -= 1
    return text[start:end]


def verify_trimmed_string(source: str, result: str) -> None:
    """Require exact, idempotent trimming of the original text."""
    expected = _reference_trim(source)
    if type(result) is not str or result != expected:
        raise AssertionError("trim changed or retained source text")
    if _reference_trim(result) != result:
        raise AssertionError("trim result was not idempotent")


def _has_excessive_nesting(value: JsonValue) -> bool:
    """Account for serializer frames and callers when checking nesting."""
    # Each nested object retains these recursive frames until its value returns.
    serializer_frames_per_level = 3
    # Leave room for the fuzzer or unit-test caller stack.
    caller_headroom = 32
    limit = max(
        1,
        (sys.getrecursionlimit() - caller_headroom) // serializer_frames_per_level,
    )
    pending: list[tuple[JsonValue, int]] = [(value, 0)]
    while pending:
        current, depth = pending.pop()
        if isinstance(current, list):
            depth += 1
            if depth >= limit:
                return True
            pending.extend((item, depth) for item in current)
        elif isinstance(current, dict):
            depth += 1
            if depth >= limit:
                return True
            pending.extend((item, depth) for item in current.values())
    return False


def verify_stringified_value(value: JsonValue, result: str | RecursionError) -> None:
    """Require strict JSON that round-trips the parsed value, with infinities null."""
    if isinstance(result, RecursionError):
        if _has_excessive_nesting(value):
            return
        raise AssertionError("serialization failed for a shallow value") from result
    if type(result) is not str:
        raise AssertionError("stringification did not return text")
    try:
        decoded = _strict_json(result)
    except ValueError as error:
        raise AssertionError("stringification did not produce strict JSON") from error
    if not _same_json(value, decoded):
        raise AssertionError("stringification changed the parsed JSON value")


def _array_index(key: str) -> int | None:
    """Classify a canonical JavaScript array-index key without shared helpers."""
    if not key or len(key) > 10 or any(char not in "0123456789" for char in key):
        return None
    if key != "0" and key[0] == "0":
        return None
    number = int(key)
    return number if number <= MAX_ARRAY_INDEX else None


def verify_key_order(source: list[str], result: list[str]) -> None:
    """Require a complete permutation with canonical array indices first."""
    if type(result) is not list:
        raise AssertionError("Object.keys ordering did not return a list")
    unique = list(dict.fromkeys(source))
    indices = [key for key in unique if _array_index(key) is not None]
    names = [key for key in unique if _array_index(key) is None]
    expected = sorted(indices, key=int) + names
    if result != expected:
        raise AssertionError(
            "keys were missing, duplicated, or out of Object.keys order"
        )


def verify_number_text(value: float, result: str) -> None:
    """Require finite-number text that parses back to the same binary float."""
    if type(result) is not str or NUMBER_TEXT.fullmatch(result) is None:
        raise AssertionError("number text was not in the documented format")
    if float(result) != value:
        raise AssertionError("number text did not round-trip")


def _text(data: bytes) -> str:
    if data == b"\xfe":
        return "\ud800"
    if data == b"\xfd":
        return "\udfff"
    return data.decode("utf-8", errors="surrogateescape")


def fuzz_one_input(data: bytes) -> None:
    """Exercise each documented helper with the same deterministic input."""
    text = _text(data)
    verify_quoted_string(text, js_quote(text))
    verify_trimmed_string(text, js_trim(text))

    try:
        value = json_parse(text)
    except (ValueError, RecursionError) as error:
        verify_parsed_value(text, error)
    else:
        verify_parsed_value(text, value)
        expected = _strict_json(text)
        try:
            serialized = js_stringify(value)
        except RecursionError as error:
            verify_stringified_value(expected, error)
        else:
            verify_stringified_value(expected, serialized)

    keys = [
        part.decode("utf-8", errors="surrogateescape") for part in data.split(b"\0")
    ]
    verify_key_order(keys, js_keys(dict.fromkeys(keys)))

    for offset in range(0, len(data) - 7, 8):
        number = struct.unpack(">d", data[offset : offset + 8])[0]
        if math.isfinite(number):
            verify_number_text(number, js_number(number))


def _start_fuzzer() -> None:
    """Start Atheris with literal seeds in a temporary corpus directory."""
    import atheris  # pyright: ignore[reportMissingModuleSource]

    _ = atheris.instrument_all()  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType, reportAttributeAccessIssue]
    with tempfile.TemporaryDirectory() as corpus:
        for index, seed in enumerate(SEEDS):
            _ = Path(corpus, f"seed-{index}").write_bytes(seed)
        has_input_files = any(
            not argument.startswith("-") and Path(argument).is_file()
            for argument in sys.argv[1:]
        )
        if not has_input_files:
            sys.argv.append(corpus)
        _ = atheris.Setup(sys.argv, fuzz_one_input)
        _ = atheris.Fuzz()


if __name__ == "__main__":
    _start_fuzzer()
