# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Replay fuzz seeds and verify each oracle rejects a deliberately wrong result."""

from __future__ import annotations

import re
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tests import fuzz_export, fuzz_javascript, fuzz_patterns
from vars_to_env.action import compile_patterns
from vars_to_env.javascript import json_parse
from vars_to_env.workflow import ActionError

ROOT = Path(__file__).resolve().parent.parent
HARNESS_FILES = {
    "tests/fuzz_export.py",
    "tests/fuzz_javascript.py",
    "tests/fuzz_patterns.py",
}
DISCOVERY_TEXT = "import " + "atheris"


class HarnessDiscoveryTest(unittest.TestCase):
    """The central fuzz job discovers only the intended tracked harnesses."""

    def test_discovery_import_is_confined_to_harness_files(self) -> None:
        """Only tracked harness source files carry the discovery text."""
        if not (ROOT / ".git").exists():
            self.skipTest("Git metadata is unavailable")
        completed = subprocess.run(
            ["git", "ls-files", "--cached", "--", "*.py"],
            cwd=ROOT,
            capture_output=True,
            check=True,
            text=True,
        )
        tracked = completed.stdout.splitlines()
        harnesses = {path for path in tracked if path in HARNESS_FILES}
        self.assertEqual(harnesses, HARNESS_FILES)
        discovered = {
            path
            for path in tracked
            if DISCOVERY_TEXT in (ROOT / path).read_text(encoding="utf-8")
        }
        self.assertEqual(discovered, HARNESS_FILES)


class ExportHarnessTest(unittest.TestCase):
    """The real runner files and stdout obey the atomic export contract."""

    def test_every_seed_replays(self) -> None:
        for seed in fuzz_export.SEEDS:
            with self.subTest(seed=seed):
                fuzz_export.fuzz_one_input(seed)

    def test_oracle_rejects_a_missing_export(self) -> None:
        result, payload, scenario = fuzz_export.run_case(b"\x00")
        self.assertEqual(scenario, 0)
        with self.assertRaises(AssertionError):
            fuzz_export.verify_result(replace(result, env_file=""), payload, scenario)

    def test_oracle_rejects_a_partial_failure(self) -> None:
        result, payload, scenario = fuzz_export.run_case(b"\x01")
        self.assertEqual(scenario, 1)
        with self.assertRaises(AssertionError):
            fuzz_export.verify_result(
                replace(result, output_file="partial"), payload, scenario
            )

    def test_oracle_rejects_a_malformed_trailing_less_than_header(self) -> None:
        with self.assertRaises(AssertionError):
            _ = fuzz_export.read_first_block(
                "K_<<<ghadelimiter_test\nvalue\nghadelimiter_test\n"
            )

    def test_oracle_rejects_an_executable_legacy_export_log(self) -> None:
        result, payload, scenario = fuzz_export.run_case(
            b"\x00##[error]injected\x00value"
        )
        self.assertEqual(scenario, 0)
        with self.assertRaises(AssertionError):
            fuzz_export.verify_result(
                replace(
                    result,
                    stdout=result.stdout.replace(
                        "Exported envvar -> ",
                        "Exported envvar -> ##[error]injected ",
                    ),
                ),
                payload,
                scenario,
            )


class JavaScriptHarnessTest(unittest.TestCase):
    """String, parse, key-order and number oracles reject wrong answers."""

    def test_every_seed_replays(self) -> None:
        for seed in fuzz_javascript.SEEDS:
            with self.subTest(seed_length=len(seed)):
                fuzz_javascript.fuzz_one_input(seed)
        fuzz_javascript.fuzz_one_input(b"{}")

    def test_quote_oracle_rejects_a_changed_string(self) -> None:
        with self.assertRaises(AssertionError):
            fuzz_javascript.verify_quoted_string("expected", '"wrong"')

    def test_trim_oracle_rejects_untrimmed_text(self) -> None:
        with self.assertRaises(AssertionError):
            fuzz_javascript.verify_trimmed_string(" padded ", " padded ")

    def test_trim_oracle_rejects_lost_content(self) -> None:
        with self.assertRaises(AssertionError):
            fuzz_javascript.verify_trimmed_string(" padded ", "")

    def test_parse_oracle_rejects_accepted_invalid_json(self) -> None:
        with self.assertRaises(AssertionError):
            fuzz_javascript.verify_parsed_value("NaN", None)

    def test_parse_oracle_rejects_a_changed_value(self) -> None:
        with self.assertRaises(AssertionError):
            fuzz_javascript.verify_parsed_value('{"a":1}', {"a": 2.0})

    def test_parse_oracle_uses_the_production_stack_depth(self) -> None:
        depth = max(1, sys.getrecursionlimit() - 32)
        source = "[" * depth + "0" + "]" * depth
        parsed = json_parse(source)
        with patch.object(fuzz_javascript, "_strict_json", side_effect=RecursionError):
            fuzz_javascript.verify_parsed_value(source, parsed)

    def test_stringify_oracle_rejects_a_changed_value(self) -> None:
        with self.assertRaises(AssertionError):
            fuzz_javascript.verify_stringified_value("expected", '"wrong"')

    def test_stringify_oracle_detects_in_place_input_mutation(self) -> None:
        def mutate_and_drop(value: fuzz_javascript.JsonValue) -> str:
            if type(value) is dict:
                value.clear()
            return "{}"

        with patch.object(fuzz_javascript, "js_stringify", mutate_and_drop):
            with self.assertRaises(AssertionError):
                fuzz_javascript.fuzz_one_input(b'{"a":1}')

    def test_stringify_oracle_rejects_an_unexpected_recursion_error(self) -> None:
        with self.assertRaises(AssertionError):
            fuzz_javascript.verify_stringified_value({}, RecursionError())

    def test_stringify_oracle_allows_excessive_nesting_refusal(self) -> None:
        value: fuzz_javascript.JsonValue = None
        for _ in range(sys.getrecursionlimit() // 2):
            value = [value]
        fuzz_javascript.verify_stringified_value(value, RecursionError())

    def test_key_oracle_rejects_wrong_order(self) -> None:
        with self.assertRaises(AssertionError):
            fuzz_javascript.verify_key_order(["2", "1"], ["2", "1"])

    def test_number_oracle_rejects_wrong_text(self) -> None:
        with self.assertRaises(AssertionError):
            fuzz_javascript.verify_number_text(2.0, "3")


class PatternHarnessTest(unittest.TestCase):
    """Pattern refusals and mask fragments match independent expectations."""

    def test_every_seed_replays(self) -> None:
        for seed in fuzz_patterns.SEEDS:
            with self.subTest(seed_length=len(seed)):
                fuzz_patterns.fuzz_one_input(seed)

    def test_incompatible_flags_are_action_errors(self) -> None:
        with self.assertRaises(ActionError):
            _ = compile_patterns("(?u)a", "include")

    def test_pattern_oracle_rejects_a_dropped_pattern(self) -> None:
        with self.assertRaises(AssertionError):
            fuzz_patterns.verify_patterns("a", [])

    def test_pattern_oracle_rejects_an_unwrapped_exception(self) -> None:
        with self.assertRaises(AssertionError):
            fuzz_patterns.verify_patterns("(?u)a", [re.compile("a")])

    def test_mask_oracle_rejects_a_missing_fragment(self) -> None:
        with self.assertRaises(AssertionError):
            fuzz_patterns.verify_masks(["first\nsecond"], ["::add-mask::first"])


if __name__ == "__main__":
    _ = unittest.main()
