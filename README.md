# Nadir

## Gemini tokens are dirt cheap. Let's use them.

Nadir is a local MCP server and CLI tool (`nad`) that acts as an automated code-quality gate before a coding agent finishes a task. Works with **any** MCP-compatible coding agent (Claude Code, Codex, Cursor, Antigravity, etc.), while using Antigravity CLI (`agy`) to run a read-only Gemini auditor.

When an agent edits or adds code, it calls Nadir's single `audit` tool. Nadir verifies that the registered Git repository has uncommitted changes and spawns a read-only Gemini auditor through `agy`. The auditor inspects uncommitted diffs and files against repository context and returns either `APPROVED` or `REJECTED` with 1 to 2 paragraphs of concrete fixes required.

---

## Requirements

- **Python:** 3.13 or newer
- **Git**
- **Antigravity CLI (`agy`):** installed and signed in (`agy` interactive login completed once)

---

## Installation

Install `nad` globally straight from GitHub:

- **Recommended (`uv` or `pipx`):**
  ```bash
  uv tool install git+https://github.com/solinvictus7x7/Nadir.git
  ```
  *(If `nad` is not recognized after installing with `uv`, run `uv tool update-shell` and open a new terminal.)*

  or
  ```bash
  pipx install git+https://github.com/solinvictus7x7/Nadir.git
  ```

- **Using `pip` directly (no `uv` or `pipx` required, installs into your active Python environment):**
  ```bash
  pip install git+https://github.com/solinvictus7x7/Nadir.git
  ```

To upgrade later (your `~/.nadir/` customizations are preserved):
```bash
uv tool upgrade nadir
# or: pipx upgrade nadir
# or: pip install --upgrade git+https://github.com/solinvictus7x7/Nadir.git
```

---

## MCP Setup

### 1. Register the MCP Server

Endpoint: `http://127.0.0.1:62347/mcp` (Streamable HTTP). Set your client's tool timeout to at least `900s` (`auditor.timeout_seconds`).

#### Claude Code
```bash
claude mcp add --transport http --scope user nadir http://127.0.0.1:62347/mcp
```
In `~/.claude/settings.json`:
```json
{
  "env": {
    "MCP_TOOL_TIMEOUT": "900000"
  }
}
```

#### Codex
In `~/.codex/config.toml`:
```toml
[mcp_servers.nadir]
url = "http://127.0.0.1:62347/mcp"
tool_timeout_sec = 900
```

#### Other MCP Clients
Cursor, Windsurf, Cline, VS Code, etc.:
```json
{
  "mcpServers": {
    "nadir": {
      "type": "http",
      "url": "http://127.0.0.1:62347/mcp"
    }
  }
}
```

#### Antigravity
Add the following server entry (also available in `templates/mcp_config.json`) into your global Antigravity MCP configuration file (`~/.gemini/config/mcp_config.json`):

```json
{
  "mcpServers": {
    "nadir": {
      "serverUrl": "http://127.0.0.1:62347/mcp",
      "timeoutSeconds": -1,
      "tools": {
        "audit": {
          "eager": true
        }
      }
    }
  }
}
```

- If you change `server.port` in `~/.nadir/config.toml`, update `serverUrl` to match.
- **`timeoutSeconds: -1`** turns off Antigravity's default 3-minute client cutoff so `auditor.timeout_seconds` in `~/.nadir/config.toml` (default `900` seconds / 15 minutes) controls audit duration from a single place.
- **`eager: true`** pre-registers the single `audit` tool so the coding agent calls it in one turn.

> **Note:** If you open Antigravity before starting `nad serve`, Antigravity may mark the `nadir` server as disconnected until you run **Restart** in `/mcp` (CLI) or **Customizations > Installed > MCP Servers > Restart** (App/IDE).

### 2. Add the Main-Agent Rule

Add the following rule (also available in `templates/nadir_rules_template.md`) into your agent's global or workspace rules (for example `CLAUDE.md`, `AGENTS.md`, `.cursor/rules/`, or `~/.gemini/config/GEMINI.md`):

```markdown
# Nadir Code Quality Gate

If you have made changes or additions to code, ALWAYS call Nadir MCP tool. If you made changes but didn't touch or generate code, DO NOT call Nadir.

- Pass a brief summary of the task and the code changes you made in the `comments` argument when calling `audit`.
- If Nadir returns `APPROVED`, you may output your final response and end the task.
- If Nadir returns `REJECTED`, fix every issue described in Nadir's feedback and call Nadir again. Do not finish the task until Nadir returns `APPROVED`.
- If Nadir returns an `ERROR` (for example, no active project registered or clean working tree), either resolve the setup issue (such as running `nad listen` in the project directory) or finish by clearly reporting the Nadir error to the user.
```

---

## Usage (`nad`)

### Start the MCP Server
```bash
nad serve
```
Starts Nadir on `127.0.0.1:62347` with **no active project**. Restarting `nad serve` always resets the active project so it never audits a leftover repository from an earlier session.

### Register Your Current Project
Open a terminal inside the project you are working on and run:
```bash
nad listen
```
Locates the Git repository for that folder (including worktrees or a single nested repository one folder down) and registers it in memory on the running `nad serve` instance without creating any files inside your project.

### Check Server & Target Status
```bash
nad status
```
Prints whether `nad serve` is reachable, which Git repository is currently registered, whether an audit is running, which model is configured, and which Nadir home directory is active.

### Run a Manual Audit
```bash
nad audit here
nad audit path/to/repo --comments "Refactored token parser"
```
Runs the exact same pre-flight checks and read-only auditor pipeline directly from your terminal.

---

## Configuration & Customizing the Audit Prompt

On first run, `nad` automatically creates `~/.nadir/` seeded with the default configuration and audit prompt (override this directory with the `NADIR_HOME` environment variable):

- **`~/.nadir/config.toml`:** Change server port, auditor model (default `gemini-4-hydrogen-xhigh`, or any model available in your `agy` account), auditor timeout, nested Git scan depth, or guardrail options. Restart `nad serve` after editing `config.toml`.
- **`~/.nadir/PROMPT.md`:** Edit the audit instructions and rejection criteria directly. `PROMPT.md` is reloaded from disk on every audit run — no `nad serve` restart required.
- To reset either file to its packaged default, delete the file and run any `nad` command.

---

## Safety & Anti-Recursion Guardrails

Nadir enforces auditor restrictions in code rather than relying on prompt instructions alone:

1. **Pre-flight gates:** Refuses to spawn an auditor when no project is listening, no Git repository exists, multiple nested repositories make the target ambiguous, or the working tree has no uncommitted changes.
2. **Cross-process running-audit lock:** A shared Operating System file lock in the system temporary folder blocks overlapping or recursive audits across both `nad serve` and manual `nad audit` runs.
3. **Per-session `--settings` containment:** Every `agy` auditor process runs with a temporary settings profile that forces default review mode, disables slash commands, blocks outside-workspace access, denies all file writes (`write_file(*)`), denies all MCP tools (`mcp(*)`), denies web access, denies non-`git` and mutating `git` commands, and allows only read-only `git` inspection commands and `read_file`.

---

## Development & Testing

Clone the repository, create a virtual environment, and install Nadir in editable mode with development dependencies inside `.venv`:

- **Windows (PowerShell):**
  ```powershell
  python -m venv .venv
  .\.venv\Scripts\pip install -e . -r requirements-dev.txt
  ```
- **macOS / Linux:**
  ```bash
  python -m venv .venv
  ./.venv/bin/pip install -e . -r requirements-dev.txt
  ```

Run the linter and fast offline test suite (with `.venv` activated, or via `.venv/Scripts/` / `.venv/bin/`):
```bash
ruff check src tests
pytest
```

Run opt-in live integration tests against the real `agy` CLI:
```bash
pytest -m live_agy
```
