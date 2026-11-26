#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC_SKILLS="${REPO_ROOT}/skills"
AGENTS_DIR="${HOME}/.agents/skills"
CLAUDE_DIR="${HOME}/.claude/skills"
GEMINI_DIR="${HOME}/.gemini/config/skills"

mkdir -p "${AGENTS_DIR}" "${CLAUDE_DIR}" "${GEMINI_DIR}"

for skill_path in "${SRC_SKILLS}"/mx-*; do
  [ -d "${skill_path}" ] || continue
  name="$(basename "${skill_path}")"

  # 1. Copy cleanly into ~/.agents/skills/<name> (Codex & shared ecosystem)
  rm -rf "${AGENTS_DIR:?}/${name}"
  cp -a "${skill_path}" "${AGENTS_DIR}/${name}"

  # 2. Symlink ~/.claude/skills/<name> -> ../../.agents/skills/<name>
  ln -sfn "../../.agents/skills/${name}" "${CLAUDE_DIR}/${name}"

  # 3. Symlink ~/.gemini/config/skills/<name> -> repo skill directory (Antigravity global)
  ln -sfn "${skill_path}" "${GEMINI_DIR}/${name}"

  echo "Installed skill: ${name}"
  echo "  - ${AGENTS_DIR}/${name}"
  echo "  - ${CLAUDE_DIR}/${name} -> $(readlink "${CLAUDE_DIR}/${name}")"
  echo "  - ${GEMINI_DIR}/${name} -> $(readlink "${GEMINI_DIR}/${name}")"
done
