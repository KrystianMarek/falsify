#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Fail-to-pass filter for regression witnesses.

A candidate regression test is only fit to propose when all five assurances
below hold, each established by checking out real trees and running the test,
never by an agent asserting it:

  1. buildable     the test collects/compiles in an isolated worktree
  2. fails_before  the test fails on the pre-fix tree, with the expected error
                   class, not with an import or collection error
  3. passes_after  the same test passes on the fixed tree
  4. non_flaky     N consecutive runs on both trees agree, plus a reseeded run
  5. attributable  git bisect run converges on exactly the fix commit

Subcommands:

  plan     resolve the pre-fix ref and describe the proposed experiment
  verify   run the assurances for one candidate test

Exit code is 0 when the candidate is accepted, 1 when it is rejected, and 2 when
the environment or the inputs make a verdict impossible. Stdout carries a JSON
verdict; human-readable progress goes to stderr.

Only the standard library and the vendored `_falsify` helpers are used, so this
runs in any repository toolchain.
"""

from __future__ import annotations

import argparse
import atexit
import contextlib
import json
import os
import pathlib
import re
import shlex
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterator

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from _falsify import proc, verdict
from _falsify.errors import FalsifyError
from _falsify.rerun import rerun

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
EXCERPT_LIMIT = 500

# Failure signatures that mean the pre-fix run never reached the behaviour under
# test. A test that "fails" on the old tree because a symbol did not exist yet
# witnesses the checkout, not the bug.
CHECKOUT_SIGNATURES: tuple[tuple[str, str], ...] = (
    ("module-not-found", r"ModuleNotFoundError"),
    ("import-error", r"\bImportError\b"),
    ("missing-package", r"cannot find package|no required module provides package"),
    ("missing-module", r"no such module|[Cc]annot find module|unresolved import"),
    ("missing-symbol", r"error: cannot find|undefined: |cannot be resolved"),
    ("name-error", r"NameError: name .* is not defined|ReferenceError: .* is not defined"),
    ("attribute-error", r"AttributeError: module .* has no attribute"),
    ("syntax-error", r"\bSyntaxError\b|\bIndentationError\b"),
    ("compile-error", r"error\[E\d{4}\]|error TS\d+|COMPILATION ERROR|build failed"),
    (
        "collection-error",
        r"errors? during collection|ERROR collecting|INTERNALERROR"
        r"|Failed to load|Test suite failed to run",
    ),
    (
        "no-tests-ran",
        r"no tests ran|0 tests? ran|testing: warning: no tests to run"
        r"|No tests found|No test files found"
        r"|must contain at least one test|No tests were executed",
    ),
)

# POSIX ERE subset of the signatures above, for the generated bisect runner.
# grep -E has no \b, \d, or non-capturing groups.
BISECT_SKIP_ERE = "|".join(
    (
        "ModuleNotFoundError",
        "ImportError",
        "SyntaxError",
        "cannot find package",
        "no such module",
        "unresolved import",
        "error: cannot find",
        "undefined: ",
        "cannot be resolved",
        "COMPILATION ERROR",
        "errors during collection",
        "ERROR collecting",
        "no tests ran",
        "no tests to run",
        "No tests found",
    )
)

TEST_DIR_NAMES = {"test", "tests", "spec", "specs", "__tests__", "testdata", "e2e", "it"}
TEST_FILE_RE = re.compile(
    r"(^test_.*\.py$|_test\.(py|go|rb|ts|js)$|\.(test|spec)\.[jt]sx?$"
    r"|Test\.java$|Tests\.java$|Test\.kt$|Tests\.cs$|_test\.exs$)"
)
FIXTURE_HINT_RE = re.compile(r"(conftest\.py|fixtures?/|factor(y|ies)|helpers?/|testutil|test_util)")

_LEASES: list[tuple[Path, Path, Path]] = []


# ---------------------------------------------------------------- git plumbing


def _git(repo: Path, *args: str, timeout: int | None = None) -> tuple[int, str]:
    command = " ".join(shlex.quote(part) for part in ("git", "-C", str(repo), *args))
    return proc.run(command, timeout=timeout)


def _repo_root(given: str | None) -> Path:
    start = Path(given).expanduser() if given else Path.cwd()
    code, out = _git(start, "rev-parse", "--show-toplevel")
    if code != 0:
        raise FalsifyError(f"not inside a git repository: {start}")
    for line in out.splitlines():
        candidate = Path(line.strip())
        if candidate.is_dir():
            return candidate.resolve()
    raise FalsifyError(f"could not resolve the repository root from {start}")


def _rev_parse(repo: Path, ref: str) -> str:
    code, out = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    for token in out.split():
        if SHA_RE.match(token):
            return token
    raise FalsifyError(f"{ref!r} does not resolve to a commit (git exit {code})")


def _squash_marker(message: str) -> str | None:
    if "Squashed commit of the following" in message:
        return "message carries a 'Squashed commit of the following' header"
    lines = message.strip().splitlines()
    if lines and re.search(r"\(#\d+\)\s*$", lines[0]):
        bullets = sum(1 for line in lines[1:] if line.lstrip().startswith("* "))
        if bullets >= 2:
            return f"pull-request subject with {bullets} squashed bullet points"
    return None


def _resolve_base(repo: Path, fix_ref: str, explicit: str | None) -> tuple[str, str]:
    if explicit:
        return _rev_parse(repo, explicit), f"explicit --base-ref {explicit}"

    fix_sha = _rev_parse(repo, fix_ref)
    code, out = _git(repo, "rev-list", "--parents", "-n", "1", fix_sha)
    if code != 0:
        raise FalsifyError(f"cannot read the parents of {fix_ref!r}")
    parents = [token for token in out.split() if SHA_RE.match(token)][1:]

    if not parents:
        raise FalsifyError(
            f"{fix_ref!r} is a root commit, so there is no pre-fix tree. "
            "Pass --base-ref explicitly."
        )
    if len(parents) > 1:
        raise FalsifyError(
            f"{fix_ref!r} is a merge commit with {len(parents)} parents, so the pre-fix "
            "tree is ambiguous. Pass --base-ref explicitly, naming the commit you have "
            "confirmed still reproduces the bug."
        )

    marker = _squash_marker(_git(repo, "log", "-1", "--format=%B", fix_sha)[1])
    if marker:
        raise FalsifyError(
            f"{fix_ref!r} looks squashed ({marker}), so its first parent is not "
            "guaranteed to be the buggy tree. Pass --base-ref explicitly after "
            "confirming which commit still reproduces the bug."
        )
    return parents[0], "first parent of the fix commit"


# ------------------------------------------------------------------ worktrees


def _release(lease: tuple[Path, Path, Path]) -> None:
    repo, tree, parent = lease
    with contextlib.suppress(ValueError):
        _LEASES.remove(lease)
    _git(repo, "worktree", "remove", "--force", str(tree))
    shutil.rmtree(parent, ignore_errors=True)
    _git(repo, "worktree", "prune")


def _release_all() -> None:
    while _LEASES:
        _release(_LEASES[-1])


atexit.register(_release_all)


@contextlib.contextmanager
def _worktree(repo: Path, ref: str, tag: str) -> Iterator[Path]:
    parent = Path(tempfile.mkdtemp(prefix=f"witness-{tag}-"))
    tree = parent / "tree"
    code, out = _git(repo, "worktree", "add", "--detach", str(tree), ref)
    if code != 0:
        shutil.rmtree(parent, ignore_errors=True)
        raise FalsifyError(f"git worktree add failed for {ref}: {out.strip()[:300]}")
    lease = (repo, tree, parent)
    _LEASES.append(lease)
    try:
        yield tree
    finally:
        _release(lease)


def _relpath(repo: Path, given: str) -> str:
    path = Path(given).expanduser()
    absolute = path if path.is_absolute() else (Path.cwd() / path)
    try:
        return str(absolute.resolve().relative_to(repo))
    except ValueError as exc:
        raise FalsifyError(f"{given!r} is outside the repository {repo}") from exc


def _plant(repo: Path, relpaths: list[str], tree: Path) -> None:
    for rel in relpaths:
        source = repo / rel
        if not source.is_file():
            raise FalsifyError(f"{rel} is not a file in the working tree")
        target = tree / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


# -------------------------------------------------------------- classification


def _is_test_path(relpath: str) -> bool:
    parts = Path(relpath).parts
    if any(part.lower() in TEST_DIR_NAMES for part in parts[:-1]):
        return True
    return bool(TEST_FILE_RE.search(parts[-1]))


def _plain(text: str) -> str:
    return ANSI_RE.sub("", text)


def _signature_hits(text: str) -> list[str]:
    return [label for label, pattern in CHECKOUT_SIGNATURES if re.search(pattern, text, re.M)]


def _excerpt(text: str) -> str:
    body = text.strip()
    if len(body) <= EXCERPT_LIMIT:
        return body
    return "..." + body[-EXCERPT_LIMIT:]


def _repeat(
    command: str,
    *,
    cwd: Path,
    expect: str,
    first_exit: int,
    args: argparse.Namespace,
) -> tuple[bool, list[int], str]:
    extra = max(0, args.repeats - 1)
    if not extra and not args.reseed_arg:
        agreed = (first_exit == 0) if expect == "pass" else (first_exit != 0)
        return agreed, [first_exit], "single run only (--repeats 1, no --reseed-arg)"
    result = rerun(
        command,
        repeats=extra,
        reseed_arg=args.reseed_arg,
        use_shell=args.shell,
        cwd=str(cwd),
        timeout=args.timeout,
        expect=expect,
    )
    exits = [first_exit, *list(result.exits)]
    agreed = (first_exit == 0) if expect == "pass" else (first_exit != 0)
    return (agreed and bool(result.ok)), exits, result.detail


# ----------------------------------------------------------------- assurance 5


def _bisect_runner(tree: Path, relpaths: list[str], repo: Path, test_cmd: str) -> Path:
    log = tree.parent / "bisect-step.log"
    copies = "\n".join(
        "mkdir -p {} && cp -f -- {} {}".format(
            shlex.quote(str((tree / rel).parent)),
            shlex.quote(str(repo / rel)),
            shlex.quote(str(tree / rel)),
        )
        for rel in relpaths
    )
    removals = " ".join(shlex.quote(str(tree / rel)) for rel in relpaths)
    # git bisect start <bad=fix> <good=base> makes "bad" mean "the bug is gone",
    # so the runner inverts the test result: a passing test marks the commit bad
    # and the first bad commit is the fix.
    script = f"""#!/bin/sh
set -u
cleanup() {{
    rm -f -- {removals}
    git -C {shlex.quote(str(tree))} checkout -- . >/dev/null 2>&1 || true
}}
trap cleanup EXIT
{copies}
cd {shlex.quote(str(tree))} || exit 125
{test_cmd} >{shlex.quote(str(log))} 2>&1
rc=$?
if grep -Eq {shlex.quote(BISECT_SKIP_ERE)} {shlex.quote(str(log))}; then
    exit 125
fi
if [ "$rc" -eq 0 ]; then
    exit 1
fi
exit 0
"""
    runner = tree.parent / "bisect-run.sh"
    runner.write_text(script, encoding="utf-8")
    runner.chmod(runner.stat().st_mode | stat.S_IXUSR)
    return runner


def _run_bisect(
    repo: Path,
    fix_sha: str,
    base_sha: str,
    relpaths: list[str],
    args: argparse.Namespace,
) -> dict[str, Any]:
    info: dict[str, Any] = {"ran": True, "first_bad": None, "expected": fix_sha, "ok": False}
    with _worktree(repo, fix_sha, "bisect") as tree:
        runner = _bisect_runner(tree, relpaths, repo, args.test_cmd)
        try:
            code, out = _git(tree, "bisect", "start", fix_sha, base_sha)
            if code != 0:
                info["detail"] = f"git bisect start failed: {out.strip()[:300]}"
                return info
            _, out = _git(tree, "bisect", "run", str(runner), timeout=args.bisect_timeout)
        finally:
            _git(tree, "bisect", "reset")
    match = re.search(r"([0-9a-f]{40}) is the first bad commit", out)
    info["first_bad"] = match.group(1) if match else None
    info["ok"] = info["first_bad"] == fix_sha
    info["detail"] = _excerpt(out)
    return info


# ----------------------------------------------------------------- subcommands


def cmd_plan(args: argparse.Namespace) -> int:
    repo = _repo_root(args.repo)
    fix_sha = _rev_parse(repo, args.fix_ref)
    base_sha, resolution = _resolve_base(repo, args.fix_ref, args.base_ref)

    code, out = _git(repo, "diff", "--name-only", f"{base_sha}..{fix_sha}")
    if code != 0:
        raise FalsifyError(f"cannot diff {base_sha[:12]}..{fix_sha[:12]}")
    changed = sorted({line.strip() for line in out.splitlines() if line.strip()})
    tests = [path for path in changed if _is_test_path(path)]
    source = [path for path in changed if path not in tests]
    message = _git(repo, "log", "-1", "--format=%B", fix_sha)[1]

    warnings: list[str] = []
    if not source:
        warnings.append(
            "the fix commit changed no non-test files, so there may be no behaviour "
            "change to witness"
        )
    if tests:
        warnings.append(
            "the fix commit also changed test files ({}); anything the candidate "
            "depends on from them must be passed with --also-copy".format(", ".join(tests[:5]))
        )
    fixtures = [path for path in changed if FIXTURE_HINT_RE.search(path)]
    if fixtures:
        warnings.append(
            "the fix commit touched harness or fixture files ({}); the pre-fix tree may "
            "not be able to run the candidate at all".format(", ".join(fixtures[:5]))
        )
    if "This reverts commit" in message:
        warnings.append(
            "the fix commit is a revert; confirm the bug was present in the parent "
            "rather than reintroduced later"
        )
    if len(changed) > 20:
        warnings.append(
            f"{len(changed)} files changed; a fix this wide is usually several changes, "
            "and the witness will not attribute cleanly"
        )

    payload = {
        "repo": str(repo),
        "fix_ref": fix_sha,
        "fix_ref_given": args.fix_ref,
        "base_ref": base_sha,
        "base_resolution": resolution,
        "subject": message.strip().splitlines()[0] if message.strip() else "",
        "changed": {"source": source, "test": tests},
        "warnings": warnings,
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    repo = _repo_root(args.repo)
    fix_sha = _rev_parse(repo, args.fix_ref)
    base_sha, resolution = _resolve_base(repo, args.fix_ref, args.base_ref)
    if fix_sha == base_sha:
        raise FalsifyError("--fix-ref and --base-ref resolve to the same commit")

    relpaths = [_relpath(repo, args.test_file)]
    relpaths += [_relpath(repo, path) for path in (args.also_copy or [])]
    for rel in relpaths:
        if not (repo / rel).is_file():
            raise FalsifyError(f"{rel} is not a file in the working tree")

    checks: list[dict[str, Any]] = []
    bisect: dict[str, Any] = {
        "ran": False,
        "first_bad": None,
        "expected": fix_sha,
        "ok": None,
        "detail": "not requested; pass --bisect to run assurance 5",
    }

    with _worktree(repo, fix_sha, "after") as after_tree:
        _plant(repo, relpaths, after_tree)

        if args.collect_cmd:
            code, out = proc.run(
                args.collect_cmd, use_shell=args.shell, cwd=str(after_tree), timeout=args.timeout
            )
            buildable = (code == 0, f"collect exit {code} on the fixed tree")
            if code != 0:
                buildable = (False, f"collect exit {code}: {_excerpt(out)}")
        else:
            buildable = (True, "no --collect-cmd supplied; folded into passes_after")

        after_exit, _ = proc.run(
            args.test_cmd, use_shell=args.shell, cwd=str(after_tree), timeout=args.timeout
        )
        after_ok, after_exits, after_detail = _repeat(
            args.test_cmd, cwd=after_tree, expect="pass", first_exit=after_exit, args=args
        )

    with _worktree(repo, base_sha, "before") as before_tree:
        _plant(repo, relpaths, before_tree)
        before_exit, raw_before = proc.run(
            args.test_cmd, use_shell=args.shell, cwd=str(before_tree), timeout=args.timeout
        )
        before_out = _plain(raw_before)
        before_ok, before_exits, before_detail = _repeat(
            args.test_cmd, cwd=before_tree, expect="fail", first_exit=before_exit, args=args
        )

    hits = _signature_hits(before_out)
    if args.expect_error:
        matched = before_exit != 0 and bool(re.search(args.expect_error, before_out, re.M))
        if before_exit == 0:
            fails_before = (False, "the test passed on the pre-fix tree, so it does not witness the bug")
        elif not matched:
            fails_before = (
                False,
                f"failed (exit {before_exit}) but the output does not match "
                f"--expect-error {args.expect_error!r}",
            )
        else:
            note = f"; also carries checkout signatures {hits}" if hits else ""
            fails_before = (True, f"failed (exit {before_exit}) matching --expect-error{note}")
    else:
        matched = before_exit != 0 and not hits
        if before_exit == 0:
            fails_before = (False, "the test passed on the pre-fix tree, so it does not witness the bug")
        elif hits:
            fails_before = (
                False,
                f"failed (exit {before_exit}) with checkout signatures {hits}: the test "
                "witnessed the checkout, not the bug. Copy what it needs with --also-copy, "
                "or rewrite it against the public surface that existed pre-fix.",
            )
        else:
            fails_before = (
                True,
                f"failed (exit {before_exit}) with no checkout signature "
                "(no --expect-error supplied; deny-list applied)",
            )

    if args.bisect:
        bisect = _run_bisect(repo, fix_sha, base_sha, relpaths, args)

    checks.append(verdict.check("buildable", *buildable))
    checks.append(verdict.check("fails_before", *fails_before))
    checks.append(verdict.check("passes_after", after_exit == 0, f"test exit {after_exit} on the fixed tree"))
    checks.append(
        verdict.check(
            "non_flaky",
            after_ok and before_ok,
            f"fixed tree exits {after_exits} ({after_detail}); "
            f"pre-fix tree exits {before_exits} ({before_detail})",
        )
    )
    checks.append(
        verdict.check(
            "attributable",
            True if not args.bisect else bool(bisect["ok"]),
            bisect.get("detail", "") if not args.bisect else
            f"first bad commit {bisect['first_bad']}, expected {fix_sha}",
        )
    )

    payload = {
        "test_file": relpaths[0],
        "fix_ref": fix_sha,
        "base_ref": base_sha,
        "base_resolution": resolution,
        "before": {
            "exit": before_exit,
            "matched_expected_error": matched,
            "checkout_signatures": hits,
            "excerpt": _excerpt(before_out),
        },
        "after": {"exit": after_exit},
        "bisect": bisect,
    }
    return verdict.emit(payload, checks)


# --------------------------------------------------------------------- wiring


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="witness.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--repo", help="Path inside the repository. Defaults to the current directory.")
    parser.add_argument("--fix-ref", default="HEAD", help="The commit that fixes the bug.")
    parser.add_argument("--base-ref", help="The pre-fix commit. Required when it cannot be derived.")
    parser.add_argument("--shell", action="store_true", help="Run commands through a shell.")
    parser.add_argument("--timeout", type=int, default=900, help="Per-run timeout in seconds.")

    sub = parser.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="Resolve the pre-fix ref and describe the experiment.")
    plan.set_defaults(func=cmd_plan)

    verify = sub.add_parser("verify", help="Run the five assurances for one candidate test.")
    verify.add_argument("--test-file", required=True, help="The candidate test file, repository-relative.")
    verify.add_argument("--test-cmd", required=True, help="Command running only this test, from the tree root.")
    verify.add_argument("--collect-cmd", help="Collection-only command, for example pytest --collect-only.")
    verify.add_argument(
        "--also-copy",
        action="append",
        metavar="PATH",
        help="Additional new file to plant into both worktrees. Repeatable.",
    )
    verify.add_argument("--repeats", type=int, default=3, help="Consecutive runs per tree.")
    verify.add_argument("--reseed-arg", help="Extra argument forcing a different order or seed, run once per tree.")
    verify.add_argument(
        "--expect-error",
        help="Regex the pre-fix failure output must match. Without it a deny-list of "
        "checkout-failure signatures is applied instead.",
    )
    verify.add_argument("--bisect", action="store_true", help="Run assurance 5. Slow; off by default.")
    verify.add_argument("--bisect-timeout", type=int, default=3600)
    verify.set_defaults(func=cmd_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if os.environ.get("WITNESS_DEBUG"):
        print(json.dumps(vars(args), default=str, indent=2), file=sys.stderr)
    try:
        return int(args.func(args))
    except FalsifyError as exc:
        print(f"witness error: {exc}", file=sys.stderr)
        return 2
    finally:
        _release_all()


if __name__ == "__main__":
    raise SystemExit(main())
