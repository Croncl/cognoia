#!/usr/bin/env bash
# Installs a small, Cognoia-compatible subset of ECC skills (https://github.com/affaan-m/ECC)
# into ~/.claude/skills and a precedence block into ~/.claude/CLAUDE.md.
#
# Not installed, on purpose: ECC hooks (gateguard, session-start context, per-tool observers),
# its 72 agents, rules, plugin, and the memory / code-exploration skills (continuous-learning,
# code-tour, repo-scan, codebase-onboarding, iterative-retrieval...), which overlap with Cognoia.
# ECC's security-review is skipped too: Claude Code ships its own /security-review.
#
# Usage:
#   integrations/ecc/install.sh              install or update (idempotent)
#   integrations/ecc/install.sh --uninstall  remove these skills and the CLAUDE.md block
#   integrations/ecc/install.sh --cline [--uninstall]
#       only the two light skills, for Cline, in ~/.cline/skills (it does not read ~/.claude/skills).
#       The others are 4-6k tokens each, too much for a local model with a 32k context (ADR-096).
# Env: ECC_REF (commit, tag or branch; default: the commit this subset was checked against),
#      CLAUDE_HOME (default ~/.claude), CLINE_HOME (default ~/.cline)
set -euo pipefail

ECC_REPO="https://github.com/affaan-m/ECC"
ECC_REF="${ECC_REF:-bf100d562a6643406a67a0ec3c63a6b68058112f}"  # main after v2.2.3
CLAUDE_HOME="${CLAUDE_HOME:-$HOME/.claude}"
SKILLS_DIR="$CLAUDE_HOME/skills"
CLAUDE_MD="$CLAUDE_HOME/CLAUDE.md"

SKILLS=(
  tdd-workflow
  verification-loop
  e2e-testing
  git-workflow
  conventional-commit-review
  delivery-gate
  python-patterns
  python-testing
  context-budget
  strategic-compact
)

CLINE=0 UNINSTALL=0
for arg in "$@"; do
  case "$arg" in
    --cline) CLINE=1 ;;
    --uninstall) UNINSTALL=1 ;;
    *) echo "unknown option: $arg (use --cline, --uninstall)" >&2; exit 2 ;;
  esac
done
if [ "$CLINE" = 1 ]; then
  SKILLS_DIR="${CLINE_HOME:-$HOME/.cline}/skills"
  SKILLS=(verification-loop conventional-commit-review)
fi

START="<!-- cognoia-ecc:start -->"
END="<!-- cognoia-ecc:end -->"

strip_block() {
  [ -f "$CLAUDE_MD" ] || return 0
  local tmp
  tmp="$(mktemp)"
  awk -v s="$START" -v e="$END" '$0==s{skip=1;next} $0==e{skip=0;next} !skip' "$CLAUDE_MD" >"$tmp"
  mv "$tmp" "$CLAUDE_MD"
}

if [ "$UNINSTALL" = 1 ]; then
  for s in "${SKILLS[@]}"; do rm -rf "${SKILLS_DIR:?}/$s"; done
  if [ "$CLINE" = 1 ]; then
    echo "Removed ${#SKILLS[@]} ECC skills from $SKILLS_DIR"
    exit 0
  fi
  strip_block
  echo "Removed ${#SKILLS[@]} ECC skills and the Cognoia/ECC block from $CLAUDE_MD"
  exit 0
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

if [ "$CLINE" = 1 ]; then
  # Each of these skills is a single file: two small downloads instead of the 66 MB repository.
  # No CLAUDE.md block: the project's .clinerules/cognoia.md already puts Cognoia first.
  for s in "${SKILLS[@]}"; do
    curl -sSfL --max-time 10 --retry 3 -o "$work/$s.md" \
      "https://raw.githubusercontent.com/${ECC_REPO#https://github.com/}/$ECC_REF/skills/$s/SKILL.md" ||
      { echo "could not download skill '$s' from ECC $ECC_REF" >&2; exit 1; }
  done
  for s in "${SKILLS[@]}"; do  # only once both arrived
    mkdir -p "$SKILLS_DIR/$s"
    cp "$work/$s.md" "$SKILLS_DIR/$s/SKILL.md"
  done
  echo "Installed ${#SKILLS[@]} ECC skills (${ECC_REF:0:12}) into $SKILLS_DIR"
  exit 0
fi

command -v git >/dev/null || { echo "git is required" >&2; exit 1; }
git init -q "$work/ecc"
git -C "$work/ecc" fetch -q --depth 1 "$ECC_REPO" "$ECC_REF"
git -C "$work/ecc" -c advice.detachedHead=false checkout -q FETCH_HEAD

mkdir -p "$SKILLS_DIR"
for s in "${SKILLS[@]}"; do
  [ -d "$work/ecc/skills/$s" ] || { echo "skill '$s' not found in ECC $ECC_REF" >&2; exit 1; }
  rm -rf "${SKILLS_DIR:?}/$s"
  cp -r "$work/ecc/skills/$s" "$SKILLS_DIR/"
done

skill_list="$(IFS=,; echo "${SKILLS[*]}" | sed 's/,/, /g')"
strip_block
[ -s "$CLAUDE_MD" ] && printf '\n' >>"$CLAUDE_MD"
cat >>"$CLAUDE_MD" <<EOF
$START
# Cognoia + ECC skills

- Finding, exploring or explaining code, and project memory: Cognoia comes first wherever its MCP tools exist (query_brain / inspect_context before grep or Read; remember / session_summary for memory). ECC skills never replace it.
- ECC skills ($skill_list) are for workflows: testing, verification, review, commits. When one of them says to search or read the codebase, use Cognoia for that step.
- Lessons learned during an ECC workflow go to Cognoia \`remember\`, not to separate memory files.
- Security review of changes: Claude Code's built-in /security-review.
$END
EOF

echo "Installed ${#SKILLS[@]} ECC skills (${ECC_REF:0:12}) into $SKILLS_DIR and the Cognoia/ECC block into $CLAUDE_MD"
