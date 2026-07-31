#!/usr/bin/env bash
#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# falsify skill installer.
#
# Clones a pinned tag and installs skills into ~/.agents/skills/ by default,
# or into an agent-specific path with --agent. Idempotent and non-destructive:
# never removes a skill directory it did not create.
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/KrystianMarek/falsify/main/scripts/install.sh | sh
#   curl -fsSL ... | sh -s -- --agent factory --scope project
#   curl -fsSL ... | sh -s -- --dry-run
#   curl -fsSL ... | sh -s -- --ref v1.0.0 --skill mutation-harden --skill regression-witness

set -euo pipefail

REPO_URL="https://github.com/KrystianMarek/falsify.git"
REF="main"
AGENT="universal"
SCOPE="user"
TARGET=""
MODE="copy"
DRY_RUN=0
SKILLS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --ref)      REF="$2"; shift 2 ;;
    --agent)    AGENT="$2"; shift 2 ;;
    --scope)    SCOPE="$2"; shift 2 ;;
    --target)   TARGET="$2"; shift 2 ;;
    --mode)     MODE="$2"; shift 2 ;;
    --skill)    SKILLS+=("$2"); shift 2 ;;
    --dry-run)  DRY_RUN=1; shift ;;
    -h|--help)
      cat <<'HELP'
falsify skill installer

Options:
  --ref REF         Git tag, branch or SHA to pin (default: main)
  --agent AGENT     Target agent: universal|factory|claude|cursor|codex|copilot|
                    amp|opencode|gemini|windsurf|hermes (default: universal)
  --scope SCOPE     user or project (default: user)
  --target DIR      Explicit destination, overriding --scope
  --mode MODE       copy or symlink (default: copy)
  --skill NAME      Install only this skill. Repeatable.
  --dry-run         Print what would happen without writing anything
HELP
      exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 1 ;;
  esac
done

TMPDIR=$(mktemp -d "${TMPDIR:-/tmp}/falsify-install-XXXXXX")
cleanup() { rm -rf "$TMPDIR"; }
trap cleanup EXIT

echo "Cloning falsify@${REF}..." >&2
git clone --depth 1 --branch "$REF" "$REPO_URL" "$TMPDIR/falsify" 2>/dev/null || {
  git clone --depth 1 "$REPO_URL" "$TMPDIR/falsify"
  cd "$TMPDIR/falsify" && git checkout "$REF"
}

CMD=(python3 "$TMPDIR/falsify/scripts/skillsctl.py" install
     --agent "$AGENT" --scope "$SCOPE" --mode "$MODE")

if [[ -n "$TARGET" ]]; then
  CMD+=(--target "$TARGET")
fi

if [[ ${#SKILLS[@]} -gt 0 ]]; then
  for s in "${SKILLS[@]}"; do
    CMD+=(--skill "$s")
  done
fi

if [[ $DRY_RUN -eq 1 ]]; then
  CMD+=(--dry-run)
fi

exec "${CMD[@]}"
