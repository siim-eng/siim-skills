# Global agent skills

This repository holds Siim’s global skills for Codex, Claude Code, and Antigravity CLI (`agy`).

## Repository layout

- `skills/<skill-name>/SKILL.md` holds the instructions for a personal skill. Put optional helper scripts in the skill’s own `scripts/` directory and supporting documents in its `references/` directory.
- `third_party/<skill-name>/SKILL.md` holds an imported skill. Use `scripts/skillctl.py` to add or update imported skills. The tool records their versions in `skills-lock.json` at the repository root.
- The top-level `scripts/` and `tests/` directories hold repository tooling and its tests.

## Global installation

For each skill you want available globally, create two symlinks to its directory in this checkout:

- `~/.agents/skills/<skill-name>` for Codex and `agy`
- `~/.claude/skills/<skill-name>` for Claude Code

Link the individual skill directory so its supporting files are available and agent-managed siblings such as Claude’s `synced/` can coexist with it. Edit personal skills in `skills/`. Both links pick up those edits directly.
