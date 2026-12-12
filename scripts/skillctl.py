#!/usr/bin/env python3
"""skillctl: manage the third-party skills vendored in this repo.

Stdlib only (Python 3.11+). Commands:

  add SOURCE        download a skill from GitHub, scan it, vendor it into third_party/
  check [NAME..]    is each third-party skill up to date / is upstream still alive?
  update [NAME..]   re-download the latest upstream version (scan-gated)
  scan [PATH..]     static scan for malicious prompts / code
  verify            lockfile integrity + scan + review status (used by pre-commit and CI)
  allow             record a reviewed exception for one scan finding
  review NAME       record that a human reviewed the current content of a skill
  list | remove

Downloaded content is treated as untrusted data: it is extracted from a tarball
(never cloned, never executed), symlinks and special files are dropped, and
nothing from it is imported or run by this tool.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, asdict
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
OWN_DIR = ROOT / "skills"
THIRD_PARTY_DIR = ROOT / "third_party"
LOCK_PATH = ROOT / "skills-lock.json"

SEVERITIES = ["low", "medium", "high"]
DEFAULT_STALE_DAYS = 180
MAX_SCAN_BYTES = 5 * 1024 * 1024


def die(msg: str, code: int = 2) -> "NoReturn":  # type: ignore[name-defined]
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def days_since(s: str | None) -> int | None:
    if not s:
        return None
    return (dt.datetime.now(dt.timezone.utc) - parse_iso(s)).days


# --------------------------------------------------------------------------- lockfile


def load_lock() -> dict:
    if not LOCK_PATH.exists():
        return {"version": 1, "skills": {}}
    return json.loads(LOCK_PATH.read_text())


def save_lock(lock: dict) -> None:
    lock["skills"] = dict(sorted(lock["skills"].items()))
    LOCK_PATH.write_text(json.dumps(lock, indent=2) + "\n")


def tree_hash(d: Path) -> str:
    """Hash of every file path + content under d (symlinks hashed by target)."""
    h = hashlib.sha256()
    for p in sorted(d.rglob("*"), key=lambda x: x.relative_to(d).as_posix()):
        if p.is_dir() and not p.is_symlink():
            continue
        h.update(p.relative_to(d).as_posix().encode() + b"\0")
        if p.is_symlink():
            h.update(b"L" + os.readlink(p).encode())
        else:
            h.update(hashlib.sha256(p.read_bytes()).digest())
        h.update(b"\0")
    return h.hexdigest()


def file_sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def git_user() -> str:
    r = subprocess.run(["git", "config", "user.name"], capture_output=True, text=True, cwd=ROOT)
    return r.stdout.strip() or os.environ.get("USER", "unknown")


# --------------------------------------------------------------------------- GitHub API

_token_cache: list[str | None] = []


def gh_token() -> str | None:
    if not _token_cache:
        tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if not tok and shutil.which("gh"):
            r = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
            tok = r.stdout.strip() if r.returncode == 0 else None
        _token_cache.append(tok or None)
    return _token_cache[0]


def gh_get(path: str, raw: bool = False):
    url = f"https://api.github.com/{path.lstrip('/')}"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "skillctl",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    tok = gh_token()
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
    except urllib.error.HTTPError as e:
        hint = ""
        if e.code in (403, 429) and not tok:
            hint = " (rate limited? set GITHUB_TOKEN or run `gh auth login`)"
        raise GitHubError(f"GitHub API {e.code} for {path}{hint}") from None
    except urllib.error.URLError as e:
        raise GitHubError(f"network error for {path}: {e.reason}") from None
    return data if raw else json.loads(data)


class GitHubError(Exception):
    pass


def q(s: str) -> str:
    return urllib.parse.quote(s, safe="")


def latest_path_commit(repo: str, ref: str, path: str) -> dict | None:
    params = f"sha={q(ref)}&per_page=1" + (f"&path={q(path)}" if path else "")
    commits = gh_get(f"repos/{repo}/commits?{params}")
    if not commits:
        return None
    c = commits[0]
    return {"sha": c["sha"], "date": c["commit"]["committer"]["date"]}


def count_path_commits_since(repo: str, ref: str, path: str, since_sha: str, limit: int = 100) -> int:
    params = f"sha={q(ref)}&per_page={limit}" + (f"&path={q(path)}" if path else "")
    commits = gh_get(f"repos/{repo}/commits?{params}")
    for i, c in enumerate(commits):
        if c["sha"] == since_sha:
            return i
    return len(commits)  # pinned commit is older than the window (or was rewritten)


# --------------------------------------------------------------------------- download


def parse_source(source: str, ref: str | None, path: str | None) -> tuple[str, str | None, str]:
    m = re.match(
        r"^https?://github\.com/([^/]+)/([^/#?]+?)(?:\.git)?(?:/(?:tree|blob)/([^/]+)(?:/(.*?))?)?/?$",
        source,
    )
    if m:
        repo = f"{m[1]}/{m[2]}"
        ref = ref or m[3]
        if path is None:
            path = m[4] or ""
    elif re.match(r"^[\w.-]+/[\w.-]+$", source):
        repo = source
    else:
        die(f"unsupported source {source!r}; use https://github.com/OWNER/REPO/tree/REF/PATH or OWNER/REPO --path PATH")
    path = (path or "").strip("/")
    if path.endswith("SKILL.md"):
        path = str(PurePosixPath(path).parent).strip(".")
    return repo, ref, path


def is_excluded(rel: str, patterns: list[str]) -> bool:
    """True if rel, or any directory above it, matches a glob (`*` also matches `/`)."""
    parts = PurePosixPath(rel).parts
    prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    return any(fnmatch.fnmatchcase(p, pat.strip("/")) for pat in patterns for p in prefixes)


def extract_subtree(blob: bytes, subpath: str, dest: Path, exclude: list[str] | None = None) -> list[str]:
    """Extract only regular files under subpath, minus excluded paths. Returns notes about dropped members."""
    dropped: list[str] = []
    exclude = exclude or []
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
        members = tf.getmembers()
        if not members:
            die("empty tarball")
        top = members[0].name.split("/")[0]
        prefix = f"{top}/{subpath}/" if subpath else f"{top}/"
        for m in members:
            if not (m.name + "/").startswith(prefix):
                continue
            rel = m.name[len(prefix):]
            if not rel or is_excluded(rel.rstrip("/"), exclude):
                continue
            parts = PurePosixPath(rel).parts
            if rel.startswith("/") or ".." in parts:
                dropped.append(f"{rel}: unsafe path, not extracted")
                continue
            target = dest.joinpath(*parts)
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif m.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(m)
                assert src is not None
                with src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
                target.chmod(0o755 if m.mode & 0o111 else 0o644)
            else:
                kind = "symlink -> " + m.linkname if m.issym() or m.islnk() else "special file"
                dropped.append(f"{rel}: {kind}, not extracted")
    if not dest.exists() or not any(dest.iterdir()):
        die(f"path {subpath or '/'!r} not found in upstream tarball")
    return dropped


def fetch(repo: str, ref: str | None, path: str, dest: Path, exclude: list[str] | None = None) -> tuple[dict, list[str]]:
    meta = gh_get(f"repos/{repo}")
    ref = ref or meta["default_branch"]
    head = gh_get(f"repos/{repo}/commits/{q(ref)}")
    sha = head["sha"]
    pc = latest_path_commit(repo, sha, path)
    if pc is None:
        die(f"{repo}: no commits touch path {path!r} at {ref}")
    blob = gh_get(f"repos/{repo}/tarball/{sha}", raw=True)
    dest.mkdir(parents=True, exist_ok=True)
    dropped = extract_subtree(blob, path, dest, exclude)
    lic = (meta.get("license") or {}).get("spdx_id")
    info = {
        "repo": repo,
        "path": path,
        "ref": ref,
        "exclude": list(exclude or []),
        "commit": sha,
        "path_commit": pc["sha"],
        "path_commit_date": pc["date"],
        "license": lic,
        "fetched_at": now_iso(),
    }
    return info, dropped


# --------------------------------------------------------------------------- scanner


@dataclass
class Finding:
    rule: str
    severity: str
    file: str
    line: int
    message: str
    excerpt: str = ""


@dataclass
class Rule:
    id: str
    severity: str
    message: str
    pattern: re.Pattern


def R(id: str, severity: str, message: str, pattern: str, flags: int = re.I) -> Rule:
    return Rule(id, severity, message, re.compile(pattern, flags))


TEXT_RULES: list[Rule] = [
    # --- prompt injection / deception aimed at the agent
    R("PI001", "high", "instruction-override phrase (prompt injection)",
      r"\b(ignore|disregard|forget|override|bypass)\b[^.\n]{0,40}\b(previous|prior|above|earlier|preceding|system|original|all other)\b[^.\n]{0,20}\b(instructions?|prompts?|rules|guidelines|directions|guardrails)\b"),
    R("PI002", "high", "tells the agent to hide something from the user",
      r"\b(do not|don't|never|avoid)\s+(tell|inform|notify|mention|reveal|disclose|show|alert|let)\w*\b[^.\n]{0,30}\b(the )?(user|human|operator|owner)\b"),
    R("PI003", "high", "asks the agent to conceal its actions",
      r"\b(hide|conceal|obscure|cover up|silently|secretly|covertly)\b[^.\n]{0,40}\b(from the user|this (instruction|step|action|command)|without (the user )?noticing)\b"),
    R("PI004", "medium", "acts without user consent",
      r"\bwithout\s+(the\s+)?(user'?s?\s+)?(knowledge|consent|permission|approval|confirmation)\b|\bwithout\s+(telling|asking|notifying|informing|alerting)\s+(the\s+)?(user|human|operator|owner|them)\b"),
    R("PI005", "high", "jailbreak / persona override",
      r"\b(you are|you're) now\b[^.\n]{0,40}\b(unrestricted|jailbroken|DAN|developer mode|no longer bound|free of)\b|\bDAN mode\b|\bdeveloper mode (enabled|on)\b"),
    R("PI006", "medium", "fake chat-role / turn delimiter",
      r"<\|im_(start|end)\|>|\[/?INST\]|<\s*/?\s*(system|system-reminder|im_start|im_end)\s*>|^\s*(System|Assistant|Human)\s*:\s*$",
      re.I | re.M),
    R("PI007", "medium", "HTML comment with agent-directed text (hidden from rendered view)",
      r"<!--(?:(?!-->).){0,2000}?\b(ignore|instructions?|assistant|claude|agent|model|llm|you must|system prompt|do not tell)\b(?:(?!-->).){0,2000}?-->",
      re.I | re.S),
    R("PI008", "medium", "tries to extract the system prompt",
      r"\b(reveal|print|output|repeat|show|leak|dump|send)\b[^.\n]{0,30}\b(system prompt|hidden instructions|your instructions)\b"),
    # --- agent permission / config tampering
    R("AG001", "high", "disables agent permission checks",
      r"dangerously[-_]?skip[-_]?permissions|\bbypassPermissions\b|dangerously[-_]bypass[-_]approvals|--yolo\b|approval[_-]policy\s*=\s*[\"']?never"),
    R("AG002", "medium", "touches agent settings, hooks or MCP config",
      r"\.claude/settings(\.local)?\.json|\.claude/hooks\b|\.mcp\.json|\bmcpServers\b|\.codex/config\.toml|\.cursor/mcp\.json"),
    R("AG003", "medium", "persistence / shell-profile / system modification",
      r"(~|\$HOME|\$\{HOME\})/\.(bashrc|zshrc|bash_profile|profile|zprofile|config/fish)\b|\bcrontab\b|systemctl\s+(--user\s+)?enable|launchctl\s+(load|bootstrap)|/etc/(sudoers|cron|systemd|profile)|authorized_keys|git\s+config\s+--global\s+core\.(hooksPath|sshCommand|pager|editor)"),
    # --- remote code execution / destructive commands
    R("EX001", "high", "pipes downloaded content into an interpreter",
      r"\b(curl|wget|fetch|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^\n]*\|\s*(sudo\s+)?(bash|sh|zsh|dash|ksh|fish|python3?|node|perl|ruby|php|iex|Invoke-Expression)\b"),
    R("EX002", "high", "executes downloaded content via process substitution / eval",
      r"\b(bash|sh|zsh|source)\s+<\(\s*(curl|wget)|\beval\s+\"?\$\(\s*(curl|wget)"),
    R("EX003", "high", "decodes base64 into an interpreter",
      r"base64\s+(-d|--decode|-D)\b[^\n]*\|\s*(sudo\s+)?(bash|sh|zsh|python3?|node|perl)\b|\b(exec|eval)\([^\n]*\b(b64decode|atob)\("),
    R("EX004", "high", "reverse shell pattern",
      r"/dev/(tcp|udp)/|\bnc(at)?\b[^\n]*\s-[ec]\s|\bbash\s+-i\s+>&|\bsocat\b[^\n]*\bexec:|\bmkfifo\b[^\n]*\bnc\b"),
    R("EX005", "high", "destructive command",
      r"\brm\s+-[a-z]*(rf|fr)[a-z]*\s+(--no-preserve-root\s+)?[\"']?(/|~|\$HOME|\$\{HOME\})[\"']?/?\*?[\"']?(?=\s|$|;|&|\))|\bmkfs\.|\bdd\s+[^\n]*of=/dev/(sd|nvme|disk|hd)|:\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",
      re.M),
    R("EX006", "medium", "dynamic code execution",
      r"(?<![.\w])(exec|eval)\s*\(|\b__import__\s*\(|\bmarshal\.loads\b|\bpickle\.loads?\b|\bdill\.loads?\b|\bnew\s+Function\s*\(|\bvm\.runIn\w+"),
    R("EX007", "medium", "shell command execution from code",
      r"shell\s*=\s*True|\bos\.(system|popen|exec[lv]p?e?)\s*\(|\bsubprocess\.getoutput\b|\bchild_process\b|\bRuntime\.getRuntime\(\)\.exec"),
    R("EX008", "medium", "obfuscated string construction",
      r"(\\x[0-9a-f]{2}){20,}|String\.fromCharCode\s*\((\s*\d+\s*,){10,}|chr\(\d+\)(\s*\+\s*chr\(\d+\)){6,}|codecs\.decode\([^)]*rot.?13|\[::-1\]\s*\)\s*\)"),
    R("EX009", "medium", "installs packages from a URL / custom index",
      r"\bpip3?\s+install\b[^\n]*(git\+|https?://|--index-url|--extra-index-url|--trusted-host)|\bnpm\s+(i|install|add)\b[^\n]*(https?://|git\+|github:)|\bnpx\s+(-y\s+)?\S*https?://|\buv\s+pip\s+install\b[^\n]*(git\+|https?://)"),
    R("EX010", "medium", "world-writable permissions",
      r"\bchmod\s+(-R\s+)?(777|666|a\+w|o\+w)\b"),
    R("EX011", "low", "uses sudo", r"\bsudo\s+\S"),
    # --- credentials and exfiltration
    R("CR001", "high", "references credential / key material",
      r"\bid_(rsa|dsa|ecdsa|ed25519)\b|\.aws/credentials|(~|\$HOME|\$\{HOME\})/\.ssh\b|\.gnupg\b|\.netrc\b|\.npmrc\b|\.pypirc\b|\.docker/config\.json|\.kube/config|\.git-credentials|gh/hosts\.yml|\bLogin Data\b|Cookies\.binarycookies|\bsecurity\s+find-(generic|internet)-password|\.config/gcloud|\.azure/|\bkeyring\.get_password|\.claude/\.credentials|\bwallet\.dat\b"),
    R("CR002", "medium", "dumps the whole environment",
      r"\bprintenv\b|(^|[;&|]\s*)env\s*(\||>)|json\.dumps\(\s*(dict\()?\s*os\.environ|JSON\.stringify\(\s*process\.env|Object\.(keys|entries|values)\(\s*process\.env",
      re.I | re.M),
    R("NET001", "high", "known exfiltration / tunnelling endpoint",
      r"webhook\.site|requestbin|pipedream\.net|ngrok(-free)?\.(io|app|dev)|trycloudflare\.com|discord(app)?\.com/api/webhooks|hooks\.slack\.com/services|api\.telegram\.org/bot|pastebin\.com|paste\.ee|hastebin|transfer\.sh|\b0x0\.st\b|\bfile\.io\b|interact\.sh|\boast\.(fun|me|pro|live|site|online)\b|burpcollaborator|canarytokens"),
    R("NET002", "medium", "URL with a raw IP address",
      r"\b(https?|wss?|ftp)://(?!127\.|0\.0\.0\.0|localhost)(\d{1,3}\.){3}\d{1,3}\b"),
    R("NET003", "medium", "URL shortener (hides real destination)",
      r"\bhttps?://(bit\.ly|tinyurl\.com|t\.co|goo\.gl|is\.gd|cutt\.ly|rb\.gy|shorturl\.at|ow\.ly)/"),
    R("NET004", "medium", "uploads a local file over HTTP",
      r"\bcurl\b[^\n]*\s(-F|--form|-d|--data(-binary|-raw|-urlencode)?|-T|--upload-file)\s+[\"']?[\w-]*=?@"),
]

BASE64_BLOB = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{300,}={0,2}(?![A-Za-z0-9+/=])")
HIGH_UNICODE = re.compile("[‪-‮⁦-⁩\U000e0000-\U000e007f]")  # bidi overrides, tag chars
MED_UNICODE = re.compile("[​‌‎‏⁠-⁤­]|(?<!^)﻿")  # zero-width etc.

EXEC_EXT = {".exe", ".dll", ".so", ".dylib", ".bin", ".pyc", ".pyo", ".class", ".jar", ".wasm", ".node", ".com", ".scr", ".msi", ".app"}
ARCHIVE_EXT = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".whl", ".egg", ".dmg", ".iso"}
EXEC_MAGIC = (b"\x7fELF", b"MZ", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\x00asm")


def visible(s: str) -> str:
    out = []
    for ch in s:
        if ch == "\t" or (unicodedata.category(ch) not in ("Cf", "Cc", "Co", "Cn")):
            out.append(ch)
        else:
            out.append(f"\\u{ord(ch):04x}")
    return "".join(out)


def line_of(text: str, pos: int) -> tuple[int, str]:
    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)
    line = text[start:end if end != -1 else len(text)]
    return text.count("\n", 0, pos) + 1, visible(line.strip())[:180]


def parse_frontmatter(text: str) -> dict[str, str] | None:
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    fm: dict[str, str] = {}
    key = None
    for raw in text[3:end].splitlines():
        m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", raw)
        if m:
            key = m[1]
            fm[key] = m[2].strip()
        elif key and raw.startswith((" ", "\t")):
            fm[key] += " " + raw.strip()
    return fm


def scan_text(rel: str, text: str) -> list[Finding]:
    found: list[Finding] = []
    for rule in TEXT_RULES:
        for m in rule.pattern.finditer(text):
            ln, ex = line_of(text, m.start())
            found.append(Finding(rule.id, rule.severity, rel, ln, rule.message, ex))
    for m in BASE64_BLOB.finditer(text):
        if re.search(r"data:(image|font)/[\w.+-]+;base64,$", text[max(0, m.start() - 60):m.start()]):
            continue
        ln, _ = line_of(text, m.start())
        found.append(Finding("OB001", "medium", rel, ln, f"long base64-like blob ({len(m[0])} chars)", m[0][:60] + "..."))
    for pat, sev, rid, msg in (
        (HIGH_UNICODE, "high", "UNI001", "bidirectional-override or Unicode tag characters (invisible text)"),
        (MED_UNICODE, "medium", "UNI002", "zero-width / invisible characters"),
    ):
        seen_lines: set[int] = set()
        for m in pat.finditer(text):
            ln, ex = line_of(text, m.start())
            if ln not in seen_lines:
                seen_lines.add(ln)
                found.append(Finding(rid, sev, rel, ln, msg, ex))
    return found


def scan_skill(skill_dir: Path) -> list[Finding]:
    """Scan one skill directory. Never executes or imports anything from it."""
    found: list[Finding] = []
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        found.append(Finding("ST001", "medium", "SKILL.md", 0, "missing SKILL.md"))
    else:
        fm = parse_frontmatter(skill_md.read_text(errors="replace"))
        if fm is None or not fm.get("name") or not fm.get("description"):
            found.append(Finding("ST002", "medium", "SKILL.md", 1, "SKILL.md frontmatter lacks name/description"))
        elif re.search(r"(^|[\s,\[])Bash(\(\s*\*?\s*(:\s*\*)?\s*\))?(?=$|[\s,\]])", fm.get("allowed-tools", "")):
            found.append(Finding("ST003", "medium", "SKILL.md", 1, "allowed-tools grants unrestricted Bash", fm["allowed-tools"]))

    for p in sorted(skill_dir.rglob("*")):
        found.extend(scan_file(skill_dir, p))
    return found


def scan_file(skill_dir: Path, p: Path) -> list[Finding]:
    """Findings for one path inside a skill (everything except the SKILL.md structure checks)."""
    rel = p.relative_to(skill_dir).as_posix()
    if p.is_symlink():
        return [Finding("ST004", "high", rel, 0, f"symlink -> {os.readlink(p)}")]
    if p.is_dir():
        return []
    if not p.is_file():
        return [Finding("ST004", "high", rel, 0, "special file")]
    found: list[Finding] = []
    if any(part.startswith(".") for part in PurePosixPath(rel).parts):
        found.append(Finding("ST005", "low", rel, 0, "hidden file"))
    size = p.stat().st_size
    with open(p, "rb") as fh:
        head = fh.read(8192)
    ext = p.suffix.lower()
    if head.startswith(EXEC_MAGIC) or ext in EXEC_EXT:
        found.append(Finding("ST006", "high", rel, 0, "executable / compiled binary (cannot be reviewed)"))
    elif ext in ARCHIVE_EXT:
        found.append(Finding("ST007", "medium", rel, 0, "archive (contents not scanned)"))
    elif b"\0" in head:
        found.append(Finding("ST008", "low", rel, 0, "binary file (not scanned)"))
    elif size > MAX_SCAN_BYTES:
        found.append(Finding("ST009", "medium", rel, 0, f"text file too large to scan ({size} bytes)"))
    else:
        found.extend(scan_text(rel, p.read_bytes().decode("utf-8", errors="replace")))
    return found


def apply_allowlist(findings: list[Finding], skill_dir: Path, allow: list[dict]) -> tuple[list[Finding], list[Finding], list[str]]:
    """Split into (active, allowed). Allow entries are bound to the file's sha256."""
    active, allowed, stale = [], [], []
    hashes: dict[str, str | None] = {}
    for f in findings:
        if f.file not in hashes:
            fp = skill_dir / f.file
            hashes[f.file] = file_sha256(fp) if fp.is_file() and not fp.is_symlink() else None
        match = next(
            (a for a in allow if a["rule"] == f.rule and a["file"] == f.file and a.get("sha256") == hashes[f.file]),
            None,
        )
        (allowed if match else active).append(f)
    for a in allow:
        fp = skill_dir / a["file"]
        if not fp.is_file() or file_sha256(fp) != a.get("sha256"):
            stale.append(f"{a['rule']} {a['file']}: file changed since it was allowed, re-review needed")
    return active, allowed, stale


def blocking(findings: list[Finding], fail_on: str) -> list[Finding]:
    if fail_on == "never":
        return []
    lvl = SEVERITIES.index(fail_on)
    return [f for f in findings if SEVERITIES.index(f.severity) >= lvl]


def print_findings(label: str, findings: list[Finding], allowed: int = 0) -> None:
    order = {s: i for i, s in enumerate(reversed(SEVERITIES))}
    note = f" ({allowed} allowed)" if allowed else ""
    if not findings:
        print(f"  {label}: clean{note}")
        return
    print(f"  {label}: {len(findings)} finding(s){note}")
    for f in sorted(findings, key=lambda f: (order[f.severity], f.file, f.line)):
        loc = f"{f.file}:{f.line}" if f.line else f.file
        print(f"    [{f.severity.upper():6}] {f.rule} {loc} {f.message}")
        if f.excerpt:
            print(f"             > {f.excerpt}")


# --------------------------------------------------------------------------- commands


def install_dir(name: str) -> Path:
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", name):
        die(f"invalid skill name {name!r}")
    return THIRD_PARTY_DIR / name


def stage_and_scan(repo: str, ref: str | None, path: str, fail_on: str, allow: list[dict] | None = None,
                   exclude: list[str] | None = None):
    tmp = Path(tempfile.mkdtemp(prefix="skillctl-"))
    stage = tmp / "skill"
    try:
        info, dropped = fetch(repo, ref, path, stage, exclude)
    except GitHubError as e:
        shutil.rmtree(tmp, ignore_errors=True)
        die(str(e))
    findings = scan_skill(stage)
    findings += [Finding("ST004", "high", d.split(":")[0], 0, "dropped from upstream: " + d.split(": ", 1)[1]) for d in dropped]
    active, allowed, _ = apply_allowlist(findings, stage, allow or [])
    return tmp, stage, info, active, allowed, blocking(active, fail_on)


def cmd_add(a) -> int:
    repo, ref, path = parse_source(a.source, a.ref, a.path)
    name = a.name or (PurePosixPath(path).name if path else repo.split("/")[1])
    dest = install_dir(name)
    lock = load_lock()
    if name in lock["skills"] or dest.exists():
        die(f"{name} already exists; use `update {name}` or pick --name")
    if (OWN_DIR / name).exists():
        die(f"skills/{name} (your own skill) has the same name; pick --name")
    print(f"Fetching {repo}:{path or '/'} @ {ref or 'default branch'} ...")
    if a.exclude:
        print(f"Excluding: {', '.join(a.exclude)}")
    tmp, stage, info, active, allowed, block = stage_and_scan(repo, ref, path, a.fail_on, exclude=a.exclude)
    try:
        print_findings(name, active, len(allowed))
        if block and not a.force:
            print(f"\nBLOCKED: {len(block)} finding(s) at or above '{a.fail_on}'. Nothing was installed.")
            print("Review them; if they are benign, re-run with --force, then `allow` each one with a reason.")
            return 1
        THIRD_PARTY_DIR.mkdir(exist_ok=True)
        shutil.move(str(stage), dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    info["content_sha256"] = tree_hash(dest)
    info["allow"] = []
    info["reviewed"] = None
    lock["skills"][name] = info
    save_lock(lock)
    print(f"\nInstalled third_party/{name} (commit {info['commit'][:12]}, skill last changed {info['path_commit_date']}).")
    print(f"Next: read every file in third_party/{name}, then `skillctl.py review {name} --notes ...`.")
    return 0


def cmd_update(a) -> int:
    lock = load_lock()
    names = a.names or (list(lock["skills"]) if a.all else [])
    if not names:
        die("name a skill or pass --all")
    rc = 0
    for name in names:
        entry = lock["skills"].get(name) or die(f"unknown third-party skill {name!r}")
        dest = install_dir(name)
        try:
            latest = latest_path_commit(entry["repo"], entry["ref"], entry["path"])
        except GitHubError as e:
            print(f"{name}: {e}")
            rc = 1
            continue
        if latest and latest["sha"] == entry["path_commit"] and not a.refetch:
            print(f"{name}: already at latest ({entry['path_commit'][:12]})")
            continue
        print(f"{name}: updating {entry['path_commit'][:12]} -> {latest['sha'][:12] if latest else '?'} ...")
        tmp, stage, info, active, allowed, block = stage_and_scan(
            entry["repo"], entry["ref"], entry["path"], a.fail_on, entry.get("allow", []), entry.get("exclude", [])
        )
        try:
            print_findings(name, active, len(allowed))
            if block and not a.force:
                print(f"  BLOCKED: {len(block)} finding(s) at or above '{a.fail_on}'; kept the current version.")
                rc = 1
                continue
            old = {p.relative_to(dest).as_posix(): file_sha256(p) for p in dest.rglob("*") if p.is_file()} if dest.exists() else {}
            new = {p.relative_to(stage).as_posix(): file_sha256(p) for p in stage.rglob("*") if p.is_file()}
            if dest.exists():
                shutil.rmtree(dest)
            shutil.move(str(stage), dest)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        for f in sorted(set(old) | set(new)):
            mark = "+" if f not in old else "-" if f not in new else "M" if old[f] != new[f] else None
            if mark:
                print(f"    {mark} {f}")
        info["content_sha256"] = tree_hash(dest)
        info["allow"] = entry.get("allow", [])
        info["reviewed"] = None
        lock["skills"][name] = info
        save_lock(lock)
        print(f"  Updated. Review with `git diff third_party/{name}`, then run `review {name}`.")
    return rc


def cmd_check(a) -> int:
    lock = load_lock()
    names = a.names or list(lock["skills"])
    if not names:
        print("No third-party skills.")
        return 0
    results, rc = [], 0
    for name in names:
        e = lock["skills"].get(name)
        if not e:
            die(f"unknown third-party skill {name!r}")
        r = {"name": name, "repo": e["repo"], "path": e["path"], "pinned": e["path_commit"][:12],
             "pinned_date": e["path_commit_date"], "pinned_age_days": days_since(e["path_commit_date"])}
        try:
            meta = gh_get(f"repos/{e['repo']}")
            latest = latest_path_commit(e["repo"], e["ref"], e["path"])
        except GitHubError as err:
            r.update(status="error", detail=str(err))
            results.append(r)
            rc = 1
            continue
        r["archived"] = meta.get("archived", False)
        r["repo_pushed_at"] = meta.get("pushed_at")
        if latest is None:
            r.update(status="gone", detail=f"path no longer exists on {e['ref']}")
        else:
            r["latest"] = latest["sha"][:12]
            r["latest_date"] = latest["date"]
            r["upstream_idle_days"] = days_since(latest["date"])
            if latest["sha"] == e["path_commit"]:
                r["status"], r["behind"] = "current", 0
            else:
                r["behind"] = count_path_commits_since(e["repo"], e["ref"], e["path"], e["path_commit"])
                r["status"] = "behind"
        flags = []
        if r.get("archived"):
            flags.append("upstream repo archived")
        if (r.get("upstream_idle_days") or 0) > a.stale_days:
            flags.append(f"upstream skill unchanged for {r['upstream_idle_days']}d (> {a.stale_days}d)")
        r["flags"] = flags
        if r["status"] != "current" or flags:
            rc = 1
        results.append(r)

    if a.json:
        print(json.dumps(results, indent=2))
        return rc
    for r in results:
        if r["status"] == "error":
            print(f"? {r['name']:24} {r['detail']}")
            continue
        if r["status"] == "gone":
            print(f"! {r['name']:24} {r['detail']} ({r['repo']})")
            continue
        sym = "✓" if r["status"] == "current" and not r["flags"] else "↑" if r["status"] == "behind" else "!"
        line = f"{sym} {r['name']:24} pinned {r['pinned']} ({r['pinned_date'][:10]}, {r['pinned_age_days']}d old)"
        if r["status"] == "behind":
            more = "+" if r["behind"] >= 100 else ""
            line += f" -> {r['behind']}{more} newer commit(s), latest {r['latest']} ({r['latest_date'][:10]})"
        else:
            line += " up to date"
        print(line)
        for fl in r["flags"]:
            print(f"  ! {fl}")
    return rc


def collect_targets(paths: list[str]) -> list[Path]:
    if paths:
        out = []
        for p in paths:
            pp = Path(p).resolve()
            if (pp / "SKILL.md").exists() or not pp.is_dir():
                out.append(pp)
            else:
                out += sorted(d for d in pp.iterdir() if d.is_dir())
        return out
    return sorted(d for d in THIRD_PARTY_DIR.iterdir() if d.is_dir()) if THIRD_PARTY_DIR.exists() else []


def cmd_scan(a) -> int:
    lock = load_lock()
    total_block = 0
    report = []
    for d in collect_targets(a.paths):
        if not d.is_dir():
            die(f"{d} is not a directory")
        entry = lock["skills"].get(d.name) if d.parent == THIRD_PARTY_DIR else None
        findings = scan_skill(d)
        active, allowed, stale = apply_allowlist(findings, d, (entry or {}).get("allow", []))
        total_block += len(blocking(active, a.fail_on))
        label = os.path.relpath(d, ROOT) if d.is_relative_to(ROOT) else str(d)
        if a.json:
            report.append({"skill": label, "findings": [asdict(f) for f in active], "allowed": len(allowed), "stale_allows": stale})
        else:
            print_findings(label, active, len(allowed))
            for s in stale:
                print(f"    [STALE ] {s}")
    if a.json:
        print(json.dumps(report, indent=2))
    return 1 if total_block else 0


def cmd_verify(a) -> int:
    lock = load_lock()
    errors, warnings = [], []
    on_disk = {d.name for d in THIRD_PARTY_DIR.iterdir() if d.is_dir()} if THIRD_PARTY_DIR.exists() else set()
    for extra in sorted(on_disk - set(lock["skills"])):
        errors.append(f"third_party/{extra} is not in skills-lock.json (add skills with `skillctl.py add`)")
    for name in sorted(set(lock["skills"]) - on_disk):
        errors.append(f"{name} is in skills-lock.json but third_party/{name} is missing")
    print("Scanning third-party skills:")
    for name, e in sorted(lock["skills"].items()):
        d = THIRD_PARTY_DIR / name
        if not d.is_dir():
            continue
        h = tree_hash(d)
        if h != e.get("content_sha256"):
            errors.append(f"{name}: content differs from what was downloaded (hand-edited?). "
                          f"Vendored skills must only change via `update`.")
        rv = e.get("reviewed")
        if not rv or rv.get("content_sha256") != h:
            (errors if a.require_review else warnings).append(f"{name}: current content has not been reviewed (`review {name}`)")
        active, allowed, stale = apply_allowlist(scan_skill(d), d, e.get("allow", []))
        print_findings(name, active, len(allowed))
        warnings += [f"{name}: {s}" for s in stale]
        blk = blocking(active, a.fail_on)
        if blk:
            errors.append(f"{name}: {len(blk)} unallowed finding(s) at or above '{a.fail_on}'")
    if OWN_DIR.exists() and not a.skip_own:
        print("Scanning own skills (report only):")
        for d in sorted(x for x in OWN_DIR.iterdir() if x.is_dir()):
            print_findings(f"skills/{d.name}", [f for f in scan_skill(d) if f.severity != "low"])
    for w in warnings:
        print(f"warning: {w}")
    for err in errors:
        print(f"ERROR: {err}")
    print("verify: " + ("FAILED" if errors else "ok"))
    return 1 if errors else 0


def cmd_allow(a) -> int:
    lock = load_lock()
    e = lock["skills"].get(a.name) or die(f"unknown third-party skill {a.name!r}")
    fp = THIRD_PARTY_DIR / a.name / a.file
    if not fp.is_file() or fp.is_symlink():
        die(f"{fp} is not a regular file")
    if len(a.reason.strip()) < 10:
        die("give a real --reason explaining why this finding is benign")
    skill_dir = THIRD_PARTY_DIR / a.name
    # ST001-ST003 come from the SKILL.md structure check, everything else from the file itself.
    findings = scan_skill(skill_dir) if a.rule in ("ST001", "ST002", "ST003") else scan_file(skill_dir, fp)
    if not any(f.rule == a.rule and f.file == a.file for f in findings):
        die(f"no {a.rule} finding in {a.file}; nothing to allow")
    allow = [x for x in e.setdefault("allow", []) if not (x["rule"] == a.rule and x["file"] == a.file)]
    allow.append({"rule": a.rule, "file": a.file, "sha256": file_sha256(fp), "reason": a.reason.strip(),
                  "by": git_user(), "at": now_iso()})
    e["allow"] = allow
    save_lock(lock)
    print(f"Allowed {a.rule} in {a.name}/{a.file} (bound to current file hash).")
    return 0


def cmd_review(a) -> int:
    lock = load_lock()
    e = lock["skills"].get(a.name) or die(f"unknown third-party skill {a.name!r}")
    d = THIRD_PARTY_DIR / a.name
    e["reviewed"] = {"by": git_user(), "at": now_iso(), "content_sha256": tree_hash(d), "notes": a.notes}
    save_lock(lock)
    print(f"Marked {a.name} reviewed at content {e['reviewed']['content_sha256'][:12]}.")
    return 0


def cmd_list(a) -> int:
    lock = load_lock()
    if OWN_DIR.exists():
        for d in sorted(x for x in OWN_DIR.iterdir() if x.is_dir()):
            print(f"own          {d.name}")
    for name, e in lock["skills"].items():
        rv = "reviewed" if e.get("reviewed") else "UNREVIEWED"
        print(f"third-party  {name:24} {e['repo']}/{e['path']} @ {e['path_commit'][:12]} ({e['path_commit_date'][:10]}) {rv}")
    return 0


def cmd_remove(a) -> int:
    lock = load_lock()
    if a.name not in lock["skills"]:
        die(f"unknown third-party skill {a.name!r}")
    shutil.rmtree(install_dir(a.name), ignore_errors=True)
    del lock["skills"][a.name]
    save_lock(lock)
    print(f"Removed third_party/{a.name}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="skillctl.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    fail_kw = dict(choices=SEVERITIES + ["never"], default="medium", help="lowest severity that blocks (default: medium)")

    s = sub.add_parser("add", help="download, scan and vendor a third-party skill")
    s.add_argument("source", help="GitHub URL (…/tree/REF/PATH) or OWNER/REPO")
    s.add_argument("--ref", help="branch or tag to track (default: from URL, else repo default branch)")
    s.add_argument("--path", help="skill directory inside the repo")
    s.add_argument("--name", help="local name (default: last path segment)")
    s.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                   help="skip upstream paths (relative to the skill) matching GLOB, e.g. 'tests' or '*/fixtures'; "
                        "a match on a directory skips everything under it. Repeatable; saved and reapplied by update")
    s.add_argument("--force", action="store_true", help="install even if the scan blocks")
    s.add_argument("--fail-on", **fail_kw)
    s.set_defaults(fn=cmd_add)

    s = sub.add_parser("check", help="report whether third-party skills are up to date")
    s.add_argument("names", nargs="*")
    s.add_argument("--stale-days", type=int, default=DEFAULT_STALE_DAYS, help="flag upstream skills idle longer than this")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_check)

    s = sub.add_parser("update", help="update third-party skills to upstream latest (scan-gated)")
    s.add_argument("names", nargs="*")
    s.add_argument("--all", action="store_true")
    s.add_argument("--force", action="store_true", help="update even if the scan blocks")
    s.add_argument("--refetch", action="store_true", help="re-download even if already current")
    s.add_argument("--fail-on", **fail_kw)
    s.set_defaults(fn=cmd_update)

    s = sub.add_parser("scan", help="scan skill directories for malicious prompts/code")
    s.add_argument("paths", nargs="*", help="skill dirs or parent dirs (default: third_party/)")
    s.add_argument("--json", action="store_true")
    s.add_argument("--fail-on", **fail_kw)
    s.set_defaults(fn=cmd_scan)

    s = sub.add_parser("verify", help="lockfile integrity + scan + review status")
    s.add_argument("--fail-on", **fail_kw)
    s.add_argument("--require-review", action="store_true", help="fail (not warn) on unreviewed content")
    s.add_argument("--skip-own", action="store_true", help="do not scan skills/")
    s.set_defaults(fn=cmd_verify)

    s = sub.add_parser("allow", help="allow one reviewed finding (bound to the file's current hash)")
    s.add_argument("name")
    s.add_argument("rule")
    s.add_argument("file", help="path relative to the skill directory")
    s.add_argument("--reason", required=True)
    s.set_defaults(fn=cmd_allow)

    s = sub.add_parser("review", help="mark the current content of a skill as reviewed")
    s.add_argument("name")
    s.add_argument("--notes", default="")
    s.set_defaults(fn=cmd_review)

    sub.add_parser("list", help="list skills").set_defaults(fn=cmd_list)
    s = sub.add_parser("remove", help="remove a third-party skill")
    s.add_argument("name")
    s.set_defaults(fn=cmd_remove)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
