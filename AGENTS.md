# Global agent skills

This repository holds Siim’s global skills for Codex, Claude Code, and Antigravity CLI (`agy`).

## Repository layout

- `skills/<skill-name>/SKILL.md` holds the instructions for a personal skill. Put optional helper scripts in the skill’s own `scripts/` directory and supporting documents in its `references/` directory.
- `third_party/<skill-name>/SKILL.md` holds an imported skill. Use `scripts/skillctl.py` to add or update imported skills. The tool records their versions in `skills-lock.json` at the repository root.
- `shared/documentation/conventions.md` holds the documentation convention used by the development lifecycle skills.
- The top-level `scripts/` and `tests/` directories hold repository tooling and its tests.

## Shared documentation convention

Edit the convention in `shared/documentation/conventions.md` and the document checker in `scripts/check_documentation.py`. Then run `python3 -I scripts/sync_documentation.py` to refresh the copies in `skills/`. Add `--check` to report stale copies without writing.

The sync overwrites `references/documentation.md` and `scripts/check_documentation.py` in the five skills that save documents, and the text between the `documentation-lookup` markers in the eight `SKILL.md` files that read them. Edit everything else in those skills directly.

## Global installation

For each skill you want available globally, create two symlinks to its directory in this checkout:

- `~/.agents/skills/<skill-name>` for Codex and `agy`
- `~/.claude/skills/<skill-name>` for Claude Code

Link the individual skill directory so its supporting files are available and agent-managed siblings such as Claude’s `synced/` can coexist with it. Edit personal skills in `skills/`. Both links pick up those edits directly.
