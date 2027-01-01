"""Refresh standalone skill files. Use --check to detect drift without writing."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRODUCERS = (
    "product-interview", "engineering-interview", "ui-design",
    "architecture-design", "split-work",
)
CONSUMERS = (
    "build-prototype", "plan-task", "implement-task", "plan-walking-skeleton", "review-code",
    "verify-change", "debug-issue", "audit-codebase", "audit-security",
)
START = b"<!-- documentation-lookup:start, kept in sync by scripts/sync_documentation.py in the skills repository -->"
END = b"<!-- documentation-lookup:end -->"


def section(data, path):
    if data.count(START) != 1 or data.count(END) != 1 or data.index(START) > data.index(END):
        raise ValueError(f"{path}: expected one ordered pair of documentation lookup markers")
    return slice(data.index(START), data.index(END) + len(END))


def changes(root):
    source = root / "shared/documentation/conventions.md"
    convention = source.read_bytes()
    excerpt = convention[section(convention, source)]
    if not excerpt[len(START):-len(END)].strip():
        raise ValueError(f"{source}: empty lookup excerpt")
    checker = (root / "scripts/check_documentation.py").read_bytes()
    expected = {}
    for name in PRODUCERS:
        skill = root / "skills" / name
        if not (skill / "SKILL.md").is_file():
            raise ValueError(f"{skill}: missing SKILL.md")
        expected[skill / "references/documentation.md"] = convention
        expected[skill / "scripts/check_documentation.py"] = checker
    for name in CONSUMERS:
        path = root / "skills" / name / "SKILL.md"
        data = path.read_bytes()
        block = section(data, path)
        expected[path] = data[:block.start] + excerpt + data[block.stop:]
    for path, content in expected.items():
        if path.resolve() != path:
            raise ValueError(f"{path}: expected a regular file in this checkout")
        if not path.exists() or path.read_bytes() != content:
            yield path, content


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail on missing or stale copies")
    args = parser.parse_args()
    try:
        pending = list(changes(ROOT))
        for path, content in pending:
            if args.check:
                print(f"Missing or stale: {path.relative_to(ROOT)}", file=sys.stderr)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
                print(f"Updated {path.relative_to(ROOT)}")
        if args.check and pending:
            print("Edit the convention in shared/documentation/ or the checker in scripts/, then run "
                  "scripts/sync_documentation.py. It overwrites edits made in the copies.", file=sys.stderr)
            return 1
        return 0
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
