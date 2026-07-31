#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Find tests that cannot fail, and prove it before anything is deleted.

Three subcommands, in the order the skill uses them:

  scan       static vacuity detectors over test files. Cheap, heuristic,
             high precision only on the obvious cases. Emits JSONL findings.
  attribute  the real oracle. Per-test mutation attribution, or the poison
             fallback for engines that cannot attribute.
  guard      the deletion guard. Excises one test, runs suite, coverage and
             mutation, restores the tree, and returns DELETE or REPAIR.

Exit codes: 0 clean or accepted, 1 findings or rejected, 2 environment error.
JSON on stdout, human progress on stderr. Nothing here deletes a test; `guard`
restores the file in a finally block and verifies the restoration.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import pathlib
import re
import sys
import tempfile
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from _falsify import engines, probe, proc, verdict  # noqa: E402
from _falsify.errors import FalsifyError  # noqa: E402

DETECTORS: dict[str, tuple[str, str]] = {
    "V1": ("critical", "zero assertions"),
    "V2": ("critical", "tautological assertion"),
    "V3": ("high", "mock-call assertion only"),
    "V4": ("critical", "swallowed assertion"),
    "V5": ("high", "unasserted exception expectation"),
    "V6": ("high", "snapshot-only test"),
    "V7": ("high", "self-constructed literal assertion"),
    "V8": ("medium", "freshly-constructed non-null as sole assertion"),
    "V9": ("medium", "unlinked skip or xfail"),
    "V10": ("critical", "print-only test"),
    "V11": ("high", "assertion only inside a conditional"),
    "V12": ("low", "assertion roulette"),
    "V13": ("low", "eager test"),
    "V14": ("medium", "mystery guest"),
    "V15": ("medium", "log-output-only assertion"),
    "V16": ("high", "tautology through a mock"),
}

MOCK_ASSERT_NAMES = {
    "assert_called",
    "assert_called_once",
    "assert_called_with",
    "assert_called_once_with",
    "assert_any_call",
    "assert_has_calls",
    "assert_not_called",
    "assert_awaited",
    "assert_awaited_once",
    "assert_awaited_with",
    "assert_awaited_once_with",
    "assert_not_awaited",
    "assert_has_awaits",
}

SNAPSHOT_NAMES = {
    "assert_match",
    "assert_snapshot",
    "toMatchSnapshot",
    "toMatchInlineSnapshot",
}

RAISES_NAMES = {"raises", "assertRaises", "assertRaisesRegex", "assertRaisesRegexp", "warns"}

LOG_CAPTURE_NAMES = {"caplog", "capsys", "capfd", "capteesys", "capturelog"}

MYSTERY_GUEST = re.compile(
    r"\b(requests\.|urllib|httpx\.|socket\.|sqlite3\.connect|psycopg|pymysql|boto3|"
    r"subprocess\.|os\.environ\[|Path\(\s*['\"]/|open\(\s*['\"]/)"
)

TICKET = re.compile(r"[A-Z][A-Z0-9]+-\d+|#\d+|https?://")

PY_TEST_PREFIXES = ("test",)

LANGUAGE_BY_SUFFIX = {
    ".py": "python",
    ".ts": "js",
    ".tsx": "js",
    ".js": "js",
    ".jsx": "js",
    ".mjs": "js",
    ".mts": "js",
    ".go": "go",
    ".java": "java",
    ".kt": "java",
    ".cs": "java",
}

TEST_DECLARATIONS = {
    "js": re.compile(
        r"\b(?:it|test)(?:\.(?:skip|only|failing|todo|concurrent))?\s*\(\s*"
        r"[`'\"](?P<name>[^`'\"]+)[`'\"]\s*,",
    ),
    "go": re.compile(r"^func\s+(?P<name>(?:Test|Fuzz|Benchmark|Example)\w*)\s*\(", re.MULTILINE),
    "java": re.compile(
        r"(?:public|protected|private)?\s*(?:static\s+)?(?:void|Task|async\s+Task)\s+"
        r"(?P<name>\w*[Tt]est\w*|\w+)\s*\(\s*\)\s*(?:throws [\w., ]+)?\{",
    ),
}

ASSERT_TOKENS = {
    "js": re.compile(r"\bexpect\s*\(|\bassert\b|\bshould\b|\.to\.|chai\.|\bt\.deepEqual\b"),
    "go": re.compile(r"\bt\.(?:Error|Fatal|Errorf|Fatalf)\b|\b(?:assert|require)\.\w+\("),
    "java": re.compile(r"\bassert\w*\s*\(|\bAssert\.|\bassertThat\b|\bShould\w*\("),
}

MOCK_TOKENS = {
    "js": re.compile(r"toHaveBeenCalled\w*|\.calledOnce|\.calledWith|expect\(\w+\)\.toHaveBeenCalled"),
    "go": re.compile(r"AssertExpectations|AssertCalled|AssertNumberOfCalls"),
    "java": re.compile(r"\bverify\s*\(|verifyNoMoreInteractions|Mockito\.verify"),
}

TAUTOLOGY_TOKENS = re.compile(
    r"expect\s*\(\s*(?:true|1|!!1)\s*\)\s*\.\s*(?:toBe|toEqual|toBeTruthy)\s*\(\s*(?:true|1)?\s*\)"
    r"|assertTrue\s*\(\s*true\s*\)"
    r"|assert\s*\.\s*(?:ok|isTrue)\s*\(\s*true\s*\)"
    r"|assert\.Equal\s*\(\s*t\s*,\s*(?P<a>[\w.\"']+)\s*,\s*(?P=a)\s*\)"
    r"|assertEquals\s*\(\s*(?P<b>[\w.\"']+)\s*,\s*(?P=b)\s*\)"
)

SWALLOW_TOKENS = re.compile(r"catch\s*(?:\([^)]*\))?\s*\{\s*\}|recover\s*\(\s*\)\s*;?\s*\}")

EMPTY_THROWS_TOKENS = re.compile(
    r"assertThrows\s*\([^;]*?\(\s*\)\s*->\s*\{\s*\}\s*\)"
    r"|assertThrows\s*\(\s*\(\s*\)\s*=>\s*\{\s*\}\s*\)"
    r"|expect\s*\(\s*\(\s*\)\s*=>\s*\{\s*\}\s*\)\s*\.\s*toThrow"
)

SNAPSHOT_TOKENS = re.compile(r"toMatchSnapshot|toMatchInlineSnapshot|cupaloy\.|approvals\.")

SKIP_TOKENS = re.compile(
    r"\b(?:it|test|describe)\.(?:skip|todo)\s*\(|^\s*xit\s*\(|\bt\.Skip(?:Now)?\s*\(|@Disabled|@Ignore",
    re.MULTILINE,
)

PRINT_TOKENS = re.compile(r"console\.log\s*\(|fmt\.Print\w*\s*\(|System\.out\.print\w*\s*\(")

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "target",
    "dist",
    "build",
    "__pycache__",
    "mutants",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "vendor",
    "obj",
}

TEST_FILE_HINT = re.compile(r"(^|[/_.])(test|tests|spec|__tests__)([/_.]|$)", re.IGNORECASE)


# --------------------------------------------------------------------------
# finding construction
# --------------------------------------------------------------------------


def cold_bytecode_cache() -> None:
    """Point child interpreters at an empty __pycache__ root.

    CPython validates a cached .pyc against the source mtime in whole seconds
    plus the source size. A length-preserving injection applied within the same
    second as the previous compile reuses the stale .pyc, and the probe then
    reports a discriminating test as vacuous.
    """
    os.environ["PYTHONPYCACHEPREFIX"] = tempfile.mkdtemp(prefix="falsify-pyc-")


def finding(
    *,
    file: str,
    test: str,
    detector: str,
    evidence: str,
    line: int,
    confidence: str,
) -> dict[str, Any]:
    severity, title = DETECTORS[detector]
    return {
        "file": file,
        "test": test,
        "detector": detector,
        "title": title,
        "severity": severity,
        "evidence": evidence[:300],
        "line": line,
        "confidence": confidence,
    }


# --------------------------------------------------------------------------
# python static analysis
# --------------------------------------------------------------------------


class PyTest:
    """One test function, with its assertion surface already classified."""

    def __init__(self, node: ast.AST, source: str) -> None:
        self.node = node
        self.name = getattr(node, "name", "<anonymous>")
        self.line = min(
            [node.lineno] + [dec.lineno for dec in getattr(node, "decorator_list", [])]
        )
        self.end_line = node.end_lineno or node.lineno
        self.source = source
        self.segment = "\n".join(source.splitlines()[self.line - 1 : self.end_line])
        self.asserts: list[ast.Assert] = []
        self.substantive: list[ast.AST] = []
        self.mock_asserts: list[ast.Call] = []
        self.snapshots: list[ast.Call] = []
        self.raises: list[ast.withitem] = []
        self.prints: list[ast.Call] = []
        self.calls: list[ast.Call] = []
        self.literal_bindings: dict[str, ast.AST | None] = {}
        self.constructed: set[str] = set()
        self.classify()

    def classify(self) -> None:
        for child in ast.walk(self.node):
            if isinstance(child, ast.Assign) and len(child.targets) == 1:
                target = child.targets[0]
                if isinstance(target, ast.Name):
                    if target.id in self.literal_bindings:
                        self.literal_bindings[target.id] = None
                    else:
                        self.literal_bindings[target.id] = child.value
                    if isinstance(child.value, ast.Call):
                        self.constructed.add(target.id)
            if isinstance(child, ast.Assert):
                self.asserts.append(child)
                self.substantive.append(child)
            if isinstance(child, ast.With | ast.AsyncWith):
                for item in child.items:
                    name = call_name(item.context_expr)
                    if name in RAISES_NAMES:
                        self.raises.append(item)
                        self.substantive.append(child)
            if isinstance(child, ast.Call):
                self.calls.append(child)
                name = call_name(child)
                if name in MOCK_ASSERT_NAMES:
                    self.mock_asserts.append(child)
                elif name in SNAPSHOT_NAMES:
                    self.snapshots.append(child)
                elif name == "verify":
                    self.mock_asserts.append(child)
                elif name and (name.startswith("assert") or name == "expect"):
                    self.substantive.append(child)
                elif name == "print":
                    self.prints.append(child)

    @property
    def has_any_assertion(self) -> bool:
        return bool(self.substantive or self.mock_asserts or self.snapshots)


def call_name(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def is_literal(node: ast.AST | None, bindings: dict[str, ast.AST | None], depth: int = 0) -> bool:
    if node is None or depth > 6:
        return False
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.List | ast.Tuple | ast.Set):
        return all(is_literal(item, bindings, depth + 1) for item in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            is_literal(key, bindings, depth + 1) and is_literal(value, bindings, depth + 1)
            for key, value in zip(node.keys, node.values, strict=False)
        )
    if isinstance(node, ast.BinOp):
        return is_literal(node.left, bindings, depth + 1) and is_literal(node.right, bindings, depth + 1)
    if isinstance(node, ast.UnaryOp):
        return is_literal(node.operand, bindings, depth + 1)
    if isinstance(node, ast.Name):
        return node.id in bindings and is_literal(bindings[node.id], bindings, depth + 1)
    return False


def is_tautology(node: ast.Assert, source: str) -> str | None:
    test = node.test
    if isinstance(test, ast.Constant) and bool(test.value):
        return ast.get_source_segment(source, node) or "assert <constant>"
    if isinstance(test, ast.Compare) and len(test.comparators) == 1:
        left = ast.get_source_segment(source, test.left)
        right = ast.get_source_segment(source, test.comparators[0])
        if left is not None and left == right:
            return f"{left} compared to itself"
    return None


def tautological_call(node: ast.Call) -> str | None:
    name = call_name(node)
    if name in {"assertTrue", "assertFalse"} and node.args:
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, bool):
            return f"{name}({first.value})"
    if name in {"assertEqual", "assertEquals", "assertIs"} and len(node.args) >= 2:
        if isinstance(node.args[0], ast.Constant) and isinstance(node.args[1], ast.Constant):
            if node.args[0].value == node.args[1].value:
                return f"{name} on two identical literals"
    return None


def swallowed_assertion(node: ast.AST) -> ast.Try | None:
    for child in ast.walk(node):
        if not isinstance(child, ast.Try):
            continue
        body_has_assertion = any(
            isinstance(inner, ast.Assert) or (call_name(inner) or "").startswith("assert")
            for statement in child.body
            for inner in ast.walk(statement)
        )
        if not body_has_assertion:
            continue
        for handler in child.handlers:
            if all(
                isinstance(statement, ast.Pass)
                or (
                    isinstance(statement, ast.Expr)
                    and isinstance(statement.value, ast.Constant)
                    and statement.value.value is Ellipsis
                )
                for statement in handler.body
            ):
                return child
    return None


def top_level_assertions(node: ast.AST) -> int:
    count = 0
    for statement in getattr(node, "body", []):
        if isinstance(statement, ast.Assert):
            count += 1
        elif isinstance(statement, ast.Expr) and (call_name(statement.value) or "").startswith(
            ("assert", "expect")
        ):
            count += 1
        elif isinstance(statement, ast.With | ast.AsyncWith):
            count += 1
    return count


def skip_marker(node: ast.AST, source: str) -> tuple[str, str] | None:
    for decorator in getattr(node, "decorator_list", []):
        text = ast.get_source_segment(source, decorator) or ""
        if re.search(r"\b(skip|skipif|xfail|expectedFailure)\b", text):
            return text, text
    for child in ast.walk(node):
        name = call_name(child)
        if name in {"skip", "xfail"}:
            text = ast.get_source_segment(source, child) or name
            return text, text
    return None


def python_tests(tree: ast.AST, source: str) -> list[PyTest]:
    found: list[PyTest] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
            PY_TEST_PREFIXES
        ):
            found.append(PyTest(node, source))
    return found


def scan_python(path: pathlib.Path) -> list[dict[str, Any]]:
    source = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        return [
            finding(
                file=str(path),
                test="<file>",
                detector="V1",
                evidence=f"unparsable: {exc}",
                line=exc.lineno or 1,
                confidence="error",
            )
        ]

    results: list[dict[str, Any]] = []
    for test in python_tests(tree, source):
        results.extend(scan_python_test(path, test, source))
    return results


def scan_python_test(path: pathlib.Path, test: PyTest, source: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def add(detector: str, evidence: str, line: int | None = None, confidence: str = "static") -> None:
        out.append(
            finding(
                file=str(path),
                test=test.name,
                detector=detector,
                evidence=evidence,
                line=line or test.line,
                confidence=confidence,
            )
        )

    marker = skip_marker(test.node, source)
    if marker and not TICKET.search(marker[0]):
        add("V9", f"skipped with no linked ticket: {marker[0]}")

    if not test.has_any_assertion:
        if test.prints:
            add("V10", "no assertions; the only observable effect is print()")
        else:
            add("V1", "no assert statement, assertion call, or raises context")
        return out

    tautologies: set[int] = set()
    for node in test.asserts:
        evidence = is_tautology(node, source)
        if evidence:
            tautologies.add(id(node))
            add("V2", evidence, node.lineno)
    for call in test.calls:
        evidence = tautological_call(call)
        if evidence:
            add("V2", evidence, call.lineno)

    if test.mock_asserts and not test.substantive and not test.snapshots:
        names = ", ".join(sorted({call_name(call) or "?" for call in test.mock_asserts}))
        add("V3", f"only mock-call assertions: {names}")
        for call in test.mock_asserts:
            literal_args = [
                arg
                for arg in list(call.args) + [kw.value for kw in call.keywords]
                if is_literal(arg, test.literal_bindings)
            ]
            args = list(call.args) + [kw.value for kw in call.keywords]
            if args and len(literal_args) == len(args):
                add(
                    "V16",
                    "mock asserted against arguments the test itself supplied",
                    call.lineno,
                    "heuristic",
                )
                break

    if test.snapshots and not test.substantive and not test.mock_asserts:
        add("V6", "the only assertion is a snapshot comparison")

    swallowed = swallowed_assertion(test.node)
    if swallowed is not None:
        add("V4", "an assertion sits inside try/except whose handler body is pass", swallowed.lineno)

    for item in test.raises:
        parent = item.context_expr
        for child in ast.walk(test.node):
            if isinstance(child, ast.With | ast.AsyncWith) and item in child.items:
                only_pass = all(
                    isinstance(statement, ast.Pass)
                    or (
                        isinstance(statement, ast.Expr)
                        and isinstance(statement.value, ast.Constant)
                    )
                    for statement in child.body
                )
                if only_pass:
                    add(
                        "V5",
                        "raises context body never invokes the system under test",
                        parent.lineno,
                    )

    for node in test.asserts:
        if id(node) in tautologies:
            continue
        target = node.test
        if isinstance(target, ast.Compare) and len(target.comparators) == 1:
            if is_literal(target.left, test.literal_bindings) and is_literal(
                target.comparators[0], test.literal_bindings
            ):
                add(
                    "V7",
                    ast.get_source_segment(source, node) or "literal compared to literal",
                    node.lineno,
                )

    if len(test.substantive) == 1 and not test.mock_asserts:
        sole = test.substantive[0]
        if isinstance(sole, ast.Assert) and isinstance(sole.test, ast.Compare):
            comparators = sole.test.comparators
            if (
                len(comparators) == 1
                and isinstance(comparators[0], ast.Constant)
                and comparators[0].value is None
                and isinstance(sole.test.left, ast.Name)
                and sole.test.left.id in test.constructed
            ):
                add("V8", "sole assertion is a non-null check on an object the test built", sole.lineno)
        name = call_name(sole)
        if name in {"assertNotNull", "assertIsNotNone"}:
            add("V8", f"sole assertion is {name}", getattr(sole, "lineno", test.line))

    if test.substantive and top_level_assertions(test.node) == 0:
        add(
            "V11",
            "every assertion is nested inside a conditional or loop that may never execute",
            test.line,
            "heuristic",
        )

    bare = [node for node in test.asserts if node.msg is None]
    if len(bare) >= 4 and len(bare) == len(test.asserts):
        add("V12", f"{len(bare)} unlabelled assertions in one test", test.line, "heuristic")

    exercised = {
        call_name(call)
        for call in test.calls
        if (call_name(call) or "") not in MOCK_ASSERT_NAMES
        and not (call_name(call) or "").startswith(("assert", "expect", "mock", "patch"))
    }
    exercised.discard(None)
    if len(exercised) >= 5 and len(test.substantive) >= 3:
        add("V13", f"exercises {len(exercised)} distinct callables in one test", test.line, "heuristic")

    argument_names = {arg.arg for arg in test.node.args.args} if hasattr(test.node, "args") else set()
    if MYSTERY_GUEST.search(test.segment) and not (
        argument_names & {"tmp_path", "tmpdir", "tmp_path_factory", "fs", "httpserver"}
    ):
        match = MYSTERY_GUEST.search(test.segment)
        add("V14", f"reaches outside the test: {match.group(0) if match else ''}", test.line, "heuristic")

    if test.substantive:
        referenced = {
            node.id
            for assertion in test.substantive
            for node in ast.walk(assertion)
            if isinstance(node, ast.Name)
        }
        if referenced and referenced <= LOG_CAPTURE_NAMES:
            add("V15", "assertions only inspect captured log or stdout text", test.line)

    return out


# --------------------------------------------------------------------------
# heuristic analysis for non-python languages
# --------------------------------------------------------------------------


def match_block(text: str, open_index: int) -> int:
    """Index just past the brace matching the one at open_index, ignoring strings."""
    depth = 0
    index = open_index
    length = len(text)
    while index < length:
        char = text[index]
        if char in "\"'`":
            quote = char
            index += 1
            while index < length and text[index] != quote:
                index += 2 if text[index] == "\\" else 1
        elif text.startswith("//", index):
            index = text.find("\n", index)
            if index == -1:
                return length
        elif text.startswith("/*", index):
            index = text.find("*/", index)
            if index == -1:
                return length
            index += 1
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return length


def heuristic_blocks(text: str, language: str) -> list[tuple[str, int, str]]:
    pattern = TEST_DECLARATIONS.get(language)
    if pattern is None:
        return []
    blocks: list[tuple[str, int, str]] = []
    for match in pattern.finditer(text):
        opening = text.find("{", match.end() - 1)
        if opening == -1:
            continue
        end = match_block(text, opening)
        name = match.group("name")
        line = text.count("\n", 0, match.start()) + 1
        blocks.append((name, line, text[opening:end]))
    return blocks


def scan_heuristic(path: pathlib.Path, language: str) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    assert_token = ASSERT_TOKENS[language]
    mock_token = MOCK_TOKENS[language]
    results: list[dict[str, Any]] = []

    for name, line, body in heuristic_blocks(text, language):
        def add(detector: str, evidence: str) -> None:
            results.append(
                finding(
                    file=str(path),
                    test=name,
                    detector=detector,
                    evidence=evidence,
                    line=line,
                    confidence="heuristic",
                )
            )

        has_assert = bool(assert_token.search(body))
        has_mock = bool(mock_token.search(body))
        has_snapshot = bool(SNAPSHOT_TOKENS.search(body))

        declaration_line = text.splitlines()[line - 1] if line <= len(text.splitlines()) else ""
        if SKIP_TOKENS.search(declaration_line) and not TICKET.search(declaration_line):
            add("V9", f"skipped with no linked ticket: {declaration_line.strip()[:120]}")

        if not (has_assert or has_mock or has_snapshot):
            if PRINT_TOKENS.search(body):
                add("V10", "no assertion token; the only observable effect is a print call")
            else:
                add("V1", "no assertion token found in the block")
            continue

        tautology = TAUTOLOGY_TOKENS.search(body)
        if tautology:
            add("V2", tautology.group(0))

        if has_mock and not has_assert:
            add("V3", "only mock-interaction assertions found")

        if has_snapshot and not has_assert and not has_mock:
            add("V6", "the only assertion is a snapshot comparison")

        swallow = SWALLOW_TOKENS.search(body)
        if swallow and (has_assert or has_mock):
            add("V4", f"empty catch swallows the assertion: {swallow.group(0)[:80]}")

        throws = EMPTY_THROWS_TOKENS.search(body)
        if throws:
            add("V5", throws.group(0)[:120])

    return results


# --------------------------------------------------------------------------
# scan
# --------------------------------------------------------------------------


def iter_test_files(targets: list[str]) -> list[pathlib.Path]:
    found: list[pathlib.Path] = []
    for target in targets:
        path = pathlib.Path(target)
        if path.is_file():
            found.append(path)
            continue
        if path.is_dir():
            candidates = [
                item
                for item in path.rglob("*")
                if item.is_file()
                and not any(part in SKIP_DIRS for part in item.parts)
                and item.suffix in LANGUAGE_BY_SUFFIX
                and TEST_FILE_HINT.search(str(item))
            ]
            found.extend(candidates)
            continue
        found.extend(
            item
            for item in pathlib.Path().glob(target)
            if item.is_file() and item.suffix in LANGUAGE_BY_SUFFIX
        )
    return sorted(set(found))


def cmd_scan(args: argparse.Namespace) -> int:
    files = iter_test_files(args.paths)
    if not files:
        raise FalsifyError(f"no test files matched: {args.paths}")

    findings: list[dict[str, Any]] = []
    for path in files:
        language = LANGUAGE_BY_SUFFIX.get(path.suffix)
        if language == "python":
            findings.extend(scan_python(path))
        elif language in TEST_DECLARATIONS:
            findings.extend(scan_heuristic(path, language))

    if args.detector:
        wanted = set(args.detector)
        findings = [item for item in findings if item["detector"] in wanted]
    if args.min_severity:
        order = ["low", "medium", "high", "critical"]
        floor = order.index(args.min_severity)
        findings = [item for item in findings if order.index(item["severity"]) >= floor]

    for item in findings:
        print(json.dumps(item, sort_keys=True))

    flagged = sorted({(item["file"], item["test"]) for item in findings})
    print(
        f"scanned {len(files)} file(s); {len(findings)} finding(s) across {len(flagged)} test(s)",
        file=sys.stderr,
    )
    return 1 if findings else 0


# --------------------------------------------------------------------------
# attribute
# --------------------------------------------------------------------------

ATTRIBUTING_ENGINES = {"pit", "stryker", "custom"}


def parse_pit_matrix(text: str) -> dict[str, dict[str, list[str]]]:
    import xml.etree.ElementTree as ET

    per_test: dict[str, dict[str, list[str]]] = {}
    for mutation in ET.fromstring(text).iter("mutation"):
        key = "{}:{}:{}:{}".format(
            mutation.findtext("mutatedClass", "?"),
            mutation.findtext("lineNumber", "?"),
            mutation.findtext("mutator", "?"),
            mutation.findtext("index", "?"),
        )
        killing = split_tests(mutation.findtext("killingTests", ""))
        killing += split_tests(mutation.findtext("killingTest", ""))
        succeeding = split_tests(mutation.findtext("succeedingTests", ""))
        for test in set(killing) | set(succeeding):
            entry = per_test.setdefault(test, {"covered": [], "killed": []})
            entry["covered"].append(key)
            if test in killing:
                entry["killed"].append(key)
    return per_test


def split_tests(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.replace(",", "|").split("|") if item.strip()]


def parse_stryker_matrix(payload: dict[str, Any]) -> dict[str, dict[str, list[str]]]:
    names: dict[str, str] = {}
    for entry in (payload.get("testFiles") or {}).values():
        for test in entry.get("tests", []):
            names[str(test.get("id"))] = str(test.get("name") or test.get("id"))

    per_test: dict[str, dict[str, list[str]]] = {}
    for path, entry in (payload.get("files") or {}).items():
        for mutant in entry.get("mutants", []):
            key = str(mutant.get("id") or f"{path}:{mutant.get('mutatorName')}")
            covered = [str(item) for item in (mutant.get("coveredBy") or [])]
            killed = [str(item) for item in (mutant.get("killedBy") or [])]
            for test in set(covered) | set(killed):
                bucket = per_test.setdefault(names.get(test, test), {"covered": [], "killed": []})
                bucket["covered"].append(key)
                if test in killed:
                    bucket["killed"].append(key)
    return per_test


def cmd_attribute(args: argparse.Namespace) -> int:
    if args.poison:
        return attribute_by_poison(args)

    if args.engine not in ATTRIBUTING_ENGINES:
        raise FalsifyError(
            f"{args.engine} cannot attribute mutants to individual tests; "
            "re-run with --poison and a spec file. See references/attribution.md"
        )
    if not args.results:
        raise FalsifyError("--results is required for attribution mode")

    text = pathlib.Path(args.results).read_text(encoding="utf-8")
    if args.engine == "pit":
        per_test = parse_pit_matrix(text)
    elif args.engine == "stryker":
        per_test = parse_stryker_matrix(json.loads(text))
    else:
        per_test = {
            name: {"covered": list(entry.get("covered", [])), "killed": list(entry.get("killed", []))}
            for name, entry in json.loads(text).items()
        }

    rows = []
    for name, entry in sorted(per_test.items()):
        covered = len(set(entry["covered"]))
        killed = len(set(entry["killed"]))
        if covered == 0:
            status = "no_coverage"
        elif killed == 0:
            status = "vacuous"
        else:
            status = "discriminating"
        rows.append({"test": name, "covered": covered, "killed": killed, "status": status})

    vacuous = [row for row in rows if row["status"] == "vacuous"]
    payload = {
        "mode": "attribution",
        "engine": args.engine,
        "tests": len(rows),
        "vacuous": len(vacuous),
        "no_coverage": sum(1 for row in rows if row["status"] == "no_coverage"),
        "rows": rows,
    }
    if args.status_file or args.status_cmd:
        statuses = engines.read_statuses(
            args.engine,
            status_file=args.status_file,
            status_cmd=args.status_cmd,
            use_shell=args.shell,
        )
        payload["suite_summary"] = engines.summarise(statuses)

    checks = [
        verdict.check(
            "attribution_available",
            bool(rows),
            f"{len(rows)} test(s) attributed",
        ),
        verdict.check(
            "no_vacuous_tests",
            not vacuous,
            f"{len(vacuous)} test(s) kill nothing they cover",
        ),
    ]
    return verdict.emit(payload, checks)


def attribute_by_poison(args: argparse.Namespace) -> int:
    if not args.spec:
        raise FalsifyError("--poison requires --spec pointing at a JSON injection plan")
    spec = json.loads(pathlib.Path(args.spec).read_text(encoding="utf-8"))
    test_cmd = args.test_cmd or spec.get("test_cmd")
    if not test_cmd:
        raise FalsifyError("--test-cmd is required, or set test_cmd in the spec")
    injections = spec.get("injections") or []
    if not injections:
        raise FalsifyError("the spec declares zero injections; an empty poison run always passes")

    cold_bytecode_cache()
    code, _ = proc.run(test_cmd, use_shell=args.shell, cwd=args.cwd, timeout=args.timeout)
    checks = [verdict.check("green_before_poison", code == 0, f"test exit {code}")]

    results = []
    for injection in injections:
        cold_bytecode_cache()
        result = probe.probe_patch(
            target_file=injection["file"],
            find=injection["find"],
            replace=injection["replace"],
            artifact_cmd=test_cmd,
            expect="fail",
            use_shell=args.shell,
            cwd=args.cwd,
            timeout=args.timeout,
        )
        results.append(
            {
                "label": injection.get("label", injection["find"][:60]),
                "detected": result.ok,
                "artifact_exit": result.artifact_exit,
                "injected": result.injected,
            }
        )

    detected = [item for item in results if item["detected"]]
    checks.append(
        verdict.check(
            "discriminating",
            bool(detected),
            f"{len(detected)}/{len(results)} injections were detected by this test",
        )
    )
    payload = {
        "mode": "poison",
        "test": spec.get("test", "<unnamed>"),
        "test_cmd": test_cmd,
        "status": "discriminating" if detected else "vacuous",
        "injections": results,
    }
    return verdict.emit(payload, checks)


# --------------------------------------------------------------------------
# guard
# --------------------------------------------------------------------------


def excise_python(source: str, test_name: str) -> tuple[str, int, int]:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == test_name:
            start = min([node.lineno] + [dec.lineno for dec in node.decorator_list])
            end = node.end_lineno or node.lineno
            lines = source.splitlines(keepends=True)
            return "".join(lines[: start - 1] + lines[end:]), start, end
    raise FalsifyError(f"test {test_name!r} not found in the file")


def excise_braced(source: str, test_name: str, language: str) -> tuple[str, int, int]:
    for name, line, body in heuristic_blocks(source, language):
        if name != test_name:
            continue
        start_index = source.find(body)
        head = source.rfind("\n", 0, source.rfind(body[:40], 0, start_index + 40)) + 1
        end_index = start_index + len(body)
        tail = source.find("\n", end_index)
        tail = len(source) if tail == -1 else tail + 1
        return source[:head] + source[tail:], line, source.count("\n", 0, end_index) + 1
    raise FalsifyError(f"test {test_name!r} not found in the file")


def read_coverage(path: pathlib.Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    totals = payload.get("totals")
    if not isinstance(totals, dict):
        raise FalsifyError(f"{path} is not a coverage.py JSON report (no 'totals' key)")
    branches = totals.get("num_branches") or 0
    branch_pct = (
        round(100.0 * (totals.get("covered_branches") or 0) / branches, 4) if branches else None
    )
    executed = {
        name: set(entry.get("executed_lines") or [])
        for name, entry in (payload.get("files") or {}).items()
    }
    return {
        "line_pct": float(totals.get("percent_covered", 0.0)),
        "branch_pct": branch_pct,
        "num_branches": branches,
        "executed": executed,
    }


def unique_lines(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    lost: list[str] = []
    for name, lines in before["executed"].items():
        dropped = sorted(lines - after["executed"].get(name, set()))
        lost.extend(f"{name}:{number}" for number in dropped[:20])
    return lost[:40]


def cmd_guard(args: argparse.Namespace) -> int:
    path = pathlib.Path(args.test_file)
    if not path.is_file():
        raise FalsifyError(f"no such file: {path}")
    language = LANGUAGE_BY_SUFFIX.get(path.suffix)
    if language is None:
        raise FalsifyError(f"unsupported file type: {path.suffix}")

    original_bytes = path.read_bytes()
    source = original_bytes.decode("utf-8")

    coverage_before: dict[str, Any] | None = None
    cold_bytecode_cache()
    if args.coverage_cmd:
        code, _ = proc.run(args.coverage_cmd, use_shell=args.shell, cwd=args.cwd, timeout=args.timeout)
        if code != 0:
            raise FalsifyError(f"baseline coverage command failed with exit {code}")
        coverage_before = read_coverage(pathlib.Path(args.coverage_json))

    score_before: float | None = None
    if args.engine and (args.status_file or args.status_cmd):
        score_before = engines.summarise(
            engines.read_statuses(
                args.engine,
                status_file=args.status_file,
                status_cmd=args.status_cmd,
                use_shell=args.shell,
            )
        )["score"]

    if language == "python":
        reduced, start, end = excise_python(source, args.test)
    else:
        reduced, start, end = excise_braced(source, args.test, language)

    checks: list[dict[str, Any]] = []
    coverage_after: dict[str, Any] | None = None
    score_after: float | None = None
    suite_exit = -1
    try:
        cold_bytecode_cache()
        path.write_text(reduced, encoding="utf-8")
        suite_exit, _ = proc.run(
            args.suite_cmd, use_shell=args.shell, cwd=args.cwd, timeout=args.timeout
        )
        if args.coverage_cmd:
            proc.run(args.coverage_cmd, use_shell=args.shell, cwd=args.cwd, timeout=args.timeout)
            coverage_after = read_coverage(pathlib.Path(args.coverage_json))
        if args.mutation_cmd:
            proc.run(args.mutation_cmd, use_shell=args.shell, cwd=args.cwd, timeout=args.timeout)
        if args.engine and (args.status_file or args.status_cmd):
            score_after = engines.summarise(
                engines.read_statuses(
                    args.engine,
                    status_file=args.status_file,
                    status_cmd=args.status_cmd,
                    use_shell=args.shell,
                )
            )["score"]
    finally:
        path.write_bytes(original_bytes)

    restored = path.read_bytes() == original_bytes
    checks.append(verdict.check("tree_restored", restored, f"{path} byte-identical after the guard"))
    checks.append(verdict.check("suite_green", suite_exit == 0, f"suite exit {suite_exit}"))

    lost: list[str] = []
    if coverage_before is None:
        checks.append(
            verdict.check(
                "coverage_not_decreased",
                False,
                "no --coverage-cmd supplied; the guard cannot clear a deletion without it",
            )
        )
    else:
        assert coverage_after is not None
        line_ok = coverage_after["line_pct"] >= coverage_before["line_pct"]
        branch_ok = (
            coverage_before["branch_pct"] is None
            or coverage_after["branch_pct"] is None
            or coverage_after["branch_pct"] >= coverage_before["branch_pct"]
        )
        if not line_ok:
            lost = unique_lines(coverage_before, coverage_after)
        checks.append(
            verdict.check(
                "coverage_not_decreased",
                line_ok and branch_ok,
                "line {:.4f}->{:.4f} branch {}->{}".format(
                    coverage_before["line_pct"],
                    coverage_after["line_pct"],
                    coverage_before["branch_pct"],
                    coverage_after["branch_pct"],
                ),
            )
        )

    if score_before is None:
        checks.append(
            verdict.check(
                "mutation_not_decreased",
                True,
                "no mutation results supplied; guard cleared on suite and coverage only",
            )
        )
    else:
        checks.append(
            verdict.check(
                "mutation_not_decreased",
                (score_after or 0.0) >= score_before,
                f"score {score_before} -> {score_after}",
            )
        )

    accepted = all(entry["ok"] for entry in checks)
    payload = {
        "test": args.test,
        "file": str(path),
        "lines_removed": [start, end],
        "verdict": "DELETE" if accepted else "REPAIR",
        "uniquely_covered_lines": lost,
        "coverage_before": None if coverage_before is None else coverage_before["line_pct"],
        "coverage_after": None if coverage_after is None else coverage_after["line_pct"],
        "mutation_score_before": score_before,
        "mutation_score_after": score_after,
    }
    return verdict.emit(payload, checks)


# --------------------------------------------------------------------------
# cli
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vacuity.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--shell", action="store_true", help="Run commands through a shell.")
    parser.add_argument("--cwd", help="Working directory for every command.")
    parser.add_argument("--timeout", type=int, default=900)
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="Static vacuity detectors.")
    scan.add_argument("paths", nargs="+")
    scan.add_argument("--detector", action="append", choices=sorted(DETECTORS))
    scan.add_argument("--min-severity", choices=["low", "medium", "high", "critical"])
    scan.set_defaults(func=cmd_scan)

    attribute = sub.add_parser("attribute", help="Per-test mutation attribution.")
    attribute.add_argument("--engine", choices=engines.ENGINES, default="custom")
    attribute.add_argument("--results", help="Attribution report: PIT XML, Stryker JSON, or custom JSON.")
    attribute.add_argument("--status-file", help="Aggregate mutation results, for the suite summary.")
    attribute.add_argument("--status-cmd", help="Command printing aggregate mutation results.")
    attribute.add_argument("--poison", action="store_true", help="Use the injection fallback.")
    attribute.add_argument("--spec", help="JSON injection plan for --poison.")
    attribute.add_argument("--test-cmd", help="Command running only the test under audit.")
    attribute.set_defaults(func=cmd_attribute)

    guard = sub.add_parser("guard", help="The three-part deletion guard.")
    guard.add_argument("--test-file", required=True)
    guard.add_argument("--test", required=True)
    guard.add_argument("--suite-cmd", required=True)
    guard.add_argument("--coverage-cmd", help="Command that regenerates the coverage JSON report.")
    guard.add_argument("--coverage-json", default="coverage.json")
    guard.add_argument("--mutation-cmd")
    guard.add_argument("--engine", choices=engines.ENGINES)
    guard.add_argument("--status-file")
    guard.add_argument("--status-cmd")
    guard.set_defaults(func=cmd_guard)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except FalsifyError as exc:
        print(f"vacuity error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
