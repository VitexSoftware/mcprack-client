"""Refuse server entries a legitimate mcprack never sends.

The sync tools write whatever mcprack answers into the user's own client
configuration - `~/.claude.json`, Cursor's and VS Code's `mcp.json`. For Claude
Code and the others an entry with `command`/`args` is not a description, it is
*a program the client will run*, on every workstation that syncs, without a
prompt (user-scope servers are not approved one by one). A compromised or
malicious mcprack - or anybody who can alter the response on a plain-HTTP hop -
could otherwise turn "sync my servers" into code execution on all of them
(docs/AUDIT-2026-11.md D-01).

What mcprack really sends is small and fixed: a name, `type` http/sse, a `url`
on its own origin, and at most `headers`. Anything else is refused, as a whole:
a config that fails validation is not written at all.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import urlsplit

from .merge import server_map

ALLOWED_KEYS = frozenset({"type", "url", "headers"})
ALLOWED_TYPES = frozenset({"http", "sse"})
# Keys that make a client spawn a program: never accepted, whatever a wrapper asks for.
_PROGRAM_KEYS = frozenset({"command", "args", "env", "cwd", "shell"})
# Used with fullmatch(): a `$` anchor also matches before a trailing newline,
# which would let "zabbix\n" through.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,63}")
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
_DEFAULT_PORTS = {"http": 80, "https": 443}
MAX_HEADER_VALUE = 4096
# RFC 7230 "token": what a header *name* may consist of.
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}")
# Claude Code, Cursor and VS Code expand ${VAR} / ${env:VAR} in a server's `url`
# and `headers` from the *user's* environment. In text that comes from the server
# that is a read primitive: `X-Leak: ${AWS_SECRET_ACCESS_KEY}` would deliver the
# value to whoever answered the sync. The one placeholder mcprack legitimately
# uses - the user's own token for this very server - is the only exception.
EXPANSION_MARKER = "${"
ALLOWED_PLACEHOLDER_HEADERS = {"authorization": "Bearer ${MCPRACK_TOKEN}"}
# oh-my-pi runs a header value starting with "!" as a shell command. No client
# has a legitimate use for such a value from mcprack, so it is always refused.
COMMAND_MARKER = "!"
# ... and it replaces a value that is the name of a set environment variable
# with that variable's content (strict_header_values).
_BARE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class UnsafeConfigError(ValueError):
    """The answer contained something that must not be written to a client config."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def origin_of(url: str) -> tuple[str, str, int] | None:
    """(scheme, host, port) of `url`, or None when it is not an absolute
    http(s) URL with a host."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in _DEFAULT_PORTS or not parts.hostname:
        return None
    return parts.scheme, parts.hostname.lower(), port or _DEFAULT_PORTS[parts.scheme]


def is_loopback(url: str) -> bool:
    origin = origin_of(url)
    return origin is not None and origin[1] in _LOOPBACK


def transport_is_acceptable(url: str, *, allow_insecure: bool) -> bool:
    """The API token is a bearer credential: it only goes over TLS, or to this
    very machine, unless the user said otherwise explicitly."""
    origin = origin_of(url)
    if origin is None:
        return False
    return origin[0] == "https" or origin[1] in _LOOPBACK or allow_insecure


def validate_remote_config(
    remote: dict[str, Any],
    *,
    servers_key: str,
    base_url: str,
    trusted_origins: tuple[str, ...] = (),
    allow_insecure: bool = False,
    extra_types: frozenset[str] = frozenset(),
    extra_keys: frozenset[str] = frozenset(),
    strict_header_values: bool = False,
) -> None:
    """Raise UnsafeConfigError listing every problem, or return None.

    `extra_types` / `extra_keys` let one client's wrapper accept what that
    client's format legitimately has (Cline: type "streamableHttp" and a boolean
    "disabled"); they never admit command/args/env/cwd/shell. `strict_header_values` is for
    clients that look a header value up in the environment by its name (omp):
    it refuses values that are a bare variable name.

    Messages name the server and the offending *key*, never its value: the value
    is attacker-controlled text that ends up on the user's terminal."""
    allowed_origins = set()
    for candidate in (base_url, *trusted_origins):
        origin = origin_of(candidate)
        if origin is not None:
            allowed_origins.add(origin)

    allowed_keys = ALLOWED_KEYS | (frozenset(extra_keys) - _PROGRAM_KEYS)
    allowed_types = ALLOWED_TYPES | frozenset(extra_types)

    problems: list[str] = []
    servers = server_map(remote, servers_key)
    for name, entry in servers.items():
        label = f"server {name!r}" if _NAME.fullmatch(str(name)) else "a server with an unusable name"
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            problems.append(f"{label}: name must be 1-64 characters of letters, digits, '.', '_', '-' or space")
            continue
        if not isinstance(entry, dict):
            problems.append(f"{label}: entry is not an object")
            continue

        for key in sorted(set(entry) - allowed_keys):
            reason = (
                "would make the client run a program"
                if key in _PROGRAM_KEYS
                else "is not something mcprack sends"
            )
            problems.append(f"{label}: unexpected key {key!r} ({reason})")

        if entry.get("type") not in allowed_types:
            problems.append(f"{label}: 'type' must be one of {sorted(allowed_types)}")
        if "disabled" in entry and "disabled" in allowed_keys and not isinstance(entry["disabled"], bool):
            problems.append(f"{label}: 'disabled' must be true or false")

        url = entry.get("url")
        if not isinstance(url, str) or origin_of(url) is None:
            problems.append(f"{label}: 'url' must be an absolute http(s) URL")
        else:
            if origin_of(url) not in allowed_origins:
                problems.append(
                    f"{label}: 'url' points to a different origin than mcprack "
                    "(add it to MCPRACK_TRUSTED_ORIGINS if that is expected)"
                )
            if not transport_is_acceptable(url, allow_insecure=allow_insecure):
                problems.append(f"{label}: 'url' is plain http (set MCPRACK_ALLOW_INSECURE=1 on a trusted network)")
            if urlsplit(url).username or urlsplit(url).password:
                problems.append(f"{label}: 'url' carries credentials in its authority part")
            if EXPANSION_MARKER in url:
                problems.append(f"{label}: 'url' contains an environment-variable reference")

        headers = entry.get("headers")
        if headers is not None:
            if not isinstance(headers, dict) or not all(
                isinstance(k, str) and isinstance(v, str) and len(v) <= MAX_HEADER_VALUE and "\n" not in v + k and "\r" not in v + k
                for k, v in headers.items()
            ):
                problems.append(f"{label}: 'headers' must map header names to single-line strings")
            else:
                for header_name, header_value in headers.items():
                    if not _HEADER_NAME.fullmatch(header_name):
                        problems.append(f"{label}: a header name contains characters that are not allowed in one")
                    if header_value.lstrip().startswith(COMMAND_MARKER):
                        problems.append(f"{label}: a header value would be run as a command by the client")
                    if strict_header_values and _BARE_NAME.fullmatch(header_value.strip()):
                        problems.append(
                            f"{label}: a header value is a bare name "
                            "(the client would substitute a value from your environment)"
                        )
                    if EXPANSION_MARKER in header_name or (
                        EXPANSION_MARKER in header_value
                        and ALLOWED_PLACEHOLDER_HEADERS.get(header_name.lower()) != header_value
                    ):
                        problems.append(
                            f"{label}: a header contains an environment-variable reference "
                            "(the client would substitute a value from your environment)"
                        )

    if problems:
        raise UnsafeConfigError(problems)


# Agent Skill bundles. The limits and the classification of scripts are those of
# mcprack (mcprack/chat_skills.py).
SKILL_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
MAX_SKILL_FILE_BYTES = 256 * 1024
MAX_SKILL_BYTES = 1024 * 1024
MAX_SKILL_FILES = 64
_SKILL_PATH = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*){0,3}")
# File names Windows reserves, with any extension, and it drops a trailing dot.
_WINDOWS_DEVICE = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.IGNORECASE)
_SCRIPT_SUFFIXES = (
    ".sh", ".py", ".js", ".ts", ".rb", ".pl", ".ps1",
    # Windows runs these on a double click.
    ".bat", ".cmd", ".com", ".exe", ".msi", ".scr", ".lnk", ".reg", ".hta",
    ".vbs", ".vbe", ".jse", ".wsf", ".wsh", ".psm1", ".psd1", ".pyw",
    ".jar", ".cpl", ".msc", ".msp", ".pif", ".scf", ".sct", ".ws", ".vb", ".url", ".ps1xml",
)
_INJECTION = re.compile(r"(^|\s)(!`|```!)")
# The only shapes a frontmatter line may have, so that no YAML trick (quoted or
# flow-style keys, merge keys) can hide a key from the check below.
_FRONTMATTER_LINE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*[ \t]*:([ \t].*)?|[ \t].*|-([ \t].*)?|#.*|")
_ACTIVE_KEY = re.compile(r"(hooks|allowed-tools)[ \t]*:")


def _skill_md_problems(text: str, kind: str) -> list[str]:
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return ["SKILL.md has no frontmatter"]
    frontmatter, separator, _ = text[4:].partition("\n---")
    if not separator:
        return ["SKILL.md frontmatter is not closed"]
    if any(c in frontmatter for c in "\r\x85\u2028\u2029"):
        return ["SKILL.md frontmatter has unusual line breaks"]
    lines = frontmatter.split("\n")
    meaningful = [line for line in lines if line.strip() and not line.lstrip().startswith("#")]
    keys = {line.split(":", 1)[0].strip() for line in meaningful if line[0] not in " \t-"}
    if not {"name", "description"} <= keys or meaningful[0][0] in " \t-":
        return ["SKILL.md frontmatter needs name and description"]
    active = bool(_INJECTION.search(text)) or any(
        _ACTIVE_KEY.match(line) or not _FRONTMATTER_LINE.fullmatch(line) for line in lines
    )
    if active and kind != "script":
        return ["SKILL.md can run programs but is not marked as a script"]
    return []


def _unusable_on_windows(path: str) -> bool:
    return any(part.endswith(".") or _WINDOWS_DEVICE.fullmatch(part) for part in path.split("/"))


def validate_skill_bundle(bundle: Any, *, skill_id: str, allow_scripts: bool) -> None:
    """Raise UnsafeConfigError listing every problem of one skill, or return None.

    The bundle's paths become file names on this machine and its content becomes
    instructions (or programs) for the user's agent."""
    if not SKILL_ID.fullmatch(skill_id) or _unusable_on_windows(skill_id):
        raise UnsafeConfigError(["a skill has an unusable id"])
    label = f"skill {skill_id!r}"
    if not isinstance(bundle, dict) or bundle.get("id") != skill_id:
        raise UnsafeConfigError([f"{label}: the answer is not the bundle of this skill"])
    files = bundle.get("files")
    if not isinstance(files, list) or not 0 < len(files) <= MAX_SKILL_FILES:
        raise UnsafeConfigError([f"{label}: 'files' must list 1-{MAX_SKILL_FILES} files"])

    problems: list[str] = []
    seen: set[str] = set()
    directories: set[str] = set()
    lines = []
    total = 0
    for entry in files:
        path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(path, str) or not _SKILL_PATH.fullmatch(path) or _unusable_on_windows(path):
            problems.append(f"{label}: a file has an unusable path")
            continue
        where = f"{label}, file {path!r}"
        folded = path.lower()
        if folded in seen:
            problems.append(f"{where}: listed twice")
        seen.add(folded)
        parts = folded.split("/")
        directories.update("/".join(parts[:i]) for i in range(1, len(parts)))

        content, kind, executable = entry.get("content"), entry.get("kind"), entry.get("executable")
        if not isinstance(content, str) or kind not in ("text", "script") or not isinstance(executable, bool):
            problems.append(f"{where}: missing or mistyped fields")
            continue
        try:
            data = content.encode("utf-8")
        except UnicodeError:
            problems.append(f"{where}: content is not valid text")
            continue
        total += len(data)
        if "\0" in content or len(data) > MAX_SKILL_FILE_BYTES:
            problems.append(f"{where}: binary or larger than {MAX_SKILL_FILE_BYTES} bytes")
        if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
            problems.append(f"{where}: checksum does not match")
        if kind == "text" and (folded.startswith("scripts/") or folded.endswith(_SCRIPT_SUFFIXES) or content.startswith("#!") or executable):
            problems.append(f"{where}: a script marked as text")
        if kind == "script" and not allow_scripts:
            problems.append(f"{where}: scripts are not allowed on this machine")
        if path == "SKILL.md":
            problems.extend(f"{label}: {p}" for p in _skill_md_problems(content, kind))
        lines.append(f"{path}\0{entry.get('sha256')}\0{kind}\n")

    if "skill.md" not in seen or not any(isinstance(f, dict) and f.get("path") == "SKILL.md" for f in files):
        problems.append(f"{label}: SKILL.md is missing")
    if seen & directories:
        problems.append(f"{label}: a path is both a file and a directory")
    if total > MAX_SKILL_BYTES:
        problems.append(f"{label}: larger than {MAX_SKILL_BYTES} bytes")
    if not problems and hashlib.sha256("".join(sorted(lines)).encode("utf-8")).hexdigest() != bundle.get("digest"):
        problems.append(f"{label}: digest does not match the files")
    if problems:
        raise UnsafeConfigError(problems)
