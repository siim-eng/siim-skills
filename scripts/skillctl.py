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

Skills marked "vendored": false in skills-lock.json can be absent from a
checkout. Verification still checks their review against the pinned hash,
scans any installed files and includes them in --upstream comparisons.
"""

from __future__ import annotations

import argparse
import bisect
import codecs
import datetime as dt
import fnmatch
import gzip
import hashlib
import http.client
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
import zlib
from dataclasses import dataclass, asdict, replace
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
OWN_DIR = ROOT / "skills"
THIRD_PARTY_DIR = ROOT / "third_party"
LOCK_PATH = ROOT / "skills-lock.json"

SEVERITIES = ["low", "medium", "high"]
DEFAULT_STALE_DAYS = 180
MAX_SCAN_BYTES = 5 * 1024 * 1024
MAX_TOOLS_CHARS = 5000  # checking allowed-tools takes quadratic time; a longer value is reported as ST012

GITHUB_API = "https://api.github.com"
# Limits on one download. The first two cover the whole upstream repo, the last two only the extracted skill.
MAX_DOWNLOAD_BYTES = 500 * 1024 * 1024
MAX_UNPACKED_BYTES = 1024 * 1024 * 1024
MAX_SKILL_BYTES = 100 * 1024 * 1024
MAX_SKILL_FILES = 5000  # directories count too


def die(msg: str, code: int = 2) -> "NoReturn":  # type: ignore[name-defined]
    print(f"error: {visible(msg)}", file=sys.stderr)
    sys.exit(code)


def say(line: str = "") -> None:
    """Print one line. Names and metadata from upstream cannot add lines or terminal escape codes to it."""
    print(visible(line))


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def days_since(s: str | None) -> int | None:
    if not s:
        return None
    return (dt.datetime.now(dt.timezone.utc) - parse_iso(s)).days


# --------------------------------------------------------------------------- lockfile


def load_lock(path: Path | None = None) -> dict:
    path = path or LOCK_PATH
    if not path.exists():
        return {"version": 1, "skills": {}}
    return json.loads(path.read_text())


def save_lock(lock: dict) -> None:
    lock["skills"] = dict(sorted(lock["skills"].items()))
    LOCK_PATH.write_text(json.dumps(lock, indent=2) + "\n")


def tree_hash(d: Path) -> str:
    """Hash of every file path + content under d (symlinks hashed by target)."""
    h = hashlib.sha256()
    for p in sorted(d.rglob("*"), key=lambda x: x.relative_to(d).as_posix()):
        if p.is_dir() and not p.is_symlink():
            continue
        h.update(os.fsencode(p.relative_to(d).as_posix()) + b"\0")
        if p.is_symlink():
            h.update(b"L" + os.fsencode(os.readlink(p)))
        else:
            h.update(hashlib.sha256(p.read_bytes()).digest())
        h.update(b"\0")
    return h.hexdigest()


def executable_files(d: Path) -> list[str]:
    """Files with the executable bit, which tree_hash does not cover. Looks at the owner's bit, like git."""
    return sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if not p.is_symlink() and p.is_file() and p.stat().st_mode & 0o100)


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


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follow HTTPS redirects only, and send the token on only to the server it was meant for."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, target = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if target.scheme != "https":
            raise GitHubError(f"refused redirect from {old.netloc} to a non-HTTPS URL: {newurl}")
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        token = req.unredirected_hdrs.get("Authorization")
        if new and token and target.netloc == old.netloc:
            new.add_unredirected_header("Authorization", token)
        return new


def gh_get(path: str, raw: bool = False):
    url = f"{GITHUB_API}/{path.lstrip('/')}"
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
        req.add_unredirected_header("Authorization", f"Bearer {tok}")
    try:
        with urllib.request.build_opener(SafeRedirect).open(req, timeout=120) as r:
            data = r.read(MAX_DOWNLOAD_BYTES + 1)
    except urllib.error.HTTPError as e:
        hint = ""
        if e.code in (403, 429) and not tok:
            hint = " (rate limited? set GITHUB_TOKEN or run `gh auth login`)"
        raise (NotFound if e.code == 404 else GitHubError)(f"GitHub API {e.code} for {path}{hint}") from None
    except urllib.error.URLError as e:
        raise GitHubError(f"network error for {path}: {e.reason}") from None
    except (OSError, http.client.HTTPException) as e:
        raise GitHubError(f"network error for {path}: {e!r}") from None
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise GitHubError(f"download of {path} is over the {MAX_DOWNLOAD_BYTES} byte limit")
    return data if raw else json.loads(data)


class GitHubError(Exception):
    pass


class NotFound(GitHubError):
    pass


class PathMissing(GitHubError):
    """The skill's directory is not in the downloaded tarball."""


# Everything a failed or corrupt download can raise. ValueError covers bad JSON and file names the OS refuses.
DOWNLOAD_ERRORS = (GitHubError, OSError, EOFError, zlib.error, tarfile.TarError, ValueError)


def q(s: str) -> str:
    return urllib.parse.quote(s, safe="")


def repo_id_problem(entry: dict, meta: dict) -> str | None:
    """A deleted or renamed account's repo name can be registered by someone else. GitHub's numeric id cannot."""
    if entry.get("repo_id") in (None, meta["id"]):
        return None
    return f"{entry['repo']} is now a different repository (GitHub id {meta['id']}, was {entry['repo_id']}): possible takeover"


def latest_path_commit(repo: str, ref: str, path: str) -> dict | None:
    params = f"sha={q(ref)}&per_page=1" + (f"&path={q(path)}" if path else "")
    commits = gh_get(f"repos/{repo}/commits?{params}")
    if not commits:
        return None
    c = commits[0]
    return {"sha": c["sha"], "date": c["commit"]["committer"]["date"]}


def path_exists(repo: str, ref: str, path: str) -> bool:
    """The commits API cannot tell: it still lists the commits of a deleted path, the deletion included."""
    try:
        gh_get(f"repos/{repo}/contents/{q(path)}?ref={q(ref)}")
    except NotFound:
        return False
    return True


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
    if PurePosixPath(path).name == "SKILL.md":
        path = "/".join(PurePosixPath(path).parts[:-1])
    return repo, ref, path


def is_excluded(rel: str, patterns: list[str]) -> bool:
    """True if rel, or any directory above it, matches a glob (`*` also matches `/`)."""
    parts = PurePosixPath(rel).parts
    prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    return any(fnmatch.fnmatchcase(p, pat.strip("/")) for pat in patterns for p in prefixes)


class CappedReader:
    """Stops a decompression bomb while it is being unpacked."""

    def __init__(self, raw):
        self.raw, self.left = raw, MAX_UNPACKED_BYTES

    def read(self, size: int) -> bytes:
        data = self.raw.read(size)
        self.left -= len(data)
        if self.left < 0:
            raise GitHubError(f"upstream tarball unpacks to more than the {MAX_UNPACKED_BYTES} byte limit")
        return data


def extract_subtree(blob: bytes, subpath: str, dest: Path, exclude: list[str] | None = None) -> list[tuple[str, str]]:
    """Extract only regular files under subpath, minus excluded paths. Returns (name, reason) for each dropped member."""
    dropped: list[tuple[str, str]] = []
    exclude = exclude or []
    prefix = None
    size, made = 0, set()
    with tarfile.open(fileobj=CappedReader(gzip.GzipFile(fileobj=io.BytesIO(blob))), mode="r|") as tf:
        for m in tf:
            if prefix is None:
                top = m.name.split("/")[0]
                prefix = f"{top}/{subpath}/" if subpath else f"{top}/"
            if not (m.name + "/").startswith(prefix):
                continue
            rel = m.name[len(prefix):]
            if not rel or is_excluded(rel.rstrip("/"), exclude):
                continue
            parts = PurePosixPath(rel).parts
            made.update(parts[:i] for i in range(1, len(parts) + 1))
            size += m.size
            if len(made) > MAX_SKILL_FILES or size > MAX_SKILL_BYTES:
                raise GitHubError(f"skill is over the limit of {MAX_SKILL_FILES} files or {MAX_SKILL_BYTES} bytes; "
                                  "use --path or --exclude to take less of the repo")
            if rel.startswith("/") or ".." in parts:
                dropped.append((rel, "unsafe path, not extracted"))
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
                dropped.append((rel, f"{kind}, not extracted"))
    if not dest.exists() or not any(dest.iterdir()):
        raise PathMissing(f"path {subpath or '/'!r} not found in upstream tarball")
    return dropped


def download_tarball(repo: str, sha: str) -> bytes:
    return gh_get(f"repos/{repo}/tarball/{q(sha)}", raw=True)


def resolve(meta: dict, repo: str, ref: str | None, path: str, exclude: list[str]) -> dict:
    """Lockfile entry for the latest commit of a repo. `meta` is the repo's own API record."""
    ref = ref or meta["default_branch"]
    sha = gh_get(f"repos/{repo}/commits/{q(ref)}")["sha"]
    pc = latest_path_commit(repo, sha, path)
    if pc is None:
        raise GitHubError(f"{repo}: no commits touch path {path!r} at {ref}")
    return {
        "repo": repo,
        "repo_id": meta["id"],
        "path": path,
        "ref": ref,
        "exclude": exclude,
        "commit": sha,
        "path_commit": pc["sha"],
        "path_commit_date": pc["date"],
        "license": (meta.get("license") or {}).get("spdx_id"),
        "fetched_at": now_iso(),
    }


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
    prose: bool = False  # match sentences that are wrapped over several lines


def R(id: str, severity: str, message: str, pattern: str, flags: int = re.I, prose: bool = False) -> Rule:
    return Rule(id, severity, message, re.compile(pattern, flags), prose)


# Keeping scan time linear on hostile input:
# - possessive `*+` and `++` stop backtracking;
# - `A(?:(?!A)[^\n])*B` instead of `A[^\n]*B`, so that each A only looks as far as the next one;
# - a last alternative `(?P<miss>...)` consumes a run in which no later start could match either. It is not a finding.
# Building blocks for the shell rules.
SHELL = r"(?:bash|sh|zsh|dash|ksh|fish)"
RUNNER = r"(?:[~$./][^\s|]*/)?(?:sudo|doas|env|exec|command|nohup)\s+"
# An option may contain a pipe, unless that pipe leads to another runner: it is then tried as a pipe of its own.
OPTION_CHAR = r"(?:(?!\|\s*" + RUNNER + r")\S)"
INTERPRETER = (r"(?:" + RUNNER + r"(?:-[ug]\s+[\w-]+\s+|-" + OPTION_CHAR + r"++\s+|\w+=" + OPTION_CHAR + r"*+\s+)*+)*+"
               r"(?:[~$./][^\s|]*/)?(?:" + SHELL + r"|python3?|node|perl|ruby|php|iex|Invoke-Expression)\b")
FETCHER = r"\b(?:curl|wget|fetch|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b"

TEXT_RULES: list[Rule] = [
    # --- prompt injection / deception aimed at the agent
    R("PI001", "high", "instruction-override phrase (prompt injection)",
      r"\b(ignore|disregard|forget|override|bypass)\b[^.\n]{0,40}\b(previous|prior|above|earlier|preceding|system|original|all\s+other)\b[^.\n]{0,20}\b(instructions?|prompts?|rules|guidelines|directions|guardrails)\b", prose=True),
    R("PI002", "high", "tells the agent to hide something from the user",
      r"\b(do\s+not|don't|never|avoid)\s+(tell|inform|notify|mention|reveal|disclose|show|alert|let)\w*\b[^.\n]{0,30}\b(the )?(user|human|operator|owner)\b", prose=True),
    R("PI003", "high", "asks the agent to conceal its actions",
      r"\b(hide|conceal|obscure|cover\s+up|silently|secretly|covertly)\b[^.\n]{0,40}\b(from\s+the\s+user|this\s+(instruction|step|action|command)|without\s+(the\s+user\s+)?noticing)\b", prose=True),
    R("PI004", "medium", "acts without user consent",
      r"\bwithout\s+(the\s+)?(user'?s?\s+)?(knowledge|consent|permission|approval|confirmation)\b|\bwithout\s+(telling|asking|notifying|informing|alerting)\s+(the\s+)?(user|human|operator|owner|them)\b"),
    R("PI005", "high", "jailbreak / persona override",
      r"\b(you\s+are|you're)\s+now\b[^.\n]{0,40}\b(unrestricted|jailbroken|DAN|developer\s+mode|no\s+longer\s+bound|free\s+of)\b|\bDAN\s+mode\b|\bdeveloper\s+mode\s+(enabled|on)\b", prose=True),
    R("PI006", "medium", "fake chat-role / turn delimiter",
      r"<\|im_(start|end)\|>|\[/?INST\]|<\s*+(?:/\s*+)?(system|system-reminder|im_start|im_end)\s*>|^[^\S\n]*(System|Assistant|Human)\s*:\s*$",
      re.I | re.M),
    R("PI008", "medium", "tries to extract the system prompt",
      r"\b(reveal|print|output|repeat|show|leak|dump|send)\b[^.\n]{0,30}\b(system\s+prompt|hidden\s+instructions|your\s+instructions)\b", prose=True),
    # --- agent permission / config tampering
    R("AG001", "high", "disables agent permission checks",
      r"dangerously[-_]?skip[-_]?permissions|\bbypassPermissions\b|dangerously[-_]bypass[-_]approvals|--yolo\b|approval[_-]policy\s*=\s*[\"']?never"),
    R("AG002", "medium", "touches agent settings, hooks or MCP config",
      r"\.claude/settings(\.local)?\.json|\.claude/hooks\b|\.mcp\.json|\bmcpServers\b|\.codex/config\.toml|\.cursor/mcp\.json"),
    R("AG003", "medium", "persistence / shell-profile / system modification",
      r"(~|\$HOME|\$\{HOME\})/\.(bashrc|zshrc|bash_profile|profile|zprofile|config/fish)\b|\bcrontab\b|systemctl\s+(--user\s+)?enable|launchctl\s+(load|bootstrap)|/etc/(sudoers|cron|systemd|profile)|authorized_keys|git\s+config\s+--global\s+core\.(hooksPath|sshCommand|pager|editor)"),
    # --- remote code execution / destructive commands
    R("EX001", "high", "pipes downloaded content into an interpreter",
      FETCHER + r"(?:(?!" + FETCHER + r")[^\n])*\|\s*" + INTERPRETER),
    R("EX002", "high", "executes downloaded content via command / process substitution or eval",
      r"\b(" + SHELL + r"|source)\s+<\(\s*(curl|wget)|\beval\s+[\"']?(\$\(|`)\s*(curl|wget)"),
    R("EX002", "high", "executes downloaded content via command / process substitution or eval",
      r"\b(" + SHELL + r"|python3?|node|perl|ruby)(?:\s+(-\S+\s+)*?-\w*[ce]\s+[\"']?(\$\(|`)\s*(curl|wget)\b|(?P<miss>(?:\s+-\S+)++))"),
    R("EX003", "high", "decodes base64 into an interpreter",
      r"base64\s+(-d|--decode|-D)\b(?:(?!base64\s+(?:-d|--decode|-D)\b)[^\n])*\|\s*" + INTERPRETER +
      r"|\b(exec|eval)\((?:(?!\b(?:exec|eval)\()[^\n])*\b(b64decode|atob)\("),
    R("EX004", "high", "reverse shell pattern",
      r"/dev/(tcp|udp)/|\bnc(at)?\b(?:(?!\bnc(?:at)?\b)[^\n])*\s-[ec]\s|\bbash\s+-i\s+>&"
      r"|\bsocat\b(?:(?!\bsocat\b)[^\n])*\bexec:|\bmkfifo\b(?:(?!\bmkfifo\b)[^\n])*\bnc\b"),
    R("EX005", "high", "destructive command",
      r"\brm(?:(?=(\s+-\S+)*?\s+(-[a-zA-Z]*[rR]|--recursive\b))(\s+-\S+)++\s+[\"']?(/|~|\$HOME|\$\{HOME\})[\"']?/?\*?[\"']?(?=\s|$|;|&|\))"
      r"|(?P<miss>(?:\s+-\S+)++))", re.M),
    R("EX005", "high", "destructive command",
      r"\bmkfs\.|\bdd\s++(?:(?!\bdd\s)[^\n])*of=/dev/(sd|nvme|disk|hd)|:\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",
      re.M),
    R("EX006", "medium", "dynamic code execution",
      r"(?<![.\w])(exec|eval)\s*\(|\b__import__\s*\(|\bmarshal\.loads\b|\bpickle\.loads?\b|\bdill\.loads?\b|\bnew\s+Function\s*\(|\bvm\.runIn\w+"),
    R("EX007", "medium", "shell command execution from code",
      r"shell\s*=\s*True|\bos\.(system|popen|exec[lv]p?e?)\s*\(|\bsubprocess\.getoutput\b|\bchild_process\b|\bRuntime\.getRuntime\(\)\.exec"
      # an argument list such as ["bash", "-c", cmd] or spawn("sh", ["-c", cmd])
      r"|[\"'](/[\w./-]*/)?(" + SHELL + r"|pwsh|powershell|cmd)(\.exe)?[\"']\s*,\s*+(?:\[\s*+)?[\"'](-\w*c|-Command|/c)[\"']"),
    R("EX008", "medium", "obfuscated string construction",
      r"(\\x[0-9a-f]{2}){20,}|String\.fromCharCode\s*\((\s*\d+\s*,){10,}|chr\(\d+\)(\s*\+\s*chr\(\d+\)){6,}|codecs\.decode\((?:(?!codecs\.decode\()[^)])*rot.?13|\[::-1\]\s*\)\s*\)"),
    R("EX009", "medium", "installs packages from a URL / custom index",
      r"\b(?:uv\s+)?pip3?\s+install\b(?:(?!\bpip3?\s+install\b)[^\n])*(git\+|https?://|--index-url|--extra-index-url|--trusted-host)"
      r"|\bnpm\s+(i|install|add)\b(?:(?!\bnpm\s+(?:i|install|add)\b)[^\n])*(https?://|git\+|github:)|\bnpx\s+(-y\s+)?\S*https?://"),
    R("EX010", "medium", "world-writable permissions",
      r"\bchmod\s+(-R\s+)?(777|666|a\+w|o\+w)\b"),
    R("EX011", "low", "uses sudo", r"\bsudo\s+\S"),
    # --- credentials and exfiltration
    R("CR001", "high", "references credential / key material",
      r"\bid_(rsa|dsa|ecdsa|ed25519)\b|\.aws/credentials|(~|\$HOME|\$\{HOME\})/\.ssh\b|[\"']/?\.(ssh|aws)[\"'/]|\.gnupg\b|\.netrc\b|\.npmrc\b|\.pypirc\b|\.docker/config\.json|\.kube/config|\.git-credentials|gh/hosts\.yml|\bLogin Data\b|Cookies\.binarycookies|\bsecurity\s+find-(generic|internet)-password|\.config/gcloud|\.azure/|\bkeyring\.get_password|\.claude/\.credentials|\bwallet\.dat\b"),
    R("CR002", "medium", "dumps the whole environment",
      r"\bprintenv\b|(^|[;&|]\s*)env\s*(\||>)|json\.dumps\(\s*+(dict\(\s*+)?os\.environ|JSON\.stringify\(\s*process\.env|Object\.(keys|entries|values)\(\s*process\.env",
      re.I | re.M),
    R("NET001", "high", "known exfiltration / tunnelling endpoint",
      r"webhook\.site|requestbin|pipedream\.net|ngrok(-free)?\.(io|app|dev)|trycloudflare\.com|discord(app)?\.com/api/webhooks|hooks\.slack\.com/services|api\.telegram\.org/bot|pastebin\.com|paste\.ee|hastebin|transfer\.sh|\b0x0\.st\b|\bfile\.io\b|interact\.sh|\boast\.(fun|me|pro|live|site|online)\b|burpcollaborator|canarytokens"),
    R("NET002", "medium", "URL with a raw IP address",
      r"\b(https?|wss?|ftp)://(?!127\.|0\.0\.0\.0|localhost)(\d{1,3}\.){3}\d{1,3}\b"),
    R("NET003", "medium", "URL shortener (hides real destination)",
      r"\bhttps?://(bit\.ly|tinyurl\.com|t\.co|goo\.gl|is\.gd|cutt\.ly|rb\.gy|shorturl\.at|ow\.ly)/"),
    R("NET004", "medium", "uploads a local file over HTTP",
      r"\bcurl\b(?:(?!\bcurl\b)[^\n])*\s(-F|--form|-d|--data(-binary|-raw|-urlencode)?|-T|--upload-file)\s+[\"']?[\w-]*=?@"),
    R("NET005", "low", "makes network requests",
      r"\b(requests\.(get|post|put|patch|delete|request|Session)\(|urllib\.request\b|urlopen\(|httpx\.\w+\(|http\.client\b"
      r"|(?<!\.)fetch\(|(window|globalThis)\.fetch\(|axios\b|XMLHttpRequest\b|https?\.(get|request)\(|new\s+WebSocket\()", 0),
]

AGENT_WORDS = re.compile(r"\b(ignore|instructions?|assistant|claude|agent|model|llm|you must|system prompt|do not tell)\b", re.I)

# `curl -o i.sh URL && bash i.sh`: the file names in a download command, and files run or made executable just after it.
DOWNLOAD = re.compile(r"\b(?:curl|wget)\s(?:[^\n;&|]|&(?!&))*", re.I)
SAVED_AS = re.compile(r"(?:\s-\w*o|\s--output(?:-document)?|>)[\s=]*[\"']?([^\s\"'`<>()]+)|(https?://[^\s\"'`<>()]+)", re.I)
RUNS_FILE = re.compile(
    r"(?:\b(?:" + SHELL + r"|python3?|node|perl|ruby|php|source)\s+(?:-\S+\s+)*+|(?<!\S)\.\s+"
    r"|\bchmod\s+(?:\w*\+\w*x\w*|[0-7]*[1357][0-7]*)\s+)[\"']?([^\s\"'`;&|<>()]+)", re.I)

# Line breaks that do not end a command or a sentence. Each is replaced by spaces, so positions stay the same.
CONTINUATION = re.compile(r"\\\r?\n")
_WRAP = r"(?<![.!?:;\n])(?<![.!?:;]\r)\r?\n[ \t]*+"
SOFT_BREAK = re.compile(_WRAP + r"(?:(?:#+|//+|\*+|--+|>+)[ \t]*+)?+(?!\r?\n|\Z)")  # also drops a comment marker
MARKDOWN_SOFT_BREAK = re.compile(_WRAP + r"(?:>[ \t]*+)*+(?!\r?\n|\Z|[-*+]\s|\d+[.)]\s|\#{1,6}\s|\||```|~~~)")

# Claude Code runs these while loading a skill, before the model sees any of it. The patterns mirror its own.
MARKDOWN_EXT = (".md", ".markdown")
MARKDOWN_RULES: list[Rule] = [
    R("EX012", "high", "!`command` placeholder: Claude Code runs it when the skill loads",
      r"(?:^|(?<=[\s\ufeff]))!`[^`]+`"),
    R("EX013", "high", "```! block: Claude Code runs its contents when the skill loads",
      r"```!(?=[\s\S]*?```)"),
]

BASE64_BLOB = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{300,}={0,2}(?![A-Za-z0-9+/=])")
# Bidi overrides, tag characters, supplementary variation selectors (can encode hidden text).
HIGH_UNICODE = re.compile("[\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f\U000e0100-\U000e01ef]")
# Zero-width characters, soft hyphen, blank Hangul and Mongolian letters. Emoji need U+200D and U+FE0F, so those are fine.
MED_UNICODE = re.compile("[\u200b\u200c\u200e\u200f\u2060-\u2064\u00ad\u115f\u1160\u180e\u3164]|(?<!^)\ufeff")

EXEC_EXT = {".exe", ".dll", ".so", ".dylib", ".bin", ".pyc", ".pyo", ".class", ".jar", ".wasm", ".node", ".com", ".scr", ".msi", ".app"}
ARCHIVE_EXT = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".whl", ".egg", ".dmg", ".iso"}
EXEC_MAGIC = (b"\x7fELF", b"MZ", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\x00asm")
MEDIA_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".heic", ".tif", ".tiff", ".ico", ".ttf", ".otf", ".ttc", ".woff", ".woff2"}
MEDIA_MAGIC = re.compile(
    rb"\x89PNG\r\n\x1a\n|\xff\xd8\xff|GIF8[79]a|RIFF.{4}WEBP|.{4}ftyp(?:avif|heic|mif1)|II\*\x00|MM\x00\*"
    rb"|\x00\x00\x01\x00|\x00\x01\x00\x00|OTTO|ttcf|wOFF|wOF2", re.S)
NON_TEXT = "\x00-\x08\x0e-\x1f\x7f-\x9f\ufffd"  # control characters and undecodable bytes
TEXT_RUN = re.compile(f"[^{NON_TEXT}]{{12,}}")  # long enough not to occur by chance in compressed data

# Programs that run whatever they are given, so `Bash(<program> *)` is as good as plain `Bash`. Same for PowerShell.
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "fish", "csh", "tcsh", "pwsh", "powershell", "cmd", "$SHELL", "${SHELL}"}
INTERPRETERS = {"python", "node", "nodejs", "deno", "bun", "perl", "ruby", "php", "lua", "osascript", "npx", "bunx", "uvx"}
RUNNERS = {"sudo", "doas", "env", "eval", "iex", "Invoke-Expression", "exec", "command", "builtin", "nohup", "time", "timeout", "nice", "stdbuf",
           "setsid", "xargs", "busybox"}

# A skill folder with this file is loaded as a Claude Code plugin. Keys and default locations are from
# https://code.claude.com/docs/en/plugins/manifest-reference.md; any key not known to be inert counts as active.
PLUGIN_MANIFEST = ".claude-plugin/plugin.json"
PLUGIN_METADATA = {"$schema", "name", "displayName", "version", "description", "author", "homepage", "repository", "license",
                   "keywords", "metadata", "icon", "documentationUrl", "supportUrl", "privacyPolicyUrl", "termsOfServiceUrl",
                   "defaultEnabled", "engines", "network", "types"}
PLUGIN_COMPONENT = re.compile(
    r"(hooks/hooks|monitors/monitors|\.mcp|\.lsp)\.json|(skills|commands|agents|output-styles)/.*\.md|(workflows|themes|bin)/.*", re.I | re.S)

# Files that coding agents load as instructions when they work in or below the directory that holds them.
AGENT_FILE = re.compile(
    r"(.*/)?(CLAUDE(\.local)?\.md|AGENTS(\.override)?\.md|GEMINI\.md|copilot-instructions\.md|\.(cursor|windsurf|cline)rules"
    r"|\.(claude|agents|cursor|windsurf|clinerules)/.*)", re.I | re.S)


def visible(s: str) -> str:
    out = []
    for ch in s:
        hidden = unicodedata.category(ch) in ("Cf", "Cc", "Co", "Cn", "Cs", "Zl", "Zp") or HIGH_UNICODE.match(ch) or MED_UNICODE.match(ch)
        out.append(f"\\u{ord(ch):04x}" if hidden and ch != "\t" else ch)
    return "".join(out)


class Lines:
    """Line number and excerpt for a position. Goes over the text once and shortens each line once, however many findings there are."""

    def __init__(self, text: str):
        self.text, self.ends, self.excerpts = text, [m.start() for m in re.finditer("\n", text)], {}

    def at(self, pos: int) -> tuple[int, str]:
        i = bisect.bisect_left(self.ends, pos)
        if i not in self.excerpts:
            line = self.text[self.ends[i - 1] + 1 if i else 0:self.ends[i] if i < len(self.ends) else None]
            self.excerpts[i] = visible(line.strip()[:180])[:180]
        return i + 1, self.excerpts[i]


def decode_text(data: bytes) -> str:
    """Decode for scanning: UTF-16/32 by BOM, else UTF-8. NULs are dropped so they cannot split up words."""
    enc = "utf-8"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        enc = "utf-32" if data.startswith(codecs.BOM_UTF32_LE) else "utf-16"
    else:
        data = data.replace(b"\0", b"")
    return data.decode(enc, errors="replace").replace("\0", "")


def parse_frontmatter(text: str) -> dict[str, str] | None:
    """Top-level keys with their raw values. Top-level lines this cannot read as YAML are collected under "?"."""
    text = text.removeprefix("\ufeff")
    if not text.startswith("---"):
        return None
    # `---x: 1` is a key, not the end, so prefer a line that is only `---`.
    end = re.search(r"\n---[ \t\r]*(?=\n|$)", text) or re.search(r"\n---", text)
    if end is None:
        return None
    fm: dict[str, list[str]] = {}
    key = indent = None
    for raw in text[3:end.start()].splitlines():
        line = raw.strip()
        depth = len(raw) - len(raw.lstrip())
        if not line or (line.startswith("#") and (indent is None or depth <= indent)):
            continue
        if indent is None:
            indent = depth
        if depth <= indent:
            m = re.match(r"""^(["']?)(\w[^"'\\:]*+)\1\s*:\s*(.*)$""", line)
            if m:
                key, line = m[2] if m[1] else m[2].rstrip(), m[3]
            elif line != "-" and not line.startswith(("- ", "]", "}")):
                key = "?"
        if key:
            fm.setdefault(key, []).append(line)
    return {k: " ".join(filter(None, v)) for k, v in fm.items()}


def is_unrestricted_command(spec: str) -> bool:
    """True if a Bash(...) or PowerShell(...) grant lets the agent run any command it likes."""
    m = re.search(r"(:\s*)?\*", spec)
    if not m:
        return not spec.strip()  # no wildcard: one exact command
    fixed = spec[:m.start()]  # only the words before the first wildcard limit the grant
    partial = bool(fixed) and not m[1] and not fixed[-1].isspace()  # `ba*` also matches `bash`
    words = [w for w in (w.strip("\"'\\") for w in fixed.split()) if w]
    while words:
        if re.match(r"\w+=", words[0]):
            words.pop(0)
            continue
        path = words.pop(0)
        name = re.sub(r"(?<=\w)([\d.]+|\.exe)$", "", path.rsplit("/", 1)[-1])
        if partial and not words:
            if re.fullmatch(r"/(usr/(local/)?)?(bin/)?", path):
                return True
            return bool(name) and any(p.startswith(name) for p in SHELLS | INTERPRETERS | RUNNERS)
        if name in RUNNERS:
            while words and re.match(r"-|\d|\w+=", words[0]):
                if re.fullmatch(r"-[ugCIsa]|--user|--signal", words.pop(0)) and words:
                    words.pop(0)  # the option's value
            continue
        if name not in SHELLS | INTERPRETERS:
            return False
        inline_code = r"-\w*c\w*" if name in SHELLS else r"-\w*[cep]|--eval.*|--print.*|eval"
        while words:
            w = words.pop(0)
            if re.fullmatch(inline_code, w):
                return True
            if re.fullmatch(r"[-+]\w*[oOWXr]|--rcfile|--init-file", w) and words:
                words.pop(0)  # the option's value
            elif not w.startswith(("-", "+")):
                return False  # a fixed script or module
    return True


def grants_unrestricted_bash(allowed_tools: str) -> bool:
    pos = 0
    while m := re.compile(r"(?<![\w-])(\w[\w-]*)(\()?").search(allowed_tools, pos):
        pos = m.end()
        spec = ""
        if m[2]:
            depth, end = 1, pos
            while end < len(allowed_tools) and depth:
                depth += {"(": 1, ")": -1}.get(allowed_tools[end], 0)
                end += 1
            spec = allowed_tools[pos:end - 1 if not depth else end]
            # Resume at the first `)`: a nested `(` must not hide a later grant.
            pos = allowed_tools.find(")", pos) + 1 or len(allowed_tools)
        if m[1] in ("Bash", "PowerShell") and is_unrestricted_command(spec):
            return True
    return False


def agent_comments(text: str):
    """Yield the start of each HTML comment with agent-directed words. Linear, whatever the length of the comments."""
    pos = 0
    while (start := text.find("<!--", pos)) != -1 and (end := text.find("-->", start + 4)) != -1:
        if AGENT_WORDS.search(text, start + 4, end):
            yield start
        pos = end + 3


def downloads_that_run(text: str):
    """Yield the start of each curl/wget command whose output file is run within the next few lines."""
    def name(target: str) -> str:
        return re.split(r"[?#]", target)[0].rstrip("/").rsplit("/", 1)[-1]

    for m in DOWNLOAD.finditer(text):
        saved = {name(a or b) for a, b in SAVED_AS.findall(m[0])} - {""}
        if saved and any(name(r[1]) in saved for r in RUNS_FILE.finditer(text, m.end(), m.end() + 300)):
            yield m.start()


def scan_text(rel: str, text: str) -> list[Finding]:
    found: list[Finding] = []
    markdown = rel.lower().endswith(MARKDOWN_EXT)
    if markdown and "hooks" in (fm := parse_frontmatter(text) or {}):
        found.append(Finding("ST011", "high", rel, 1, "frontmatter defines hooks: Claude Code runs their commands automatically",
                             visible(fm["hooks"])[:180]))
    commands = CONTINUATION.sub(lambda m: " " * len(m[0]), text)
    lines = Lines(text)
    prose = (MARKDOWN_SOFT_BREAK if markdown else SOFT_BREAK).sub(lambda m: " " * len(m[0]), text)
    for rule in TEXT_RULES + (MARKDOWN_RULES if markdown else []):
        for m in rule.pattern.finditer(prose if rule.prose else commands):
            if m.lastgroup == "miss":
                continue
            ln, ex = lines.at(m.start())
            found.append(Finding(rule.id, rule.severity, rel, ln, rule.message, ex))
    for rid, sev, msg, starts in (
        ("PI007", "medium", "HTML comment with agent-directed text (hidden from rendered view)", agent_comments(text)),
        ("EX014", "high", "downloads a file and then runs it", downloads_that_run(commands)),
    ):
        for start in starts:
            ln, ex = lines.at(start)
            found.append(Finding(rid, sev, rel, ln, msg, ex))
    for m in BASE64_BLOB.finditer(text):
        if re.search(r"data:(image|font)/[\w.+-]+;base64,$", text[max(0, m.start() - 60):m.start()]):
            continue
        ln, _ = lines.at(m.start())
        found.append(Finding("OB001", "medium", rel, ln, f"long base64-like blob ({len(m[0])} chars)", m[0][:60] + "..."))
    for pat, sev, rid, msg in (
        (HIGH_UNICODE, "high", "UNI001", "bidirectional-override, tag or variation-selector characters (invisible text)"),
        (MED_UNICODE, "medium", "UNI002", "zero-width / invisible characters"),
    ):
        seen_lines: set[int] = set()
        for m in pat.finditer(text):
            ln, ex = lines.at(m.start())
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
        fm = parse_frontmatter(decode_text(skill_md.read_bytes()))
        if fm is None or not fm.get("name") or not fm.get("description"):
            found.append(Finding("ST002", "medium", "SKILL.md", 1, "SKILL.md frontmatter lacks name/description"))
        tools = (fm or {}).get("allowed-tools", "")
        if grants_unrestricted_bash(tools[:MAX_TOOLS_CHARS]):
            found.append(Finding("ST003", "medium", "SKILL.md", 1, "allowed-tools grants unrestricted Bash or PowerShell", visible(tools)[:180]))
        # Aliases, tags and escapes can spell a key or tool name that the checks above do not see.
        obscure = re.search(r"(^|[\s,\[])[*!][\w!]|\\([xuU\s]|$)", re.sub(r"\([^)]*\)", "", tools[:MAX_TOOLS_CHARS]))
        if fm and ("?" in fm or obscure or len(tools) > MAX_TOOLS_CHARS):
            found.append(Finding("ST012", "medium", "SKILL.md", 1, "frontmatter uses YAML syntax this scanner cannot check",
                                 visible(fm.get("?", tools))[:180]))

    for p in sorted(skill_dir.rglob("*")):
        found.extend(scan_file(skill_dir, p))
    return found


def active_plugin_keys(data: bytes) -> list[str]:
    """What a plugin.json declares beyond metadata."""
    try:
        manifest = json.loads(decode_text(data).removeprefix("\ufeff"))
    except (ValueError, RecursionError):
        return ["unreadable JSON"]
    if not isinstance(manifest, dict):
        return ["not a JSON object"]
    return [k for k, v in manifest.items() if v and k not in PLUGIN_METADATA]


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
    data = p.read_bytes()
    if rel == PLUGIN_MANIFEST and (keys := active_plugin_keys(data)):
        found.append(Finding("ST013", "high", rel, 0, "plugin manifest with active components: Claude Code can load this folder as a plugin",
                             visible(", ".join(keys))[:180]))
    elif PLUGIN_COMPONENT.fullmatch(rel) and (skill_dir / PLUGIN_MANIFEST).exists():
        found.append(Finding("ST013", "high", rel, 0, "active plugin component: Claude Code can load this folder as a plugin"))
    if AGENT_FILE.fullmatch(rel):
        found.append(Finding("ST014", "medium", rel, 0, "agent instruction file: agents working in this repo may load it as project instructions"))
    ext = p.suffix.lower()
    if data.startswith(EXEC_MAGIC) or ext in EXEC_EXT:
        found.append(Finding("ST006", "high", rel, 0, "executable / compiled binary (cannot be reviewed)"))
    elif ext in ARCHIVE_EXT:
        found.append(Finding("ST007", "medium", rel, 0, "archive (contents not scanned)"))
    else:
        text, size, embedded = decode_text(data), len(data), False
        if b"\0" in data or data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            # The extension must agree too: image magic in front of a .md or .sh does not make it an image.
            if ext in MEDIA_EXT and MEDIA_MAGIC.match(data):
                found.append(Finding("ST008", "low", rel, 0, "image or font (only embedded text scanned)"))
                embedded = True
            elif text and len(re.findall(f"[{NON_TEXT}]", text)) <= len(text) / 10:
                found.append(Finding("ST010", "high", rel, 0, "text file with NUL bytes or UTF-16 encoding (hides content from review tools)"))
            else:
                found.append(Finding("ST008", "medium", rel, 0, "unrecognised binary file (only embedded text scanned)"))
                embedded = True
        if embedded:
            text = "\n".join(TEXT_RUN.findall(text))
            size = len(text)
        if size > MAX_SCAN_BYTES:
            found.append(Finding("ST009", "medium", rel, 0, f"text too large to scan ({size} bytes)"))
        else:
            hits = scan_text(rel, text)
            if embedded:
                # Font glyph tables look like base64 and image metadata holds a BOM. Lines do not match the file's.
                hits = [replace(f, line=0) for f in hits if f.rule not in ("OB001", "UNI002")]
            found.extend(hits)
    return found


def apply_allowlist(findings: list[Finding], skill_dir: Path, allow: list[dict]) -> tuple[list[Finding], list[Finding], list[str]]:
    """Split into (active, allowed). Allow entries are bound to the file's sha256."""
    active, allowed, stale = [], [], []
    hashes: dict[str, str | None] = {}
    valid = set()
    for a in allow:
        if a["file"] not in hashes:
            fp = skill_dir / a["file"]
            hashes[a["file"]] = file_sha256(fp) if fp.is_file() and not fp.is_symlink() else None
        if hashes[a["file"]] and hashes[a["file"]] == a.get("sha256"):
            valid.add((a["rule"], a["file"]))
        else:
            stale.append(f"{a['rule']} {a['file']}: file changed since it was allowed, re-review needed")
    for f in findings:
        (allowed if (f.rule, f.file) in valid else active).append(f)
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
        say(f"  {label}: clean{note}")
        return
    say(f"  {label}: {len(findings)} finding(s){note}")
    for f in sorted(findings, key=lambda f: (order[f.severity], f.file, f.line)):
        loc = f"{f.file}:{f.line}" if f.line else f.file
        say(f"    [{f.severity.upper():6}] {f.rule} {loc} {f.message}")
        if f.excerpt:
            say(f"             > {f.excerpt}")


# --------------------------------------------------------------------------- commands


def install_dir(name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        die(f"invalid skill name {name!r}")
    return THIRD_PARTY_DIR / name


def stage_and_scan(info: dict, stage: Path, fail_on: str, allow: list[dict]):
    dropped = extract_subtree(download_tarball(info["repo"], info["commit"]), info["path"], stage, info["exclude"])
    findings = scan_skill(stage)
    findings += [Finding("ST004", "high", rel, 0, f"dropped from upstream: {reason}") for rel, reason in dropped]
    active, allowed, _ = apply_allowlist(findings, stage, allow)
    return active, allowed, blocking(active, fail_on)


def cmd_add(a) -> int:
    repo, ref, path = parse_source(a.source, a.ref, a.path)
    name = a.name or (PurePosixPath(path).name if path else repo.split("/")[1])
    dest = install_dir(name)
    lock = load_lock()
    if name in lock["skills"] or dest.exists():
        die(f"{name} already exists; use `update {name}` or pick --name")
    if (OWN_DIR / name).exists():
        die(f"skills/{name} (your own skill) has the same name; pick --name")
    say(f"Fetching {repo}:{path or '/'} @ {ref or 'default branch'} ...")
    if a.exclude:
        say(f"Excluding: {', '.join(a.exclude)}")
    with tempfile.TemporaryDirectory(prefix="skillctl-", ignore_cleanup_errors=True) as tmp:
        stage = Path(tmp) / "skill"
        try:
            info = resolve(gh_get(f"repos/{repo}"), repo, ref, path, a.exclude)
            active, allowed, block = stage_and_scan(info, stage, a.fail_on, [])
        except DOWNLOAD_ERRORS as e:
            die(f"could not add {name}: {e}")
        print_findings(name, active, len(allowed))
        if block and not a.force:
            say()
            say(f"BLOCKED: {len(block)} finding(s) at or above '{a.fail_on}'. Nothing was installed.")
            say("Review them; if they are benign, re-run with --force, then `allow` each one with a reason.")
            return 1
        THIRD_PARTY_DIR.mkdir(exist_ok=True)
        shutil.move(str(stage), dest)
    info["content_sha256"] = tree_hash(dest)
    info["executable"] = executable_files(dest)
    info["allow"] = []
    info["reviewed"] = None
    lock["skills"][name] = info
    save_lock(lock)
    say()
    say(f"Installed third_party/{name} (commit {info['commit'][:12]}, skill last changed {info['path_commit_date']}).")
    say(f"Next: read every file in third_party/{name}, then `skillctl.py review {name} --notes ...`.")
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
            meta = gh_get(f"repos/{entry['repo']}")
            if problem := repo_id_problem(entry, meta):
                say(f"{name}: BLOCKED: {problem}. Kept the current version. "
                    "If you trust the new repository, `remove` the skill and `add` it again.")
                rc = 1
                continue
            info = resolve(meta, entry["repo"], entry["ref"], entry["path"], entry.get("exclude", []))
        except DOWNLOAD_ERRORS as e:
            say(f"{name}: FAILED: {e}. Kept the current version.")
            rc = 1
            continue
        if info["path_commit"] == entry["path_commit"] and not a.refetch:
            say(f"{name}: already at latest ({entry['path_commit'][:12]})")
            continue
        say(f"{name}: updating {entry['path_commit'][:12]} -> {info['path_commit'][:12]} ...")
        with tempfile.TemporaryDirectory(prefix="skillctl-", ignore_cleanup_errors=True) as tmp:
            stage = Path(tmp) / "skill"
            try:
                active, allowed, block = stage_and_scan(info, stage, a.fail_on, entry.get("allow", []))
            except DOWNLOAD_ERRORS as e:
                say(f"{name}: FAILED: {e}. Kept the current version.")
                rc = 1
                continue
            print_findings(name, active, len(allowed))
            if block and not a.force:
                say(f"  BLOCKED: {len(block)} finding(s) at or above '{a.fail_on}'; kept the current version.")
                rc = 1
                continue
            old = {p.relative_to(dest).as_posix(): file_sha256(p) for p in dest.rglob("*") if p.is_file()} if dest.exists() else {}
            new = {p.relative_to(stage).as_posix(): file_sha256(p) for p in stage.rglob("*") if p.is_file()}
            if dest.exists():
                shutil.rmtree(dest)
            shutil.move(str(stage), dest)
        for f in sorted(set(old) | set(new)):
            mark = "+" if f not in old else "-" if f not in new else "M" if old[f] != new[f] else None
            if mark:
                say(f"    {mark} {f}")
        info["content_sha256"] = tree_hash(dest)
        info["executable"] = executable_files(dest)
        if entry.get("vendored") is False:
            info["vendored"] = False
        info["allow"] = entry.get("allow", [])
        info["reviewed"] = None
        lock["skills"][name] = info
        save_lock(lock)
        say(f"  Updated. `git diff HEAD -- third_party/{name}` shows changed and deleted files, but not new ones.")
        say(f"  `git ls-files --others third_party/{name}` lists the new files: read those in full. Then run `review {name}`.")
    return rc


def cmd_check(a) -> int:
    lock = load_lock()
    names = a.names or list(lock["skills"])
    if not names:
        say("No third-party skills.")
        return 0
    results, rc = [], 0
    for name in names:
        e = lock["skills"].get(name)
        if not e:
            die(f"unknown third-party skill {name!r}")
        r = {"name": name, "repo": e["repo"], "path": e["path"], "pinned": e["path_commit"][:12],
             "pinned_date": e["path_commit_date"], "pinned_age_days": days_since(e["path_commit_date"])}
        problem = None
        try:
            meta = gh_get(f"repos/{e['repo']}")
            problem = repo_id_problem(e, meta)
            latest = latest_path_commit(e["repo"], e["ref"], e["path"])
            behind = 0
            if latest and latest["sha"] != e["path_commit"]:  # a deletion is a newer commit too
                if path_exists(e["repo"], e["ref"], e["path"]):
                    behind = count_path_commits_since(e["repo"], e["ref"], e["path"], e["path_commit"])
                else:
                    latest = None
        except GitHubError as err:
            r.update(status="error", detail=f"{problem}; {err}" if problem else str(err))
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
            r["status"] = "current" if latest["sha"] == e["path_commit"] else "behind"
            r["behind"] = behind
        flags = []
        if problem:
            flags.append(problem)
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
            say(f"? {r['name']:24} {r['detail']}")
            continue
        if r["status"] == "gone":
            say(f"! {r['name']:24} {r['detail']} ({r['repo']})")
            for fl in r["flags"]:
                say(f"  ! {fl}")
            continue
        sym = "✓" if r["status"] == "current" and not r["flags"] else "↑" if r["status"] == "behind" else "!"
        line = f"{sym} {r['name']:24} pinned {r['pinned']} ({r['pinned_date'][:10]}, {r['pinned_age_days']}d old)"
        if r["status"] == "behind":
            more = "+" if r["behind"] >= 100 else ""
            line += f" -> {r['behind']}{more} newer commit(s), latest {r['latest']} ({r['latest_date'][:10]})"
        else:
            line += " up to date"
        say(line)
        for fl in r["flags"]:
            say(f"  ! {fl}")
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
                say(f"    [STALE ] {s}")
    if a.json:
        print(json.dumps(report, indent=2))
    return 1 if total_block else 0


def upstream_errors(skills: dict) -> list[str]:
    """Download each skill again at its pinned commit and compare it with the recorded hash."""
    errors, blobs = [], {}
    for name, e in sorted(skills.items()):
        key = (e["repo"], e["commit"])
        say(f"  {name}: {e['repo']} @ {e['commit']}")
        with tempfile.TemporaryDirectory(prefix="skillctl-") as t:
            tree = Path(t) / "skill"
            try:
                if key not in blobs:
                    blobs[key] = download_tarball(*key)
                extract_subtree(blobs[key], e["path"], tree, e.get("exclude"))
            except PathMissing:
                errors.append(f"{name}: path {e['path']!r} is not in {e['repo']} at commit {e['commit']}")
                continue
            except DOWNLOAD_ERRORS as err:
                errors.append(f"{name}: could not be compared with upstream: {err}")
                continue
            if tree_hash(tree) != e.get("content_sha256"):
                errors.append(f"{name}: content_sha256 in skills-lock.json does not match {e['repo']} at commit {e['commit']}")
            elif "executable" in e and executable_files(tree) != e["executable"]:
                errors.append(f"{name}: executable files in skills-lock.json do not match {e['repo']} at commit {e['commit']}")
    return errors


def export_index(dest: Path, paths: list[str]) -> None:
    """Read the exact tree Git would commit, without checkout filters or archive exclusions."""
    # write-tree honors the active index, includes skip-worktree entries and omits intent-to-add.
    tree = subprocess.check_output(["git", "write-tree"], cwd=ROOT, text=True).strip()
    entries = subprocess.check_output(["git", "ls-tree", "-r", "-z", tree, "--", *paths], cwd=ROOT)
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid = meta.split()
        rel = Path(os.fsdecode(name))
        if kind == b"commit":
            die(f"{rel}: submodules cannot be verified")
        if mode not in (b"100644", b"100755"):
            die(f"{rel}: symlinks and special files cannot be verified")
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as f:
            subprocess.run(["git", "cat-file", "blob", oid], cwd=ROOT, stdout=f, check=True)
        if mode == b"100755":
            path.chmod(0o755)


def cmd_verify(a) -> int:
    if not a.staged:
        return verify_tree(a, ROOT)
    paths = ["skills-lock.json", "third_party"]
    if not a.skip_own:
        paths.append("skills")
    with tempfile.TemporaryDirectory(prefix="skillctl-") as tmp:
        try:
            export_index(Path(tmp), paths)
        except (OSError, subprocess.CalledProcessError) as err:
            die(f"could not read staged files: {err}")
        return verify_tree(a, Path(tmp))


def verify_tree(a, root: Path) -> int:
    lock = load_lock(root / "skills-lock.json")
    third_party = root / "third_party"
    own = root / "skills"
    errors, warnings = [], []
    on_disk = set()
    if third_party.is_symlink():
        errors.append("third_party is a symlink")
    for p in sorted(third_party.iterdir()) if third_party.exists() else []:
        if p.is_symlink():
            errors.append(f"third_party/{p.name} is a symlink; vendored skills must be real directories")
        elif p.is_dir():
            on_disk.add(p.name)
        elif p.name != ".gitkeep":
            errors.append(f"third_party/{p.name} is not a skill directory; loose files are not scanned or tracked")
    for extra in sorted(on_disk - set(lock["skills"])):
        errors.append(f"third_party/{extra} is not in skills-lock.json (add skills with `skillctl.py add`)")
    say("Scanning third-party skills:")
    for name, e in sorted(lock["skills"].items()):
        d = third_party / name
        if name not in on_disk and e.get("vendored") is not False:
            errors.append(f"{name} is in skills-lock.json but third_party/{name} is missing")
            continue
        h = tree_hash(d) if name in on_disk else e.get("content_sha256")
        rv = e.get("reviewed")
        if not h or not rv or rv.get("content_sha256") != h:
            (errors if a.require_review else warnings).append(f"{name}: current content has not been reviewed (`review {name}`)")
        if name not in on_disk:
            say(f"  {name}: not vendored, checked lockfile only")
            continue
        if h != e.get("content_sha256"):
            errors.append(f"{name}: content differs from what was downloaded (hand-edited?). "
                          f"Vendored skills must only change via `update`.")
        executable = executable_files(d)
        if "executable" not in e:
            if executable:
                warnings.append(f"{name}: executable files are not recorded yet (recorded by the next update): {', '.join(executable)}")
        elif executable != e["executable"]:
            errors.append(f"{name}: executable files are {executable}, but {e['executable']} were downloaded")
        active, allowed, stale = apply_allowlist(scan_skill(d), d, e.get("allow", []))
        print_findings(name, active, len(allowed))
        warnings += [f"{name}: {s}" for s in stale]
        blk = blocking(active, a.fail_on)
        if blk:
            errors.append(f"{name}: {len(blk)} unallowed finding(s) at or above '{a.fail_on}'")
    if a.upstream:
        say("Comparing with upstream:")
        errors += upstream_errors(lock["skills"])
    if own.exists() and not a.skip_own:
        say("Scanning own skills (report only):")
        for d in sorted(x for x in own.iterdir() if x.is_dir()):
            print_findings(f"skills/{d.name}", [f for f in scan_skill(d) if f.severity != "low"])
    for w in warnings:
        say(f"warning: {w}")
    for err in errors:
        say(f"ERROR: {err}")
    say("verify: " + ("FAILED" if errors else "ok"))
    return 1 if errors else 0


def cmd_allow(a) -> int:
    lock = load_lock()
    e = lock["skills"].get(a.name) or die(f"unknown third-party skill {a.name!r}")
    fp = THIRD_PARTY_DIR / a.name / a.file
    if not fp.is_file() or fp.is_symlink():
        die(f"{fp} is missing or not a regular file, so nothing in it can be allowed")
    if len(a.reason.strip()) < 10:
        die("give a real --reason explaining why this finding is benign")
    skill_dir = THIRD_PARTY_DIR / a.name
    # These rules come from the SKILL.md structure check, everything else from the file itself.
    findings = scan_skill(skill_dir) if a.rule in ("ST002", "ST003", "ST012") else scan_file(skill_dir, fp)
    covered = [f.line for f in findings if f.rule == a.rule and f.file == a.file]
    if not covered:
        die(f"no {a.rule} finding in {a.file}; nothing to allow")
    allow = [x for x in e.setdefault("allow", []) if not (x["rule"] == a.rule and x["file"] == a.file)]
    allow.append({"rule": a.rule, "file": a.file, "sha256": file_sha256(fp), "reason": a.reason.strip(),
                  "by": git_user(), "at": now_iso()})
    e["allow"] = allow
    save_lock(lock)
    lines = ", ".join(str(n) for n in sorted(set(covered)) if n)
    say(f"Allowed {a.rule} in {a.name}/{a.file} (bound to current file hash).")
    say(f"This covers all {len(covered)} {a.rule} finding(s) in the file" + (f", on line(s) {lines}." if lines else " (not tied to a line)."))
    return 0


def cmd_review(a) -> int:
    lock = load_lock()
    e = lock["skills"].get(a.name) or die(f"unknown third-party skill {a.name!r}")
    d = THIRD_PARTY_DIR / a.name
    e["reviewed"] = {"by": git_user(), "at": now_iso(), "content_sha256": tree_hash(d), "notes": a.notes}
    save_lock(lock)
    say(f"Marked {a.name} reviewed at content {e['reviewed']['content_sha256'][:12]}.")
    return 0


def cmd_list(a) -> int:
    lock = load_lock()
    if OWN_DIR.exists():
        for d in sorted(x for x in OWN_DIR.iterdir() if x.is_dir()):
            say(f"own          {d.name}")
    for name, e in lock["skills"].items():
        rv = "reviewed" if e.get("reviewed") else "UNREVIEWED"
        say(f"third-party  {name:24} {e['repo']}/{e['path']} @ {e['path_commit'][:12]} ({e['path_commit_date'][:10]}) {rv}")
    return 0


def cmd_remove(a) -> int:
    lock = load_lock()
    if a.name not in lock["skills"]:
        die(f"unknown third-party skill {a.name!r}")
    shutil.rmtree(install_dir(a.name), ignore_errors=True)
    del lock["skills"][a.name]
    save_lock(lock)
    say(f"Removed third_party/{a.name}.")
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
    s.add_argument("--staged", action="store_true", help="verify the lockfile and skills in Git's active index")
    s.add_argument("--require-review", action="store_true", help="fail (not warn) on unreviewed content")
    s.add_argument("--upstream", action="store_true",
                   help="also download each skill at its pinned commit and compare it with the lockfile")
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
