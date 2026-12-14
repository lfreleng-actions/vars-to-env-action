# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz pattern validation and workflow mask-command coverage."""

from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vars_to_env.action import compile_patterns  # noqa: E402
from vars_to_env.workflow import ActionError, mask_commands  # noqa: E402

JS_WHITESPACE = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
    "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
SEEDS = (
    b"(?u)a",
    b"(" * 5000 + b")" * 5000,
    b"a,b,",
    b"line one\r\nline two\n",
    b"\xff%0A",
)


def _reference_trim(text: str) -> str:
    """Trim the ECMAScript whitespace set without using production helpers."""
    start = 0
    end = len(text)
    while start < end and text[start] in JS_WHITESPACE:
        start += 1
    while end > start and text[end - 1] in JS_WHITESPACE:
        end -= 1
    return text[start:end]


def _expected_pattern_names(text: str) -> list[str] | None:
    """Compile each independently trimmed pattern to classify success or refusal."""
    expected: list[str] = []
    for part in text.split(","):
        source = _reference_trim(part)
        if not source:
            continue
        try:
            _ = re.compile(source, re.ASCII)
        except (re.error, OverflowError, RecursionError, ValueError):
            return None
        expected.append(source)
    return expected


def verify_patterns(text: str, result: list[re.Pattern[str]] | ActionError) -> None:
    """Require a compiled pattern list or the documented ActionError refusal."""
    expected = _expected_pattern_names(text)
    if expected is None:
        if not isinstance(result, ActionError):
            raise AssertionError("an invalid pattern was not refused as ActionError")
        if not str(result).startswith("Invalid regular expression "):
            raise AssertionError(
                "invalid-pattern error did not name the documented failure"
            )
    elif (
        type(result) is not list or [pattern.pattern for pattern in result] != expected
    ):
        raise AssertionError("valid patterns were dropped, changed, or reordered")


def _split_lines(value: str) -> list[str]:
    """Split only CRLF, CR and LF, independently of the production regex."""
    fragments: list[str] = []
    start = 0
    index = 0
    while index < len(value):
        if value[index] == "\r":
            fragments.append(value[start:index])
            index += 2 if value[index : index + 2] == "\r\n" else 1
            start = index
        elif value[index] == "\n":
            fragments.append(value[start:index])
            index += 1
            start = index
        else:
            index += 1
    fragments.append(value[start:])
    return fragments


def _escape_data(text: str) -> str:
    """Apply the workflow-command data escaping rules."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def verify_masks(values: list[str], result: list[str]) -> None:
    """Require one correctly escaped command per distinct non-blank fragment."""
    fragments: dict[str, None] = {}
    for value in values:
        for fragment in _split_lines(value):
            if fragment.strip():
                fragments.setdefault(fragment, None)
    expected = ["::add-mask::" + _escape_data(part) for part in fragments]
    if type(result) is not list or any(type(command) is not str for command in result):
        raise AssertionError("mask commands did not return a list of strings")
    if any("\r" in command or "\n" in command for command in result):
        raise AssertionError("a mask command occupied more than one line")
    prefix = "::add-mask::"
    if any(not command.startswith(prefix) for command in result):
        raise AssertionError("a result was not an add-mask workflow command")
    decoded = [unquote(command[len(prefix) :]) for command in result]
    if decoded != list(fragments) or result != expected:
        raise AssertionError("mask commands did not cover exactly the input fragments")


def _text(data: bytes) -> str:
    return data.decode("utf-8", errors="surrogateescape")


def fuzz_one_input(data: bytes) -> None:
    """Exercise compilation and mask escaping without matching arbitrary keys."""
    text = _text(data)
    try:
        compiled = compile_patterns(text, "include")
    except ActionError as error:
        verify_patterns(text, error)
    else:
        verify_patterns(text, compiled)
    verify_masks([text], mask_commands([text]))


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
