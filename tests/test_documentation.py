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
        entry = self.root / "skills/plan-task/SKILL.md"
        expected = entry.read_bytes() + b"\nPersonal edit.\n"
        damaged = expected.replace(b"docs/archive/", b"obsolete/")
        entry.write_bytes(damaged)
        ref.unlink()
        result = run_script(script, "--check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ui-design/references", result.stderr)
        self.assertIn("plan-task/SKILL.md", result.stderr)
        self.assertFalse(ref.exists())
        self.assertEqual(entry.read_bytes(), damaged)
        result = run_script(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(entry.read_bytes(), expected)
        self.assertEqual(ref.read_bytes(), (ROOT / SOURCE).read_bytes())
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

    def test_ids_are_scoped_and_known_retired_ids_flagged(self):
        one = self.write("a/tasks.md", HEADER + "### TASK-01")
        two = self.write("b/tasks.md", HEADER + "### TASK-01")
        self.assertEqual(self.check(one, two), "")
        history = self.write("retired.txt", "a#TASK-01\n")
        result = self.check("--retired-ids", history, one, two)
        self.assertEqual(result.count("possible reuse"), 1)
        self.assertIn("manual review", result)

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
            (HEADER.replace('"2026-12-29"', "2026-12-29"), "quoted"),
            (HEADER.replace("12-29", "02-30"), "date"),
            (HEADER.replace("feature: export", "feature:"), "omit feature"),
            (HEADER.replace("title:", "status: draft\ntitle:"), "only ADRs"),
            (HEADER.replace("title:", "title: other\ntitle:"), "duplicate field"),
        ]:
            with self.subTest(header=header):
                self.assertIn(error, self.check(self.write("doc.md", header), code=1))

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

    def test_decision_fields(self):
        adr = HEADER.replace("engineering", "adr").replace(
            "feature: export", "status: accepted\ndecided: null\ndecision-makers: null"
        )
        self.assertEqual(self.check(self.write("decision.md", adr)), "")
        for field in ("decision-makers: []", "decision-makers: 3", "decision-makers: [false]"):
            invalid = adr.replace("decision-makers: null", field)
            self.assertIn("decision-makers", self.check(self.write("decision.md", invalid), code=1))
