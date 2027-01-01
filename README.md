# mcprack-client

Shared Python library for **mcprack** MCP client configuration sync tools.

Used by:

- [`mcprack-sync-cline`](https://github.com/VitexSoftware/mcprack-sync-cline) — Cline CLI (recommended agent; also sets the LLM mcprack advertises)
- [`mcprack-sync-claude`](https://github.com/VitexSoftware/mcprack-sync-claude) — Claude Desktop / Claude Code
- [`mcprack-sync-cursor`](https://github.com/VitexSoftware/mcprack-sync-cursor) — Cursor IDE
- [`mcprack-sync-vscode`](https://github.com/VitexSoftware/mcprack-sync-vscode) — VS Code Copilot

## What it does

- Loads `MCPRACK_URL` + `MCPRACK_TOKEN` from process env, `~/.config/mcprack/client.env`, or `/etc/mcprack/client.env`
- Lists the server groups you may use (`/api/v1/groups`) and fetches `/api/v1/me/config/<client>?preset=<group>` for each chosen one
- Merges the remote server map into an existing local JSON config while preserving unrelated keys and local-only servers
- Tracks previously managed server names under `~/.local/state/mcprack-sync/`

- `fetch_agent()` reads `/api/v1/me/agent` — the client and LLM the mcprack instance recommends (fields validated before use)

The only third-party dependency is `questionary`, for the server group checklist.

## Server groups

Only the server groups you choose are registered in the client, one entry
`mcprack-<group>` per group (create groups at `<mcprack>/groups`).

- `sync` in a terminal shows a checklist of the groups (arrows move, space
  checks, enter confirms) and asks for confirmation; the choice is remembered.
- `sync --group NAME` (repeatable) chooses without asking.
- An unattended run (systemd timer) uses the remembered choice only and never
  adds a group by itself. Without one it changes nothing.
- Entries added by earlier syncs and not chosen any more are removed; entries
  you added yourself stay.

After a sync in a terminal you are offered the periodic synchronisation
(hourly systemd user timer, set up only if you answer yes).

## Settings file

```bash
# ~/.config/mcprack/client.env
MCPRACK_URL=https://mcprack.example.com
MCPRACK_TOKEN=mcr_...
```

Create a personal API token in the mcprack web UI (user menu → API tokens).
`mcprack-sync-* configure --url … --token-file FILE` (or the hidden prompt) stores
it without putting it on the command line, where `ps` would show it.

## Windows

```powershell
winget install --id astral-sh.uv -e
# in a new PowerShell window
uv tool install mcprack-sync-claude
uvx mcprack-sync-claude configure --url https://mcprack.example.com
uvx mcprack-sync-claude sync
```

- The settings file is `%USERPROFILE%\.config\mcprack\client.env`, the state
  is in `%USERPROFILE%\.local\state\mcprack-sync\`. `/etc/mcprack` is not read.
- POSIX file modes do not apply: the access rights of your user profile protect
  the token. Do not put these files in a folder other users can read.
- After a `sync` in a terminal you are offered an hourly task in Task Scheduler,
  named after the tool (`mcprack-sync-claude`, `mcprack-sync-claude-claude-code`).
  It runs while you are logged on, also on battery. Remove it with
  `schtasks /Delete /TN mcprack-sync-claude`.

## Agent Skills

A wrapper also writes the skills the user selected in mcprack into the client's
own skills directory (`sync --no-skills` turns that off, `--skills-dir PATH`
overrides the directory).

- Only directories carrying the `.mcprack-managed` marker are replaced or
  removed. Your own skill (or symlink) with the same name is kept and reported
  as `conflict (kept local)`.
- By default only texts are synced. Scripts, and a `SKILL.md` that makes the
  agent run programs by itself (`hooks`, `allowed-tools`, ``!`command` ``),
  arrive only after `configure --allow-skill-scripts`. That lets mcprack put
  programs on this machine - allow it only for an instance you trust that far.
- Every bundle is checked (ids, paths, sizes, checksums). One bad file and no
  skill is written (exit status 3).
- Skills are instructions your agent follows, scripts or not.

## What is accepted from the server, and what is not

The sync tools write mcprack's answer into your own client configuration
(`~/.claude.json`, Cursor's and VS Code's `mcp.json`). In those files an entry
with `command`/`args` is a **program the client will run** — so a compromised or
tampered-with answer would otherwise run code on every machine that syncs. The
client therefore accepts only what mcprack really sends and refuses the **whole**
answer (exit status 3, nothing written) if anything is off:

- entries have only `type` (`http`/`sse`), `url` and `headers` — never
  `command`, `args`, `env`, `cwd` …;
- every `url` is on the **same origin** as `MCPRACK_URL` (scheme, host, port).
  If mcprack builds its URLs from a different `PUBLIC_BASE_URL`, list it:
  `MCPRACK_TRUSTED_ORIGINS=https://mcprack.example.com` (comma separated; or
  `configure --trusted-origin URL`);
- no `${VAR}` / `${env:VAR}` reference in a `url` or header: Claude Code, Cursor
  and VS Code substitute those from *your* environment, so text from the server
  could otherwise read it (`X-Leak: ${AWS_SECRET_ACCESS_KEY}`). The single
  exception is `Authorization: Bearer ${MCPRACK_TOKEN}` — your own token for
  that same server. Header names must be plain RFC 7230 tokens;
- the API token is only sent over **https** (or to loopback). Plain `http://` on
  a trusted private network needs `MCPRACK_ALLOW_INSECURE=1`
  (`configure --allow-insecure`);
- redirects are never followed (the token must not leave the configured host);
  the answer is size-limited; server text is stripped of control characters
  before it is printed.

Writing is careful as well: the `.bak` copy is created `0600` (it contains
everything the original does, e.g. OAuth tokens), a symlinked config stays a
symlink, the file's permissions are kept, an unchanged answer does not touch the
file at all, and if the client saved the file while we were merging, the merge is
redone on top of its newer content instead of overwriting it.

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]' 2>/dev/null || pip install -e .
pip install pytest
pytest
```

## License

MIT
