"""Check selected default-format documents offline. Paths are relative to --root."""

# Maintainers: edit scripts/check_documentation.py in the skills repository, then run
# scripts/sync_documentation.py there. It overwrites the copies bundled with the skills.

import argparse
import datetime
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote

ITEM = r"(?:GOAL|REQ|AC|FLOW|TASK)-[0-9]{2,}"
HEADING = re.compile(rf"^ {{0,3}}(#{{1,6}})[ \t]+({ITEM})(?![\w-])(.*)$")
# A fence may be nested in a list. Text after an opening ``` cannot contain a backtick.
FENCE = re.compile(r"^( *(?:(?:[-*+]|[0-9]+[.)]) +)*)(`{3,}(?=[^`]*$)|~{3,})")
ADR_FILE = re.compile(r"([0-9]{4,})-")
LINK = re.compile(r'\]\(([^()\s]+)\)')
STATES = ("proposed", "accepted", "rejected", "superseded", "deprecated")


def body(lines):
    """Yield numbered Markdown lines outside code fences."""
    fence, column = "", 0
    for number, line in enumerate(lines, 1):
        text = line.expandtabs(4).rstrip()
        code = text.lstrip(" ")
        indent = len(text) - len(code)
        if fence and code and indent < column - 3:
            fence = ""  # The list item holding the fence has ended.
        if fence:
            if indent <= column + 3 and len(code) >= len(fence) and set(code) == {fence[0]}:
                fence = ""
        elif marker := FENCE.match(text):
            column, fence = len(marker[1]), marker[2]
        else:
            yield number, re.sub(r"`[^`]*`", "", line)


def headings(lines):
    """Yield the line number, level, ID and any extra text of headings that start with an ID."""
    for number, line in body(lines):
        if match := HEADING.match(line):
            yield number, len(match[1]), match[2], re.sub(r"(^|[ \t])#+[ \t]*$", "", match[3]).strip()


def linked_adr(path, key):
    """Return the ADR ID in a frontmatter field, or None if absent or unsupported."""
    lines = path.read_text(encoding="utf-8").splitlines()
    if lines[:1] == ["---"] and "---" in lines[1:]:
        for line in lines[1:lines.index("---", 1)]:
            if match := re.fullmatch(rf'{key}:[ \t]+"?(ADR-[0-9]{{4,}})"?[ \t]*', line):
                return match[1]
    return None


class Checker:
    def __init__(self, root):
        self.root = root.resolve(strict=True)
        self.errors = 0
        self.ids = {}
        self.anchors = {}
        self.retired = set()

    def report(self, file, line, message, *, manual=False):
        if not manual:
            self.errors += 1
        label = "manual review" if manual else "error"
        print(f"{file}:{line}: {label}: {message}", file=sys.stderr)

    def local(self, path):
        resolved = (self.root / path).resolve()
        if not resolved.is_relative_to(self.root):
            raise ValueError("path leaves project root")
        return resolved

    def metadata(self, file, lines):
        # Only the templates' flat YAML subset. Never evaluate YAML tags or aliases.
        if not lines or lines[0] != "---" or "---" not in lines[1:]:
            self.report(file, 1, "missing or unterminated frontmatter")
            return
        fields = {}
        for n, line in enumerate(lines[1:lines.index("---", 1)], 2):
            if not line.strip() or line.startswith("#"):
                continue
            match = re.fullmatch(r"([\w-]+):(?:[ \t]+(.*))?", line)
            if not match:
                self.report(file, n, "unsupported YAML structure", manual=True)
                return
            key = match[1]
            raw = (match[2] or "").strip()
            value = raw
            if key in fields:
                self.report(file, n, f"duplicate field {key}")
            if value.startswith(('"', '[', '{')):
                try:
                    value = json.loads(value)
                except ValueError:
                    self.report(file, n, f"unsupported or malformed {key}", manual=True)
                    return
            elif value.startswith(("'", "|", ">", "!", "&", "*")) or " #" in value:
                self.report(file, n, f"unsupported YAML in {key}", manual=True)
                return
            elif value in ("null", ""):
                value = None
            fields[key] = value
            if key in ("updated", "decided", "date") and value is not None:
                try:
                    if not re.fullmatch(r'"[0-9]{4}-[0-9]{2}-[0-9]{2}"', raw):
                        raise ValueError
                    datetime.date.fromisoformat(value)
                except ValueError:
                    self.report(file, n, f'{key} needs a quoted "YYYY-MM-DD" date')
            if key == "decision-makers" and value is not None:
                if not isinstance(value, list) or not value or not all(isinstance(v, str) and v.strip() for v in value):
                    self.report(file, n, "decision-makers needs a list of names or null")
            if key == "feature" and (not isinstance(value, str) or not value.strip()):
                self.report(file, n, "omit feature for cross-cutting work")
            if key in ("supersedes", "superseded_by"):
                adr = re.fullmatch(r"ADR-([0-9]{4,})", str(value))
                if not adr:
                    self.report(file, n, f"invalid {key} ID")
                    continue
                matches = list(file.parent.glob(f"{adr[1]}-*.md"))
                if len(matches) != 1 or self.local(matches[0]) == file or not matches[0].is_file():
                    self.report(file, n, f"{key} must name one other existing ADR")
                elif own := ADR_FILE.match(file.name):
                    back = "superseded_by" if key == "supersedes" else "supersedes"
                    named = linked_adr(self.local(matches[0]), back)
                    if named != f"ADR-{own[1]}":
                        # An older record can await its backlink, and one ADR can replace several.
                        # Naming a different successor is a contradiction.
                        self.report(file, n, f"{value} does not name ADR-{own[1]} in {back}",
                                    manual=key == "superseded_by" or not named)
        for key in ("title", "type", "updated"):
            if not isinstance(fields.get(key), str) or not fields[key].strip():
                self.report(file, 1, f"missing or invalid {key}")
        if fields.get("type") == "adr":
            own = ADR_FILE.match(file.name)
            if own and len(list(file.parent.glob(f"{own[1]}-*.md"))) > 1:
                self.report(file, 1, f"number {own[1]} is used by more than one ADR")
            if fields.get("status") not in STATES:
                self.report(file, 1, "missing or invalid ADR status")
            if fields.get("status") == "superseded" and "superseded_by" not in fields:
                self.report(file, 1, "superseded ADR needs superseded_by")
            if fields.get("status") != "superseded" and "superseded_by" in fields:
                self.report(file, 1, "only superseded ADRs have superseded_by")
            if fields.get("status") == "accepted":
                if not {"decided", "date"}.intersection(fields) or "decision-makers" not in fields:
                    self.report(file, 1, "record the decision date and decision-makers or use null")
        else:
            if "status" in fields:
                self.report(file, 1, "only ADRs use status in the default format")
            if fields.get("type") not in ("engineering", "ui", "tasks", "product"):
                self.report(file, 1, "unsupported document type", manual=True)

    def link(self, file, n, destination):
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:|^//", destination):
            self.report(file, n, "external link skipped", manual=True)
            return
        path, _, anchor = destination.partition("#")
        path = unquote(path.partition("?")[0])
        target = self.local(file.parent / path) if path else file
        if target.is_dir():
            if anchor:
                self.report(file, n, "check directory fragment manually", manual=True)
        elif not target.is_file():
            self.report(file, n, f"missing target {destination}")
        elif anchor:
            if not re.fullmatch(ITEM, anchor.upper()) or target.suffix != ".md":
                self.report(file, n, "unsupported fragment, check manually", manual=True)
                return
            if target not in self.anchors:
                lines = target.read_text(encoding="utf-8").splitlines()
                self.anchors[target] = {
                    item.lower() for _, level, item, extra in headings(lines) if level == 3 and not extra
                }
            if anchor not in self.anchors[target]:
                self.report(file, n, f"missing ID anchor #{anchor}")

    def check(self, path):
        n = 1
        try:
            file = self.local(path)
            if not file.is_file():
                raise ValueError("expected a document file")
            lines = file.read_text(encoding="utf-8").splitlines()
            self.metadata(file, lines)
            for n, level, item, extra in headings(lines):
                if extra and level != 3:
                    self.report(path, n, f"{item} starts a section heading, check that it defines no item", manual=True)
                    continue
                if extra:
                    self.report(path, n, f"{item} heading must contain only the ID")
                elif level != 3:
                    self.report(path, n, f"{item} needs an H3 heading")
                key = (file.parent, item)
                if key in self.ids:
                    self.report(path, n, f"duplicate {item}, first at {self.ids[key]}")
                self.ids[key] = f"{path}:{n}"
                if key in self.retired:
                    self.report(path, n, f"possible reuse of retired {item}", manual=True)
            for n, line in body(lines):
                for link in LINK.finditer(line):
                    try:
                        self.link(file, n, link[1])
                    except (OSError, RuntimeError, ValueError) as error:
                        self.report(path, n, str(error))
                if "](" in LINK.sub("", line) or "][" in line or re.match(r"^\[.+?\]:", line):
                    self.report(path, n, "unsupported Markdown link syntax", manual=True)
        except (OSError, RuntimeError, ValueError) as error:
            self.report(path, n, str(error))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--retired-ids", type=Path, help="history file, e.g. one docs/features/export#REQ-01 per line")
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    try:
        checker = Checker(args.root)
        if args.retired_ids:
            history = checker.local(args.retired_ids).read_text(encoding="utf-8")
            for line in history.splitlines():
                if line.strip():
                    directory, item = line.rsplit("#", 1)
                    if not directory or not re.fullmatch(ITEM, item.upper()):
                        parser.error("expected directory#ID in retired ID history")
                    checker.retired.add((checker.local(directory), item.upper()))
    except (OSError, RuntimeError, ValueError) as error:
        parser.error(str(error))
    for file in args.files:
        checker.check(file)
    return int(bool(checker.errors))


if __name__ == "__main__":
    sys.exit(main())
