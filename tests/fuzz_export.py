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

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vars_to_env.action import Platform, run  # noqa: E402

SEEDS = (
    b"",
    b"\x01",
    b"\x02",
    b"\x03",
    b"\x04",
    b"\x00\x00\x01\xff",
    b"\x00\x00\n\r",
)


@dataclass(frozen=True)
class RunResult:
    """Files and strict UTF-8 output left by one action run."""

    status: int
    env_file: str
    output_file: str
    stdout: str


def _read_first_block(text: str) -> tuple[tuple[str, str], str]:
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
    block, rest = _read_first_block(text)
    if rest:
        raise AssertionError("unexpected data followed the runner heredoc")
    return block


def run_case(data: bytes) -> tuple[RunResult, bytes, int]:
    """Run a generated safe key/value or a fixed invalid-name case."""
    scenario = (data[0] if data else 0) % 5
    payload = data[1:] if data else b""
    value = "start\n" + payload.hex() + "\nend"
    key = "K_" + payload.hex()
    secrets = {"BROKEN\nNAME": value} if scenario == 1 else {key: value}
    environ = {
        "INPUT_SECRETS": json.dumps(secrets),
        "INPUT_MASK": "true",
    }
    if scenario == 2:
        environ["INPUT_CONVERT"] = "lower"
    elif scenario == 3:
        environ["INPUT_CONVERT"] = "none"
    elif scenario == 4:
        environ["INPUT_EXCLUDE"] = "^K_"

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
    if scenario == 1:
        if result.status != 1 or result.env_file or result.output_file:
            raise AssertionError("a rejected name left a partial runner-file write")
        lines = result.stdout.splitlines(keepends=True)
        if (
            len(lines) != 1
            or not lines[0].endswith("\n")
            or not lines[0].startswith("::error::")
        ):
            raise AssertionError("a rejected name did not produce one error command")
        return

    expected_value = "start\n" + payload.hex() + "\nend"
    if result.status != 0:
        raise AssertionError("a valid export did not succeed")
    if scenario == 4:
        if result.env_file or result.stdout:
            raise AssertionError("an excluded key was exported or logged")
        count_block, remaining = _read_first_block(result.output_file)
        names_block, rest = _read_first_block(remaining)
        if count_block != ("count", "0") or names_block != ("names", "[]") or rest:
            raise AssertionError("filtered outputs did not report zero exports")
        return

    source_name = "K_" + payload.hex()
    if scenario == 0:
        expected_name = source_name.upper()
    elif scenario == 2:
        expected_name = source_name.lower()
    else:
        expected_name = source_name
    if _read_block(result.env_file) != (expected_name, expected_value):
        raise AssertionError("GITHUB_ENV did not contain exactly the expected export")
    count_block, remaining = _read_first_block(result.output_file)
    names_block, rest = _read_first_block(remaining)
    if (
        count_block != ("count", "1")
        or names_block != ("names", json.dumps([expected_name]))
        or rest
    ):
        raise AssertionError("GITHUB_OUTPUT names block was malformed")

    expected_stdout = (
        "".join(
            f"::add-mask::{line}\n" for line in ("start", payload.hex(), "end") if line
        )
        + f"Exported envvar -> {expected_name}\n"
    )
    if result.stdout != expected_stdout:
        raise AssertionError("mask commands or export log lines were incomplete")


def fuzz_one_input(data: bytes) -> None:
    """Check the real action path for this input."""
    result, payload, scenario = run_case(data)
    verify_result(result, payload, scenario)


def _start_fuzzer() -> None:
    """Start Atheris with literal seeds in a temporary corpus directory."""
    import atheris  # pyright: ignore[reportMissingModuleSource]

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
