"""Offline checks for the packaged skills and the optional project checker."""

import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SYNC = ROOT / "scripts/sync_documentation.py"
CHECK = ROOT / "scripts/check_documentation.py"
SOURCE = Path("shared/documentation/conventions.md")
HEADER = '---\ntitle: Export\ntype: engineering\nfeature: export\nupdated: "2026-12-29"\n---\n'


def run_script(script, *args):
    return subprocess.run([sys.executable, "-I", script, *args], text=True, capture_output=True)


class DocumentationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        self.root.mkdir()

    def write(self, name, contents):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
        return path


class PackagingTests(DocumentationTest):
    def test_installed_files_are_current(self):
        result = run_script(SYNC, "--check")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_isolated_skill_directories_through_both_link_layouts(self):
        source = (ROOT / SOURCE).read_text()
        names = re.findall(r"^\| \*\*`([a-z-]+)`\*\*", (ROOT / "dlc-skills.md").read_text(), re.M)
        self.assertEqual(len(set(names)), 13)
        producers = 0
        for name in names:
            home = self.root / name
            bundle = shutil.copytree(ROOT / "skills" / name, home / "bundle")
            templates = list(bundle.glob("assets/*-template.md"))
            if templates:
                producers += 1
            for client in (".agents", ".claude"):
                with self.subTest(name=name, client=client):
                    link = home / client / "skills" / name
                    link.parent.mkdir(parents=True)
                    link.symlink_to(bundle, target_is_directory=True)
                    entry = (link / "SKILL.md").read_text()
                    self.assertIn("disable-model-invocation: true", entry)
                    if templates:
                        self.assertEqual(len(templates), 1)
                        self.assertIn("references/documentation.md", entry)
                        self.assertEqual((link / "references/documentation.md").read_text(), source)
                        template = Path("assets") / templates[0].name
                        self.assertIn(str(template), entry)
                        rendered = (link / template).read_text().replace("YYYY-MM-DD", "2026-12-29")
                        self.assertEqual("\nstatus:" in rendered, name == "architecture-design")
                        doc = self.write(f"{name}/sample.md", rendered)
                        result = run_script(link / "scripts/check_documentation.py", "--root", home, doc)
                        self.assertEqual((result.returncode, result.stderr), (0, ""))
                    else:
                        self.assertIn("docs/changes/<change>/tasks.md#task-03", entry)
                        self.assertNotIn("references/documentation.md", entry)
        self.assertEqual(producers, 5)

    def test_sync_repairs_only_managed_content(self):
        for path in (SOURCE, Path("scripts") / SYNC.name, Path("scripts") / CHECK.name):
            self.write(path, (ROOT / path).read_text())
        shutil.copytree(ROOT / "skills", self.root / "skills")
        script = self.root / "scripts" / SYNC.name
        ref = self.root / "skills/ui-design/references/documentation.md"
        bundled = self.root / "skills/ui-design/scripts/check_documentation.py"
        entry = self.root / "skills/plan-task/SKILL.md"
        expected = entry.read_bytes() + b"\nPersonal edit.\n"
        damaged = expected.replace(b"docs/archive/", b"obsolete/")
        entry.write_bytes(damaged)
        ref.unlink()
        bundled.write_text("# stale\n")
        result = run_script(script, "--check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ui-design/references", result.stderr)
        self.assertIn("ui-design/scripts/check_documentation.py", result.stderr)
        self.assertIn("plan-task/SKILL.md", result.stderr)
        self.assertFalse(ref.exists())
        self.assertEqual(entry.read_bytes(), damaged)
        result = run_script(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(entry.read_bytes(), expected)
        self.assertEqual(ref.read_bytes(), (ROOT / SOURCE).read_bytes())
        self.assertEqual(bundled.read_bytes(), CHECK.read_bytes())
        self.assertEqual(run_script(script, "--check").returncode, 0)
        self.assertEqual(run_script(script).stdout, "")
        entry.write_bytes(expected.replace(b"documentation-lookup:end", b"broken"))
        ref.write_text("untouched")
        self.assertNotEqual(run_script(script).returncode, 0)
        self.assertEqual(ref.read_text(), "untouched")


class CheckerTests(DocumentationTest):
    def check(self, *files, code=0):
        result = run_script(CHECK, "--root", self.root, *files)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.stderr

    def test_relative_links_survive_archiving_and_title_edits(self):
        spec = self.write("docs/features/export/engineering.md", HEADER + "### REQ-01\n\n**Old.**")
        tasks = self.write("docs/changes/inv-87/tasks.md", HEADER.replace("engineering", "tasks")
                           + "### TASK-01\n[rule](../../features/export/engineering.md#req-01)\n"
                           + "### TASK-03\n[depends](#task-01)\n")
        self.assertEqual(self.check(spec, tasks), "")
        spec.write_text(spec.read_text().replace("Old", "New"))
        archive = self.root / "docs/archive/inv-87"
        archive.parent.mkdir()
        tasks.parent.rename(archive)
        self.assertEqual(self.check("docs/archive/inv-87/tasks.md"), "")

    def test_duplicate_ids_broken_references_and_code_examples(self):
        doc = self.write("doc.md", HEADER + """### REQ-01
### REQ-01
[missing](other.md)
[broken](#ac-09)
```markdown
### AC-09
[example](example.md)
```
`[example](example.md)`
""")
        before = doc.read_bytes()
        errors = self.check("doc.md", code=1)
        self.assertIn("doc.md:8: error: duplicate REQ-01", errors)
        self.assertIn("missing target other.md", errors)
        self.assertIn("missing ID anchor #ac-09", errors)
        self.assertNotIn("example.md", errors)
        self.assertEqual(doc.read_bytes(), before)

    def test_headings_with_extra_text(self):
        doc = self.write("doc.md", HEADER + "### REQ-01 Filter\n### REQ-01: Other\n### AC-01 ###\n[x](#ac-01)\n")
        errors = self.check(doc, code=1)
        self.assertEqual(errors.count("REQ-01 heading must contain only the ID"), 2)
        self.assertEqual(errors.count("duplicate REQ-01"), 1)
        self.assertNotIn("AC-01", errors)
        section = self.write("doc.md", HEADER + "## REQ-01 rationale\n### REQ-01\n")
        self.assertIn("manual review: REQ-01", self.check(section))

    def test_code_fences_hide_only_code(self):
        hidden = "[x](missing.md)\n"
        for name, text in {
            "nested in a list": f"1. Step\n\n    ```md\n    {hidden}    ```\n",
            "on the list marker line": f"- ```md\n  {hidden}  ```\n",
            "longer fence": f"````md\n```\n{hidden}```\n````\n",
            "double-backtick inline code": "See ``[x](missing.md)`` and ``a ` [y](missing.md)``.\n",
        }.items():
            with self.subTest(name):
                self.assertEqual(self.check(self.write("doc.md", HEADER + text)), "")
        for name, text in {
            "inline code at line start": "```code``` starts this line\n",
            "closed nested fence": "1. Step\n\n    ```md\n    code\n    ```\n",
            "list item ended before its fence closed": "1. Step\n\n    ```md\n    code\n\nNext\n",
        }.items():
            with self.subTest(name):
                errors = self.check(self.write("doc.md", HEADER + text + hidden), code=1)
                self.assertIn("missing target missing.md", errors)
        titled = self.write("doc.md", HEADER.replace("Export", '"See [x](missing.md)"'))
        self.assertEqual(self.check(titled), "")

    def test_ids_are_scoped_and_known_retired_ids_flagged(self):
        one = self.write("a/tasks.md", HEADER + "### TASK-01")
        two = self.write("b/tasks.md", HEADER + "### TASK-01")
        self.assertEqual(self.check(one, two), "")
        self.assertEqual(self.check("a/tasks.md", "./a/tasks.md"), "")
        history = self.write("retired.txt", "a#TASK-01 \n")
        result = self.check("--retired-ids", history, one, two)
        self.assertEqual(result.count("possible reuse"), 1)
        self.assertIn("manual review", result)
        bad_history = self.write("bad.txt", "missing-separator\n")
        bad = run_script(CHECK, "--root", self.root, "--retired-ids", bad_history, one)
        self.assertEqual(bad.returncode, 2)
        self.assertIn("expected directory#ID", bad.stderr)

    def test_outside_targets_rejected_before_reading(self):
        outside = self.root.parent / "outside.md"
        outside.write_bytes(b"\xff")
        (self.root / "link.md").symlink_to(outside)
        self.write("in.md", HEADER + "[escape](%2e%2e/outside.md#ac-01)\n[link](link.md#ac-01)")
        result = self.check("in.md", "link.md", code=1)
        self.assertEqual(result.count("path leaves project root"), 3)
        self.assertNotIn("decode", result)

    def test_unsupported_syntax_and_remote_links_are_reported(self):
        doc = self.write("doc.md", HEADER + "[remote](https://example.invalid/)\n[ref][id]\n")
        result = self.check(doc)
        self.assertIn("external link skipped", result)
        self.assertIn("unsupported Markdown", result)

    def test_frontmatter(self):
        for header, error in [
            ("", "frontmatter"),
            ("---\n# Heading\n\nText.\n---\n", "missing or invalid title"),
            (HEADER.replace('"2026-12-29"', "2026-12-29"), "quoted"),
            (HEADER.replace('"2026-12-29"', '"2026-12-29'), "quoted"),
            (HEADER.replace("12-29", "02-30"), "date"),
            (HEADER.replace("feature: export", "feature:"), "omit feature"),
            (HEADER.replace("title:", "status: draft\ntitle:"), "only ADRs"),
            (HEADER.replace("title:", "title: other\ntitle:"), "duplicate field"),
        ]:
            with self.subTest(header=header):
                self.assertIn(error, self.check(self.write("doc.md", header), code=1))
        mixed = self.write("doc.md", "---\ntitle: 'Export'\ntype: engineering\nstatus: draft\nupdated: 2026-12-29\n---\n")
        errors = self.check("doc.md", code=1)
        self.assertIn("doc.md:2: manual review: unsupported YAML in title", errors)
        self.assertIn("doc.md:5: error: updated needs a quoted", errors)
        self.assertIn("doc.md:1: error: only ADRs use status", errors)
        self.assertNotIn(str(self.root), errors)
        multiline = self.write("adr.md", '---\ntitle: Choice\ntype: adr\nstatus: accepted\n'
                               'decided: "2026-12-29"\ndecision-makers:\n  - Owner\nupdated: "2026-12-29"\n---\n')
        self.assertIn("manual review: unsupported YAML structure", self.check(multiline))

    def test_decision_replacements(self):
        adr = HEADER.replace("engineering", "adr").replace("feature: export", "status: superseded")
        first = self.write("0001-a.md", adr.replace("updated:", "superseded_by: ADR-0002\nupdated:"))
        self.assertIn("other existing ADR", self.check(first, code=1))
        second = self.write("0002-b.md", adr.replace("superseded", 'accepted\ndecided: "2026-12-10"\n'
                            'decision-makers: ["Owner"]\nsupersedes: ADR-0001'))
        self.assertEqual(self.check(first, second), "")
        first.write_text(adr.replace("superseded", "deprecated"))
        self.assertEqual(self.check(first), "")
        first.write_text(adr)
        self.assertIn("needs superseded_by", self.check(first, code=1))

    def test_decision_numbers_and_backlinks(self):
        def adr(name, status, link=""):
            return self.write(name, HEADER.replace("engineering", "adr").replace(
                "feature: export", f"status: {status}\ndecided: null\ndecision-makers: null{link}"))

        old = adr("0001-old.md", "accepted")
        new = adr("0003-new.md", "accepted", "\nsupersedes: ADR-0001")
        self.assertIn("manual review: ADR-0001 does not name ADR-0003 in superseded_by", self.check(new))
        adr("0002-other.md", "accepted")
        adr("0001-old.md", "superseded", "\nsuperseded_by: ADR-0002")
        self.assertIn("manual review: ADR-0002 does not name ADR-0001 in supersedes", self.check(old))
        self.assertIn("error: ADR-0001 does not name ADR-0003 in superseded_by", self.check(new, code=1))
        adr("0001-old.md", "superseded", "\nsuperseded_by: ADR-0003")
        self.assertEqual(self.check(old, new), "")
        copy = adr("0003-copy.md", "proposed")
        self.assertIn("number 0003 is used by more than one ADR", self.check(copy, code=1))

    def test_decision_fields(self):
        adr = HEADER.replace("engineering", "adr").replace(
            "feature: export", "status: accepted\ndecided: null\ndecision-makers: null"
        )
        self.assertEqual(self.check(self.write("decision.md", adr)), "")
        for field in ("decision-makers: []", "decision-makers: 3", "decision-makers: [false]"):
            invalid = adr.replace("decision-makers: null", field)
            self.assertIn("decision-makers", self.check(self.write("decision.md", invalid), code=1))
        outside = self.root.parent / "0001-out.md"
        outside.write_text("outside", encoding="utf-8")
        self.addCleanup(outside.unlink)
        (self.root / "0001-out.md").symlink_to(outside)
        ref = self.write("0002-ref.md", adr.replace("updated:", "supersedes: ADR-0001\nupdated:") + "\n[x](missing.md)\n")
        errors = self.check("0002-ref.md", code=1)
        self.assertIn("0002-ref.md:7: error: path leaves project root", errors)
        self.assertIn("0002-ref.md:11: error: missing target missing.md", errors)
