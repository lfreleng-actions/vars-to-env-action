# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz vars_to_env.action.run's atomic GITHUB_ENV export contract.

The action documents: "Nothing is written until every input has been
validated and every variable name worked out, so a failing run never leaves
a partial set of exports."
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vars_to_env.action import Platform, run  # noqa: E402

SEEDS = (
    b"\x00",
    b"\x00A\nB",
    b"\x00A\r\n%B\xe2\x98\x83",
    b"\x00snow\xe2\x98\x83",
    b"\x00x=bad",
    b"\x00github_token",
    b"\x01",
    b"\x01valid-first",
    b"\x02",
    b"\x02##[error]",
    b"\x02%\r\n\xce\xbb",
    b"\x00<\x00",
    b"\x00##[error]injected\x00value",
    b"\x00valid\x00first\nsecond",
    b"\x00github_token\x00",
    b"\x00A\fB\x00value",
    b"\x00=\xc2\x85\x00v",
    b"\x00ok\x00a\xc2\x85##[error]x",
)


@dataclass(frozen=True)
class RunResult:
    """Files and strict UTF-8 output left by one action run."""

    status: int
    env_file: str
    output_file: str
    stdout: str


def read_first_block(text: str) -> tuple[tuple[str, str], str]:
    """Parse one runner heredoc entry using its emitted delimiter."""
    header, separator, body = text.partition("\n")
    name, marker, delimiter = header.partition("<<")
    if not separator or not marker or not delimiter.startswith("ghadelimiter_"):
        raise AssertionError("missing runner heredoc header")
    ending = "\n" + delimiter + "\n"
    end = body.find(ending)
    if end < 0:
        raise AssertionError("runner heredoc did not close at its emitted delimiter")
    return (name, body[:end]), body[end + len(ending) :]


def _read_block(text: str) -> tuple[str, str]:
    """Require a runner file to contain exactly one heredoc entry."""
    block, rest = read_first_block(text)
    if rest:
        raise AssertionError("unexpected data followed the runner heredoc")
    return block


def _split_payload(payload: bytes) -> tuple[str, str]:
    """Derive key and value text independently from the raw input."""
    if b"\0" in payload:
        key_bytes, value_bytes = payload.split(b"\0", 1)
    else:
        midpoint = len(payload) // 2
        key_bytes, value_bytes = payload[:midpoint], payload[midpoint:]
    return (
        key_bytes.decode("utf-8", errors="replace"),
        value_bytes.decode("utf-8", errors="replace"),
    )


def run_case(data: bytes) -> tuple[RunResult, bytes, int]:
    """Run raw decoded bytes through export, atomic-failure, or trace paths."""
    scenario = (data[0] if data else 0) % 3
    payload = data[1:] if data else b""
    key_text, value = _split_payload(payload)
    key = "x" + key_text + "\n" if scenario == 2 else "K_" + key_text
    if scenario == 1:
        secrets = {"FIRST": "first", "BROKEN\nNAME": value}
    else:
        secrets = {key: value}
    environ = {
        "INPUT_SECRETS": json.dumps(secrets),
        "INPUT_MASK": "true",
        "INPUT_CONVERT": "none",
    }
    if scenario == 2:
        environ["INPUT_INCLUDE"] = "^A$"
        environ["INPUT_TRACELOG"] = "true"

    with tempfile.TemporaryDirectory() as directory:
        env_path = Path(directory, "github_env")
        output_path = Path(directory, "github_output")
        env_path.touch()
        output_path.touch()
        environ["GITHUB_ENV"] = str(env_path)
        environ["GITHUB_OUTPUT"] = str(output_path)
        captured = io.BytesIO()
        out = io.TextIOWrapper(
            captured, encoding="utf-8", errors="strict", newline="\n"
        )
        status = run(environ, out, Platform(eol="\n", fold_case=False))
        out.flush()
        result = RunResult(
            status,
            env_path.read_bytes().decode("utf-8", errors="strict"),
            output_path.read_bytes().decode("utf-8", errors="strict"),
            captured.getvalue().decode("utf-8", errors="strict"),
        )
    return result, payload, scenario


def verify_result(result: RunResult, payload: bytes, scenario: int) -> None:
    """Require exact exported, filtered, or rejected runner-file effects."""
    if type(result.status) is not int:
        raise AssertionError("run did not return an integer status")
    key_text, value_text = _split_payload(payload)

    def verify_empty_outputs() -> None:
        if result.env_file:
            raise AssertionError("a filtered or rejected key left an export")
        count_block, remaining = read_first_block(result.output_file)
        names_block, rest = read_first_block(remaining)
        if count_block != ("count", "0") or names_block != ("names", "[]") or rest:
            raise AssertionError("empty outputs did not report zero exports")

    def verify_error() -> None:
        if result.status != 1 or result.env_file or result.output_file:
            raise AssertionError("a rejected name left a partial runner-file write")
        lines = result.stdout.split("\n")
        if len(lines) != 2 or lines[1] or not lines[0].startswith("::error::"):
            raise AssertionError("a rejected name did not produce one error command")
        if "##[" in lines[0]:
            raise AssertionError("an error log exposed an executable legacy command")

    def verify_inert_logs() -> None:
        lines = result.stdout.split("\n")
        if any("##[" in line and not line.startswith("::add-mask::") for line in lines):
            raise AssertionError("a log line exposed an executable legacy command")

    verify_inert_logs()

    if scenario == 1:
        verify_error()
        return

    if scenario == 2:
        verify_empty_outputs()
        display_key = json.dumps("x" + key_text + "\n", ensure_ascii=True).replace(
            "#", "\\u0023"
        )
        expected_stdout = (
            "::debug::Using include list: ^A$\n"
            "::debug::Using exclude list: github_token\n"
            "::debug::Adding prefix: \n"
            "::debug::Removing prefix: \n"
            "::debug::Override: false\n"
            "::debug::Convert: none\n"
            f"excluding {display_key} as not in includelist\n"
        )
        if result.status != 0 or result.stdout != expected_stdout:
            raise AssertionError("trace logging did not keep untrusted keys inert")
        if any(line.startswith("::error::") for line in result.stdout.split("\n")):
            raise AssertionError("an untrusted key emitted an error command")
        return

    expected_name = "K_" + key_text
    if "github_token" in expected_name:
        if result.status != 0:
            raise AssertionError("an excluded key did not succeed")
        verify_empty_outputs()
        if result.stdout:
            raise AssertionError("a filtered key was unexpectedly logged")
        return
    if any(
        problem in expected_name for problem in ("=", "<<", "\r", "\n", "\0")
    ) or expected_name.endswith("<"):
        verify_error()
        return
    if result.status != 0:
        raise AssertionError("a valid export did not succeed")
    if _read_block(result.env_file) != (expected_name, value_text):
        raise AssertionError("GITHUB_ENV did not contain exactly the expected export")
    count_block, remaining = read_first_block(result.output_file)
    names_block, rest = read_first_block(remaining)
    try:
        names = cast(object, json.loads(names_block[1]))
    except ValueError as error:
        raise AssertionError("GITHUB_OUTPUT names were not valid JSON") from error
    if (
        count_block != ("count", "1")
        or names_block[0] != "names"
        or names != [expected_name]
        or rest
    ):
        raise AssertionError("GITHUB_OUTPUT names block was malformed")

    fragments = value_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    masks = dict.fromkeys(fragment for fragment in fragments if fragment.strip())
    mask_commands = [
        "::add-mask::" + fragment.replace("%", "%25").replace("\n", "%0A")
        for fragment in masks
    ]
    expected_stdout = "".join(f"{command}\n" for command in mask_commands)
    line_breaks = "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"
    display_name = expected_name
    if "##[" in expected_name or any(char in expected_name for char in line_breaks):
        display_name = json.dumps(expected_name, ensure_ascii=True).replace(
            "#", "\\u0023"
        )
    expected_stdout += f"Exported envvar -> {display_name}\n"
    if result.stdout != expected_stdout:
        raise AssertionError("mask commands or export log lines were incomplete")


def fuzz_one_input(data: bytes) -> None:
    """Check the real action path for this input."""
    result, payload, scenario = run_case(data)
    verify_result(result, payload, scenario)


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
