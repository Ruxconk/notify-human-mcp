# notify-human-mcp

An [MCP](https://modelcontextprotocol.io) server that gives your LLM a way to reach
you on Discord **whenever it needs your attention** — a question it can't answer
itself, a blocker, a decision it needs from you, something worth knowing mid-task, or
work that's finished. Not just an end-of-task bell: a general human-attention channel.
Every message arrives in a **standardized format you control from a file**, not from
each model's habits.

The server reads your instructions file at every client launch and hands the text to
the MCP client as its `instructions` field. The client injects it into the LLM's
system prompt each session — the same effect as AGENTS.md, per tool. Edit the file,
and the next session on that machine uses the new format. That text lives in the
conversation history, so it is summarized away when the conversation is compacted;
the `send` tool description therefore also carries the file path with a conditional
hint to re-read it if the rules are no longer in context.

One tool is exposed:

| Tool | Args | Behaviour |
|---|---|---|
| `send` | prose mode: `message: str` (required), `embed: bool = False` · template mode: `status`, `title`, `body` (required), `ticket`, `agent`, `model`, `repo` | Posts to your Discord webhook. Prose: `embed=False` → markdown text, `embed=True` → rich embed card; over the limit (2000 plain / 4096 embed) is **rejected with the limit named**, not truncated. Template: the server assembles the text, so shape errors are rejected with the reason. Returns a short status string. |

If no webhook URL is configured, `send` fails with a clear error and posts nothing.

## Install

The package is on PyPI. With [uv](https://docs.astral.sh/uv/) nothing needs
installing — `uvx` fetches and runs it:

```bash
uvx notify-human-mcp
```

Or install it like any other package, then run the console script:

```bash
pip install notify-human-mcp
notify-human-mcp
```

Alternatives, when you want the repo's current `main` or a local checkout rather
than the released version:

```bash
uvx --from git+https://github.com/Ruxconk/notify-human-mcp.git notify-human-mcp
uvx --from /path/to/notify-human-mcp notify-human-mcp
```

## Per-machine setup

Add one block to your MCP client's config (Claude Desktop, Codex CLI, etc.):

```json
"notify-human": {
  "command": "uvx",
  "args": ["notify-human-mcp"],
  "env": {
    "NOTIFY_HUMAN_WEBHOOK_URL": "https://discord.com/api/webhooks/…",
    "NOTIFY_HUMAN_INSTRUCTIONS_FILE": "/path/to/your-instructions.md"
  }
}
```

If you would rather run a checkout than the PyPI release, put `--from` before the
command: `"args": ["--from", "/path/to/notify-human-mcp", "notify-human-mcp"]`.

| Env var | Required | Meaning |
|---|---|---|
| `NOTIFY_HUMAN_WEBHOOK_URL` | yes | Your Discord webhook URL. Each machine/user gets its own. |
| `NOTIFY_HUMAN_INSTRUCTIONS_FILE` | no | Instructions file: `.md`/`.txt` = prose, `.json` = template (see below). |
| `NOTIFY_HUMAN_INSTRUCTIONS_URL` | no | Hosted instructions, fetched at startup: prose, or a JSON template when the URL path ends in `.json` or the server sends a JSON `Content-Type` (see below). |

Instructions are resolved in order: **file → URL → built-in default**. A missing file
or failed fetch falls through silently — the server always starts. Either of the two
sources can supply either mode; the file wins when both are set.

**Restart the MCP client after changing anything.** A stdio server is one long-lived
process: it reads its code, its env and the instructions file at launch and never
looks again. Editing the instructions file, changing an env var, or shipping a new
version does nothing until the client restarts the server — and when you install from
a local path, `uvx` caches the built wheel per content hash, so a rebuilt package
needs that same restart to take effect. If notifications come back in the old format
after you edited the file, this is why.

### Two instruction modes

**Prose mode** (default): a `.md`/`.txt` file of plain-language rules. The LLM reads
them and tries to comply — flexible, zero setup, best-effort.

**Template mode**: point `NOTIFY_HUMAN_INSTRUCTIONS_FILE` at a `.json` file (or the
URL at a hosted one, see *One hosted file for many machines*) and the format is
enforced by construction. `send` then takes named fields — `status`, `title`,
`body`, optional `ticket`, `agent`, `model`, `repo` — and the server assembles
the message from the template, so the shape cannot drift. The file:

```json
{
  "header": "{time} | {repo} — {title} {status_emoji}",
  "lines": ["{ticket}", "agent: {agent} | model: {model} | Machine: {machine}"],
  "statuses": {"done": "✅", "blocked": "🛑", "question": "❓"},
  "max_chars": 1000,
  "embed": true,
  "guidance": "Short bullets, one fact each; no raw logs. End with one clear ask."
}
```

**Only two keys are required: `header` and `statuses`. Everything else is optional.**

| Key | Required | Default | What it does |
|---|---|---|---|
| `header` | **yes** | — | First line of every message; non-empty string, placeholders allowed. |
| `statuses` | **yes** | — | The **only** values the LLM may pass as `status`, each mapped to its emoji. The names are yours — `done`, `stuck`, `ask`, anything. Nothing is preset. |
| `lines` | no | `[]` | Extra lines under the header. A line that renders empty (no ticket, say) is dropped. |
| `max_chars` | no | `0` | Hard ceiling on the rendered message — over it the send is rejected and nothing is posted. `0` means no template ceiling; Discord's own 2000/4096 limit still applies. |
| `embed` | no | `false` | Rich card instead of a plain message, which lifts the Discord limit from 2000 to 4096 characters. |
| `guidance` | no | none | Free text appended to the instructions the LLM receives — the place for tone, persona and "when to ping" rules a fixed structure cannot express. |

The placeholders are a **menu, not a checklist**: use any subset in `header` and
`lines`, or none at all (`"header": "Ping"` is a valid template). Anything outside
this list is a load error that names what went wrong and what is allowed.

| Placeholder | Becomes | Who fills it |
|---|---|---|
| `{time}` | `14:05` | the server's clock |
| `{repo}` | `notify-human-mcp` | the LLM, else `$NOTIFY_HUMAN_REPO`, else the current folder |
| `{title}` | the headline | the LLM — required, non-empty |
| `{status_emoji}` | `✅` | looked up as `statuses[status]` |
| `{ticket}` | `ENG-142 — rotate deploy keys`, verbatim | the LLM, optional |
| `{ticket_line}` | `ticket: ENG-142`, empty when there is no ticket | the LLM, optional |
| `{agent}` | which agent is sending the ping | the LLM, else `$NOTIFY_HUMAN_AGENT`, else `unknown` |
| `{model}` | model name | the LLM, else `$NOTIFY_HUMAN_MODEL`, else `unknown` |
| `{machine}` | the host's name | `$NOTIFY_HUMAN_MACHINE`, else the machine's hostname |

`send` itself needs `status`, `title` and `body`; `ticket`, `agent`, `model` and
`repo` are optional. An unknown status or an empty title/body comes back as an error
naming the reason, nothing posted.

Working examples: [examples/](examples) (`template-minimal.json`,
`template-full.json`, and `template-team.json`, which renames the statuses to
`finished`/`stuck`/`ask` to show the names are free) — copy one and edit the values.
Startup logs the mode and source on stderr; if a prose file and a same-stem `.json`
both exist, **JSON wins**, and a broken JSON file is reported loudly rather than
silently downgrading to prose.

### Writing the instructions file

This file is the format control — and it decides *when* the LLM may ping you, not
just how. Example:

```markdown
Use the `send` tool whenever the human's attention is needed: you are blocked, you
need a decision or missing information, something important happened mid-task, or
you finished. One message per event — no play-by-play.
Format: one-line status first (done / blocked / needs input / FYI), then a short
summary, then what you need from the human (if anything). Keep it under 1000
characters. No raw logs.
```

Point several machines at the same file contents to get one format everywhere; give a
machine its own file to diverge.

### One hosted file for many machines

`NOTIFY_HUMAN_INSTRUCTIONS_URL` is fetched at startup and picks the mode the same way
a file does:

| The response | Is read as |
|---|---|
| URL path ends in `.json`, **or** `Content-Type` contains `json` | JSON template — validated by exactly the rules a `.json` file gets |
| anything else | prose |

One hosted `template.json` then fixes the message shape on every machine pointed at
it: edit it once, and each machine picks the change up on its next client restart.
Nothing is half-applied — a template that fails validation is skipped, the reason is
logged on stderr (`WARNING ignored template <url>: …`) and the built-in default
instructions are used instead. A `.json` **file** still beats a hosted URL, so a
machine can override the shared template with its own.

**Trust note:** a hosted instructions URL is a control point — whoever can edit that
URL controls what every connected LLM is told. Keep it private and writeable only by
you.

## Development

```bash
uv sync                          # env + dev deps
uv run pytest -q                 # 111 tests, HTTP mocked or loopback-only, zero real sockets
uvx ruff check src tests         # lint
uvx ruff format --check src tests
uv build                         # sdist + wheel into dist/
```

## Publishing

First, create a PyPI account and (recommended) an API token scoped to the project.
Then:

```bash
uv build                            # dist/notify_human_mcp-<ver>.tar.gz + .whl
uv publish                          # or: pipx run twine upload dist/*
```

Bump `version` in `pyproject.toml` for each release.

**Optional, later:** list the package in the public [MCP
Registry](https://modelcontextprotocol.io/registry) so others can discover it. The
registry is still in preview, stores metadata only, and verifies repo ownership — a
discovery nicety, never needed for your own machines.

## License

MIT — see [LICENSE](LICENSE).
