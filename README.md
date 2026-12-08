# Nadir

Nadir is a local MCP server and CLI tool `nad` that acts as an automated code-quality gate before a coding agent finishes a task.

When an agent edits or adds code, it calls Nadir's single `audit` tool. Nadir verifies that the registered Git repository has uncommitted changes and spawns a read-only Gemini auditor through Antigravity CLI. The auditor inspects uncommitted diffs and files against repository context and returns either `APPROVED` or `REJECTED` with 1 to 2 paragraphs of concrete fixes required.

---

## Requirements

- **Python:** 3.13 or newer
- **Git:**
- **Antigravity CLI:** installed and signed in (`agy` interactive login completed once)

---

## Installation

1. Clone this repository and create a virtual environment:

   ```bash
   python -m venv .venv
   ```

2. Install Nadir in editable mode inside `.venv`:

   - **Windows (PowerShell):**
     ```powershell
     .\.venv\Scripts\pip install -e .
     ```
   - **macOS / Linux:**
     ```bash
     ./.venv/bin/pip install -e .
     ```

3. Make the `nad` command reachable from any project terminal (choose one):
   - **Editable tool install (recommended if you use `uv` or `pipx`):**
     ```bash
     uv tool install -e .
     ```
     or
     ```bash
     pipx install -e .
     ```
     Editing `config.toml` or `src/PROMPT.md` in this repository takes effect immediately without reinstalling.

---

## Antigravity Setup

### 1. Register the MCP Server

Copy the server entry from `templates/mcp_config.json` into your global Antigravity MCP configuration file (`~/.gemini/config/mcp_config.json`):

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

- If you change `port` in `config.toml`, update `serverUrl` to match.
- **`timeoutSeconds: -1`** turns off Antigravity's default 3-minute client cutoff so `auditor.timeout_seconds` in `config.toml` (default `900` seconds / 15 minutes) controls audit duration from a single place.
- **`eager: true`** pre-registers the single `audit` tool so the coding agent calls it in one turn.

> **Note:** If you open Antigravity before starting `nad serve`, Antigravity may mark the `nadir` server as disconnected until you run **Restart** in `/mcp` (CLI) or **Customizations > Installed > MCP Servers > Restart** (App/IDE).

### 2. Add the Main-Agent Rule

Copy the contents of `templates/nadir_rules_template.md` into your global Antigravity rules (`~/.gemini/config/GEMINI.md`) or your workspace rules (`.agents/rules/AGENTS.md`):

> If you have made changes or additions to code, ALWAYS call Nadir MCP tool. If you made changes but didn't touch or generate code, DO NOT call Nadir.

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
Prints whether `nad serve` is reachable, which Git repository is currently registered, whether an audit is running, and which model is configured.

### Run a Manual Audit
```bash
nad audit here
nad audit path/to/repo --comments "Refactored token parser"
```
Runs the exact same pre-flight checks and read-only auditor pipeline directly from your terminal.

---

## Configuration & Customizing the Audit Prompt

Edit files directly inside this cloned repository:

- **`config.toml`:** Change server port, default model, auditor timeout, nested Git scan depth, or guardrail options. Restart `nad serve` after editing `config.toml`.
- **`src/PROMPT.md`:** Edit the audit instructions and rejection criteria directly. `src/PROMPT.md` is reloaded from disk on every audit run — no `nad serve` restart required.

---

## Safety & Anti-Recursion Guardrails

Nadir enforces auditor restrictions in code rather than relying on prompt instructions alone:

1. **Pre-flight gates:** Refuses to spawn an auditor when no project is listening, no Git repository exists, multiple nested repositories make the target ambiguous, or the working tree has no uncommitted changes.
2. **Cross-process running-audit lock:** A shared Operating System file lock in the system temporary folder blocks overlapping or recursive audits across both `nad serve` and manual `nad audit` runs.
3. **Per-session `--settings` containment:** Every `agy` auditor process runs with a temporary settings profile that forces default review mode, disables slash commands, blocks outside-workspace access, denies all file writes (`write_file(*)`), denies all MCP tools (`mcp(*)`), denies web access, denies non-`git` and mutating `git` commands, and allows only read-only `git` inspection commands and `read_file`.

---

## Development & Testing

Install development dependencies:
```bash
pip install -r requirements-dev.txt
```

Run the linter and fast offline test suite:
```bash
ruff check src tests
pytest
```

Run opt-in live integration tests against the real `agy` CLI:
```bash
pytest -m live_agy
```
