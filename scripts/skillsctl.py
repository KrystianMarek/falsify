#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""falsify skill distribution: vendoring, symlink farms, and installation.

This is deliberately not a format transpiler. Since the Agent Skills format
became a vendor-neutral open standard (https://agentskills.io/specification),
every supported agent consumes the identical SKILL.md directory. Only the scan
path differs, so the whole problem is path mapping plus one vendoring step.

Subcommands:

  vendor    copy skills/_shared/_falsify into every skill's scripts/
  link      rebuild the .agents/skills and plugin symlink farms
  check     CI drift gate; non-zero when anything is stale, missing or broken
  install   write skills into an agent's scan path, in this or another repo
  agents    print the agent path table
  lint      frontmatter and budget checks that skills-ref does not cover

Standard library only.
"""

from __future__ import annotations

import argparse
import filecmp
import hashlib
import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILLS = REPO / "skills"
SHARED = SKILLS / "_shared" / "_falsify"
VENDOR_DIRNAME = "_falsify"

#: Directories under skills/ that are not skills.
NOT_A_SKILL = {"_shared"}

#: Budgets. Sources: agentskills.io recommends SKILL.md under 500 lines; Codex
#: caps the whole skill listing at 8,000 characters when the context window is
#: unknown and truncates descriptions from the end; Claude Code caps a single
#: entry's description at 1,536 characters. 800 leaves headroom under both.
MAX_SKILL_LINES = 500
MAX_DESCRIPTION_CHARS = 800

#: Frontmatter keys the Agent Skills specification permits. A top-level
#: `version` is a vendor extension that makes skills-ref validate fail, so it
#: is rejected here too rather than discovered in CI.
SPEC_KEYS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}


@dataclass(frozen=True)
class Agent:
    key: str
    project: str | None
    user: str
    note: str = ""


#: Verified against each vendor's primary documentation, 2026-07.
AGENTS: dict[str, Agent] = {
    "universal": Agent("universal", ".agents/skills", "~/.agents/skills", "read by 9 agents"),
    "factory": Agent("factory", ".factory/skills", "~/.factory/skills", "also scans .agents/skills"),
    "claude": Agent("claude", ".claude/skills", "~/.claude/skills", "does NOT scan .agents/skills"),
    "cursor": Agent("cursor", ".cursor/skills", "~/.cursor/skills", "also scans .agents, .claude, .codex"),
    "codex": Agent("codex", ".agents/skills", "~/.agents/skills", ".agents is its only scan path"),
    "copilot": Agent("copilot", ".github/skills", "~/.copilot/skills", "also scans .agents and .claude"),
    "amp": Agent("amp", ".agents/skills", "~/.config/amp/skills"),
    "opencode": Agent("opencode", ".opencode/skills", "~/.config/opencode/skills"),
    "gemini": Agent("gemini", ".gemini/skills", "~/.gemini/skills", ".agents alias wins in-tier"),
    "windsurf": Agent("windsurf", ".windsurf/skills", "~/.codeium/windsurf/skills"),
    "hermes": Agent("hermes", None, "~/.hermes/skills", "or set skills.external_dirs in config.yaml"),
}

HERMES_SNIPPET = """\
# Add to ~/.hermes/config.yaml to consume falsify skills in place:
skills:
  external_dirs:
    - {path}
"""


def skill_dirs(root: Path = SKILLS) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(
        d
        for d in root.iterdir()
        if d.is_dir() and d.name not in NOT_A_SKILL and (d / "SKILL.md").is_file()
    )


def relative_link(link: Path, target: Path) -> str:
    return os.path.relpath(target.resolve(), link.parent.resolve())


# --------------------------------------------------------------------------
# vendoring


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    for chunk in sorted(p for p in path.rglob("*.py")):
        h.update(chunk.relative_to(path).as_posix().encode())
        h.update(chunk.read_bytes())
    return h.hexdigest()[:16]


def vendor(*, apply: bool) -> list[str]:
    """Copy the shared library into every skill that imports it.

    An installed skill directory must be self-contained, because it may be
    transported as a symlink, a copy, a zip or an npm tarball. Cross-directory
    imports break under at least one of those, so the shared code is vendored
    as real files and drift is caught by `check`.
    """
    problems: list[str] = []
    if not SHARED.is_dir():
        return [f"missing shared library: {SHARED}"]

    want = _digest(SHARED)
    for skill in skill_dirs():
        scripts = skill / "scripts"
        if not scripts.is_dir():
            continue
        if not _imports_falsify(scripts):
            dest = scripts / VENDOR_DIRNAME
            if dest.exists() and apply:
                shutil.rmtree(dest)
            continue

        dest = scripts / VENDOR_DIRNAME
        if dest.exists() and _digest(dest) == want:
            continue
        if not apply:
            problems.append(f"stale or missing vendored library: {dest.relative_to(REPO)}")
            continue
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(SHARED, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (dest / ".vendored").write_text(
            f"Generated by scripts/skillsctl.py vendor from skills/_shared/_falsify\n"
            f"digest {want}\nDo not edit here. Edit the canonical source and re-run vendor.\n",
            encoding="utf-8",
        )
    return problems


def _imports_falsify(scripts: Path) -> bool:
    for py in scripts.glob("*.py"):
        text = py.read_text(encoding="utf-8", errors="ignore")
        if "_falsify" in text:
            return True
    return False


# --------------------------------------------------------------------------
# symlink farms


def farms() -> dict[Path, tuple[Path, bool]]:
    """Map each farm directory to (skills root, force_copy).

    The .agents/skills farm uses symlinks: it lives in the same repo and
    git preserves symlinks, so a clone or submodule yields working links.

    The plugins/falsify/skills farm uses real copies: Droid copies only the
    plugin directory into its cache, so relative symlinks pointing outside
    that directory would break. Copies are heavier but self-contained.
    """
    return {
        REPO / ".agents" / "skills": (SKILLS, False),
        REPO / "plugins" / "falsify" / "skills": (SKILLS, True),
    }


def link(*, apply: bool, copy: bool = False) -> list[str]:
    problems: list[str] = []
    wanted = skill_dirs()
    names = {s.name for s in wanted}

    for farm, (source_root, force_copy) in farms().items():
        use_copy = copy or force_copy
        if apply:
            farm.mkdir(parents=True, exist_ok=True)
        elif not farm.is_dir():
            problems.append(f"missing farm directory: {farm.relative_to(REPO)}")
            continue

        for skill in wanted:
            entry = farm / skill.name
            target = source_root / skill.name
            if use_copy:
                if entry.is_dir() and not entry.is_symlink() and _trees_equal(entry, target):
                    continue
                if not apply:
                    problems.append(f"stale copy: {entry.relative_to(REPO)}")
                    continue
                if entry.exists() or entry.is_symlink():
                    _remove(entry)
                shutil.copytree(target, entry, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                continue

            expected = relative_link(entry, target)
            if entry.is_symlink() and os.readlink(entry) == expected and entry.resolve().is_dir():
                continue
            if not apply:
                if not entry.exists() and not entry.is_symlink():
                    problems.append(f"missing link: {entry.relative_to(REPO)}")
                elif not entry.is_symlink():
                    problems.append(f"not a symlink: {entry.relative_to(REPO)}")
                elif os.readlink(entry) != expected:
                    problems.append(
                        f"wrong target: {entry.relative_to(REPO)} -> "
                        f"{os.readlink(entry)}, expected {expected}"
                    )
                else:
                    problems.append(f"broken link: {entry.relative_to(REPO)}")
                continue
            if entry.exists() or entry.is_symlink():
                _remove(entry)
            entry.symlink_to(expected, target_is_directory=True)

        for entry in sorted(farm.iterdir()) if farm.is_dir() else []:
            if entry.name.startswith("."):
                continue
            if entry.name not in names:
                if not apply:
                    problems.append(f"orphan in farm: {entry.relative_to(REPO)}")
                else:
                    _remove(entry)
    return problems


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _trees_equal(a: Path, b: Path) -> bool:
    cmp = filecmp.dircmp(a, b, ignore=["__pycache__"])
    if cmp.left_only or cmp.right_only or cmp.diff_files or cmp.funny_files:
        return False
    return all(_trees_equal(a / sub, b / sub) for sub in cmp.common_dirs)


# --------------------------------------------------------------------------
# lint


def parse_frontmatter(skill_md: Path) -> dict[str, object]:
    """Minimal YAML frontmatter reader. Enough for the keys the spec allows."""
    text = skill_md.read_text(encoding="utf-8")
    if not text.startswith("---"):
        raise ValueError("SKILL.md does not begin with YAML frontmatter")
    _, _, rest = text.partition("---")
    body, sep, _ = rest.partition("\n---")
    if not sep:
        raise ValueError("unterminated YAML frontmatter")

    data: dict[str, object] = {}
    key: str | None = None
    for raw in body.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw.startswith((" ", "\t")):
            stripped = raw.strip()
            if stripped.startswith("- ") and key:
                data.setdefault(key, [])
                if isinstance(data[key], list):
                    data[key].append(stripped[2:].strip())  # type: ignore[union-attr]
            elif ":" in stripped and key:
                sub, _, val = stripped.partition(":")
                if not isinstance(data.get(key), dict):
                    data[key] = {}
                data[key][sub.strip()] = val.strip().strip('"')  # type: ignore[index]
            continue
        if ":" in raw:
            key, _, val = raw.partition(":")
            key = key.strip()
            val = val.strip()
            data[key] = val.strip('"') if val else None
    return data


def lint() -> list[str]:
    problems: list[str] = []
    for skill in skill_dirs():
        rel = skill.relative_to(REPO)
        md = skill / "SKILL.md"
        try:
            fm = parse_frontmatter(md)
        except ValueError as exc:
            problems.append(f"{rel}: {exc}")
            continue

        extra = set(fm) - SPEC_KEYS
        if extra:
            hint = " (a top-level 'version' is a vendor extension; move it under metadata)"
            problems.append(
                f"{rel}: frontmatter keys outside the spec: {sorted(extra)}"
                f"{hint if 'version' in extra else ''}"
            )

        name = fm.get("name")
        if name != skill.name:
            problems.append(f"{rel}: name {name!r} does not match directory {skill.name!r}")

        desc = fm.get("description")
        if not isinstance(desc, str) or not desc.strip():
            problems.append(f"{rel}: description is missing or empty")
        elif len(desc) > MAX_DESCRIPTION_CHARS:
            problems.append(
                f"{rel}: description is {len(desc)} chars, budget is {MAX_DESCRIPTION_CHARS}"
            )

        lines = md.read_text(encoding="utf-8").count("\n") + 1
        if lines > MAX_SKILL_LINES:
            problems.append(f"{rel}/SKILL.md is {lines} lines, budget is {MAX_SKILL_LINES}")

        problems.extend(_dangling_refs(skill, md))
    return problems


def _dangling_refs(skill: Path, md: Path) -> list[str]:
    """Every references/, assets/ or scripts/ path named in SKILL.md must exist."""
    import re

    problems: list[str] = []
    text = md.read_text(encoding="utf-8")
    pattern = re.compile(r"`((?:references|assets|scripts|schemas)/[A-Za-z0-9_./-]+)`")
    for ref in sorted(set(pattern.findall(text))):
        candidate = skill / ref.rstrip("/")
        if not candidate.exists():
            problems.append(f"{skill.relative_to(REPO)}: SKILL.md references missing path {ref}")
    return problems


# --------------------------------------------------------------------------
# install


def install(
    *,
    agent: str,
    scope: str,
    target: Path | None,
    only: list[str] | None,
    mode: str,
    dry_run: bool,
) -> int:
    spec = AGENTS.get(agent)
    if spec is None:
        print(f"unknown agent {agent!r}; try: {', '.join(AGENTS)}", file=sys.stderr)
        return 2

    if target is not None:
        root = target.expanduser().resolve()
    elif scope == "user":
        root = Path(spec.user).expanduser().resolve()
    else:
        if spec.project is None:
            print(
                f"{agent} has no project scope; use --scope user, or --target to override",
                file=sys.stderr,
            )
            return 2
        root = (Path.cwd() / spec.project).resolve()

    wanted = [s for s in skill_dirs() if not only or s.name in only]
    if only:
        missing = set(only) - {s.name for s in wanted}
        if missing:
            print(f"unknown skills: {sorted(missing)}", file=sys.stderr)
            return 2
    if not wanted:
        print("no skills to install", file=sys.stderr)
        return 2

    print(f"install target: {root}", file=sys.stderr)
    written: list[str] = []
    for skill in wanted:
        dest = root / skill.name
        action = "replace" if dest.exists() or dest.is_symlink() else "create"
        print(f"  {action:8} {dest}", file=sys.stderr)
        if dry_run:
            written.append(str(dest))
            continue
        root.mkdir(parents=True, exist_ok=True)
        # Only ever removes a path we are about to write. Unrelated skills in
        # the target directory are left untouched.
        if dest.exists() or dest.is_symlink():
            _remove(dest)
        if mode == "symlink":
            dest.symlink_to(skill.resolve(), target_is_directory=True)
        else:
            shutil.copytree(skill, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        written.append(str(dest))

    if agent == "hermes":
        print(HERMES_SNIPPET.format(path=root), file=sys.stderr)

    print(json.dumps({"agent": agent, "root": str(root), "mode": mode, "installed": written}, indent=2))
    return 0


# --------------------------------------------------------------------------


def cmd_agents(_args: argparse.Namespace) -> int:
    width = max(len(a) for a in AGENTS)
    print(f"{'agent':<{width}}  {'project scope':<22}  {'user scope':<28}  note")
    for spec in AGENTS.values():
        project = spec.project or "-"
        print(f"{spec.key:<{width}}  {project:<22}  {spec.user:<28}  {spec.note}")
    return 0


def cmd_vendor(args: argparse.Namespace) -> int:
    problems = vendor(apply=not args.check)
    return _report(problems, "vendored library is current")


def cmd_link(args: argparse.Namespace) -> int:
    problems = vendor(apply=True)
    problems += link(apply=True, copy=args.copy)
    return _report(problems, "symlink farms rebuilt")


def cmd_check(_args: argparse.Namespace) -> int:
    problems = vendor(apply=False)
    problems += link(apply=False)
    problems += lint()
    return _report(problems, "clean: vendoring, farms and frontmatter all current")


def cmd_lint(_args: argparse.Namespace) -> int:
    return _report(lint(), "frontmatter and budgets clean")


def cmd_install(args: argparse.Namespace) -> int:
    return install(
        agent=args.agent,
        scope=args.scope,
        target=Path(args.target) if args.target else None,
        only=args.skill or None,
        mode=args.mode,
        dry_run=args.dry_run,
    )


def _report(problems: list[str], ok_message: str) -> int:
    if problems:
        print(f"{len(problems)} problem(s):", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        print("\nrun: scripts/skillsctl.py link", file=sys.stderr)
        return 1
    print(ok_message, file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="skillsctl.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("vendor", help="Copy the shared library into each skill.")
    p.add_argument("--check", action="store_true", help="Report drift instead of fixing it.")
    p.set_defaults(func=cmd_vendor)

    p = sub.add_parser("link", help="Vendor, then rebuild the symlink farms.")
    p.add_argument("--copy", action="store_true", help="Materialise copies instead of symlinks.")
    p.set_defaults(func=cmd_link)

    p = sub.add_parser("check", help="CI drift gate: vendoring, farms and frontmatter.")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("lint", help="Frontmatter, budget and dangling-reference checks.")
    p.set_defaults(func=cmd_lint)

    p = sub.add_parser("agents", help="Print the agent scan-path table.")
    p.set_defaults(func=cmd_agents)

    p = sub.add_parser("install", help="Install skills into an agent's scan path.")
    p.add_argument("--agent", default="universal", choices=sorted(AGENTS))
    p.add_argument("--scope", default="project", choices=["project", "user"])
    p.add_argument("--target", help="Explicit destination directory, overriding --scope.")
    p.add_argument("--skill", action="append", help="Install only this skill. Repeatable.")
    p.add_argument("--mode", default="copy", choices=["copy", "symlink"])
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_install)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
