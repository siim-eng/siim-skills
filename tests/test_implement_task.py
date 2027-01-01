"""Offline exercises for implement-task. Only Git and local reviewer doubles are on PATH."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SKILLS = Path(__file__).resolve().parents[1] / "skills"
FAKE = r'''
import json, os, re, sys, time
from pathlib import Path

name = Path(sys.argv[0]).name
log = Path(os.environ["LOG"])
files = {str(p): p.read_text() for p in Path(".").rglob("*") if p.is_file()}
(log / name).write_text(json.dumps([str(Path.cwd()), sys.argv[1:], files]))
mode = os.environ.get(name, "")
if mode == "wait":
    deadline = time.monotonic() + 4
    while len(list(log.iterdir())) < 2:
        if time.monotonic() >= deadline:
            sys.exit("Other reviewer did not start")
        time.sleep(0.01)
if mode == "change":
    Path(os.environ["TARGET"]).write_text("later edit")
if mode == "edit":
    Path("unexpected").touch()
if mode == "fail":
    sys.exit("unavailable")
if mode == "hang":
    time.sleep(10)
if mode == "empty":
    sys.exit(0)
if mode != "marker":
    print(name + " report")
if mode != "partial":
    print(re.search(r"REVIEW COMPLETE [0-9a-f]+", sys.argv[-1])[0])
'''


class ImplementTaskTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.root = home / "project"
        self.log = home / "log"
        self.bin = home / "bin"
        for path in (self.root, self.log, self.bin):
            path.mkdir()
        (self.bin / "git").symlink_to(shutil.which("git"))
        for name in ("claude", "codex", "agy"):
            tool = self.bin / name
            tool.write_text(f"#!{sys.executable}\n" + FAKE)
            tool.chmod(0o700)
        self.env = dict(PATH=str(self.bin), HOME=str(home), LOG=str(self.log),
                        TARGET=str(self.root / "item"), GIT_CONFIG_NOSYSTEM="1")
        link = home / ".agents/skills/implement-task"
        link.parent.mkdir(parents=True)
        link.symlink_to(SKILLS / "implement-task")
        self.script = link / "scripts/run_reviews.py"
        self.git("init", "-q")
        (self.root / "item").write_text("before\n")
        (self.root / "deleted").write_text("obsolete\n")
        (self.root / "caller").write_text("context\n")
        (self.root / ".gitignore").write_text(".env\n")
        self.git("add", ".")
        self.git("-c", "user.name=Tester", "-c", "user.email=t@example.org", "commit", "-qm", "base")
        (self.root / "item").write_text("after\n")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, env=self.env)

    def invoke(self, *args, implementer="claude", plan="-", modes=None, code=0):
        result = subprocess.run(
            [sys.executable, "-I", self.script, "--implementer", implementer, "--plan", plan, *args],
            cwd=self.root, env={**self.env, **(modes or {})}, text=True,
            input="Original criteria\n", capture_output=True, timeout=12,
        )
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        if code == 2:
            self.assertNotIn("Traceback", result.stderr)
            return result.stderr
        return json.loads(result.stdout)

    def log_for(self, name):
        return json.loads((self.log / name).read_text())

    def test_same_scoped_snapshot_in_parallel_and_untouched_index(self):
        (self.root / "item").write_text("staged\n")
        (self.root / "private").write_text("keep out")
        self.git("add", "item", "private")
        (self.root / "item").write_text("final\n")
        (self.root / "deleted").unlink()
        (self.root / "new file").write_text("added\n")
        index = (self.root / ".git/index").read_bytes()
        result = self.invoke("--context", "caller", "--", "item", "deleted", "new file",
                             modes={"codex": "wait", "agy": "wait"})
        self.assertEqual(set(result["reviews"]), {"codex", "agy"})
        first, codex, packet = self.log_for("codex")
        second, agy, other = self.log_for("agy")
        self.assertNotEqual(first, second)
        self.assertFalse(Path(first).exists() or Path(second).exists())
        self.assertEqual(packet, other)
        self.assertEqual(set(packet), {"a/item", "a/deleted", "b/item", "b/new file",
                                      "plan.md", "review-code.md", "change.diff", "context/caller"})
        self.assertEqual(packet["a/item"], "before\n")
        self.assertEqual(packet["b/item"], "final\n")
        self.assertEqual(packet["plan.md"], "Original criteria\n")
        self.assertEqual(packet["review-code.md"], (SKILLS / "review-code/SKILL.md").read_text())
        for line in ("+final", "+added", "-obsolete"):
            self.assertIn(line, packet["change.diff"].splitlines())
        self.assertEqual(codex[codex.index("--sandbox") + 1], "read-only")
        self.assertIn("gemini-4-neon-high", agy)
        deny = json.loads(agy[agy.index("--settings") + 1])["permissions"]["deny"]
        self.assertTrue({"write_file(*)", "command(*)", "mcp(*)"}.issubset(deny))
        self.assertEqual((self.root / ".git/index").read_bytes(), index)

    def test_rotate_implementers_and_override_models(self):
        (self.root / "plan").write_text("Approved")
        for family, peer in (("agy", "codex"), ("codex", "agy")):
            with self.subTest(family=family):
                output = self.invoke("--claude-model", "opus-test", f"--{peer}-model", "custom",
                                     "item", implementer=family, plan="plan")
                self.assertEqual(set(output["reviews"]), {"claude", peer})
                _, cmd, files = self.log_for("claude")
                self.assertIn("opus-test", cmd)
                self.assertEqual(cmd[cmd.index("--tools") + 1], "Read,Glob,Grep")
                self.assertEqual(files["plan.md"], "Approved")
                self.assertIn("custom", self.log_for(peer)[1])

    def test_dry_run_and_rejected_inputs_do_not_launch_reviewers(self):
        preview = self.invoke("--dry-run", "item")
        self.assertEqual(preview["would_run"], ["codex", "agy"])
        (self.root / "link").symlink_to("item")
        (self.root / ".env").write_text("private")
        (self.root / "binary").write_bytes(b"\0")
        for path in ("../outside", "link", ".env", "binary", "caller", "missing", ".git/config"):
            with self.subTest(path=path):
                self.invoke("--", path, code=2)
        self.assertFalse(list(self.log.iterdir()))

    def test_unavailable_or_incomplete_preserves_peer_review(self):
        for mode in ("empty", "marker", "partial", "edit", "fail", "hang"):
            with self.subTest(mode=mode):
                output = self.invoke("--timeout", "1", "item", modes={"agy": mode}, code=1)
                self.assertIn("error", output["reviews"]["agy"])
                self.assertEqual(output["reviews"]["codex"]["report"], "codex report")
        (self.bin / "agy").unlink()
        self.assertIn("error", self.invoke("item", code=1)["reviews"]["agy"])

    def test_stale_snapshot_is_reported_without_reverting_edits(self):
        output = self.invoke("item", modes={"codex": "change"}, code=1)
        self.assertIn("changed", output["error"])
        self.assertEqual((self.root / "item").read_text(), "later edit")
        self.assertEqual(self.log_for("agy")[2]["b/item"], "after\n")
