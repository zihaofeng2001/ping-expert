# Set up ping-expert with Pi

These steps are written for a coding agent running on the user's machine (inside Pi or
another shell-capable agent). Do them in order. Change nothing that a step does not name.
Do not install or run interactive sign-in flows for `claude`, `agy`, `codex`, or
`pi auth login`, and do not launch an interactive `pi` session. Never read or print
credentials from `auth.json`.

*(Using the Antigravity CLI instead of Pi? See [SETUP.md](SETUP.md).)*

Resolve `AGENT_DIR` once in Step 1 and use it for every Pi config path below (this
matches `pi/extension.ts`). Never place backup files or directories inside
`$AGENT_DIR/extensions/` or `$AGENT_DIR/agents/` because Pi auto-discovers everything
there; put all backups in `$AGENT_DIR/backups/ping-expert-setup-<timestamp>/`.

If a step fails, stop modifying that target, roll back any partial edit, and report the
step and error in Step 10 rather than improvising another way.

## Scope: Core vs. Companion Stack

- **Part A (Steps 1–4) — Core `ping-expert` in Pi**: always runs. Installs this
  repository as a Pi package so Pi exposes `mcp__ping_expert__ask_expert` and
  `mcp__ping_expert__expert_reply` directly with the right timeouts, prompt rules, and
  `caller_model` injection.
- **Part B (Steps 5–9) — Optional companion stack**: runs **only** when the user's prompt
  asked for the full Pi setup (or explicitly named these pieces):
  - Claude OAuth in Pi via the third-party package `npm:@gotgenes/pi-anthropic-auth`
    (users should review its source and their Anthropic subscription terms before use),
  - Ponytail (`npm:@dietrichgebert/ponytail`) installed as a filtered package so it stays
    updated via `pi update` while applying **only** to Astra subagents (never to main Pi
    sessions or Claude subagents),
  - Pi-local `subagent` workers (`codex` on `openai-codex/gpt-6.3-astra:medium`, `fable`
    on `anthropic/claude-fable-5-2:xhigh`, and opt-in `mythos` on
    `anthropic/claude-mythos-5-2:xhigh`).

  **Important differences in guarantees and runtime behavior:**
  - Unlike `ping-expert`'s read-only Claude advisor (`--tools "Read,Grep,Glob" --restricted`)
    and sandboxed Codex subagent, Pi-local subagents are **unsandboxed child `pi`
    processes** with write and shell tools (`read, bash, edit, write, grep, find, ls`). If
    a `fable` or `mythos` subagent is meant only as a reviewer, restrict its frontmatter
    `tools:` to `read, grep, find, ls`.
  - Child subagents run with `--no-extensions --no-skills --no-mcp`, so any permission or
    sandbox extension loaded in the parent Pi session does **not** apply inside child
    subagents, and models supplied only by extension-registered providers cannot start in
    a child subagent unless explicitly re-enabled. (Built-in providers such as
    `anthropic`, `openai-codex`, and `google-ai-ultra` work normally.)

If the user did not ask for Part B, skip straight from Step 4 to **Part C (Step 10)**.

---

## Part A — Core `ping-expert` in Pi

### 1. Check prerequisites and resolve `AGENT_DIR`

Canonicalize `AGENT_DIR` (expanding a leading `~` and resolving relative paths):

```bash
AGENT_DIR="$(python3 -c 'import os; print(os.path.abspath(os.path.expanduser(os.environ.get("PI_CODING_AGENT_DIR") or "~/.pi/agent")))')"
```

Run `pi --version`, `python3 --version`, and `claude --version`.

- **No `pi` (or Pi older than 1.9.0)**: stop. Tell the user to install or upgrade Pi
  (1.9.0+ with built-in MCP support), then run this setup again.
- **No `python3` (or older than 3.9)**: stop. Tell the user Python 3.9+ is required.
- **No `claude`**: stop. Tell the user to install the Claude Code CLI and sign in, then
  run this setup again. Note that Pi's Anthropic OAuth plugin does **not** replace the
  signed-in `claude` CLI that `ping-expert`'s read-only advisor runs.

Only if the user asked for a panel using other backends (for example
`["claude:claude-fable-5-2:xhigh", "agy:gemini-4-carbon-high", "codex:gpt-6.3-astra:max"]`):

- For each `agy:<model>` entry: check `command -v agy`, and if present verify the model
  name appears in `agy models` using a short timeout (for example, 10 seconds via
  `python3` `subprocess.run(..., timeout=10)` so an unauthenticated `agy` cannot hang).
  Drop any entry whose CLI is missing, times out, or does not list that model, and report
  why in Step 10.
- For each `codex:<model>[:<effort>]` entry: check `codex --version` (0.177.1+ tested).
  Drop any entry if `codex` is missing, and report why in Step 10.
- For each `claude:<model>[:<effort>]` entry: `claude --version` was already verified
  above.

### 2. Install (or update) `ping-expert` as a Pi package

Inspect `$AGENT_DIR/settings.json` (if it exists) for an existing `ping-expert` package
entry (string or object `source`):
- Match `github.com/zihaofeng2001/ping-expert` at a boundary (end of string, `.git`, or
  `@<ref>` so a fork name does not false-match), **or**
- Match any local path entry whose `package.json` has `"name": "ping-expert"`.

Then:
- If no matching entry exists, install it:

  ```bash
  PI_CODING_AGENT_DIR="$AGENT_DIR" pi install git:github.com/zihaofeng2001/ping-expert
  ```

- If a matching **unpinned** git entry exists (no `@<ref>` suffix), update it so a re-run
  refreshes both `pi/extension.ts` and `docs/pi-setup/`:

  ```bash
  PI_CODING_AGENT_DIR="$AGENT_DIR" pi update git:github.com/zihaofeng2001/ping-expert
  ```

- If a matching **pinned** (`@<ref>`) or local-path entry exists, leave it installed as-is
  so the extension is not registered twice, and note the pinned ref or local path in Step
  10.

Record `REPO_DIR`: the local path for a local install, or
`$AGENT_DIR/git/github.com/zihaofeng2001/ping-expert` for a git install. In Part B and
Step 10, read companion files from `$REPO_DIR/docs/pi-setup/` when present (if pinned to
an older release tag that lacks `docs/pi-setup/`, fetch them from the same ref or
`https://raw.githubusercontent.com/zihaofeng2001/ping-expert/main/docs/pi-setup/<file>`
and note that in Step 10).

### 3. Check `$AGENT_DIR/mcp.json` for overrides

If `$AGENT_DIR/mcp.json` exists, inspect it for any `ping-expert` or legacy `ping-claude`
server entry. Do **not** edit `mcp.json` automatically: a `ping-expert` entry in
`mcp.json` overrides the extension's registration and its environment settings.
Python still reads the `repos` map directly. Record any matching entry and report it in Step 10.

### 4. Configure `$AGENT_DIR/ping-expert.json` (only if non-default settings are needed)

`pi/extension.ts` already defaults `PING_EXPERT_WAIT` to `150` and
`PING_EXPERT_SUBAGENTS` to `off`. Do not create `$AGENT_DIR/ping-expert.json` unless a
non-default value is actually needed:

- For a **repository-specific panel**, after verifying the requested models and backing
  up the user file as described below, run
  `python3 "$REPO_DIR/ping_expert.py" set-advisors <specs> --workdir <checkout>`.
  Verify the [repository setting](README.md#choose-the-advisors) with
  `python3 "$REPO_DIR/ping_expert.py" status --workdir <checkout>`.
  This updates the `repos` map shared with other clients. If `PING_EXPERT_CONFIG` is
  set, that file holds the map.
- **Global peer advisor panel**: only if the user asked for a global panel and Step 1
  verified the requested CLIs/models, set `"PING_EXPERT_ADVISORS"` (as a JSON string
  array, for example
  `["claude:claude-fable-5-2:xhigh", "agy:gemini-4-carbon-high", "codex:gpt-6.3-astra:max"]`,
  or a comma-separated string) — only if neither `PING_EXPERT_ADVISORS` nor legacy
  `PING_EXPERT_SECOND` is already configured.
- **Built-in Codex subagents (Part A only, no Part B)**: only if the user explicitly asked
  for `ping-expert`'s built-in sandboxed Codex subagents without Part B, and
  `codex --version` succeeds, set `"PING_EXPERT_SUBAGENTS": "on"` (unless already set).
- **Conflict check when Part B is running**: check both `$AGENT_DIR/ping-expert.json` and
  the shell environment variable `PING_EXPERT_SUBAGENTS`. If either enables subagents
  (`on`/`true`/`1`/`yes`), do **not** silently flip `ping-expert.json`; warn in Step 10
  that `PING_EXPERT_SUBAGENTS=on` injects *"Use no other kind of subagent"* into the
  system prompt and conflicts with Pi's local `subagent` tool, so the user should set it
  to `"off"` (or unset the env var).

Whenever modifying an existing JSON file in this guide:
1. If no keys would change, skip both backup and write.
2. Otherwise back up the original to `$AGENT_DIR/backups/ping-expert-setup-<timestamp>/`
   first.
3. Parse and merge with `python3`, keeping every existing key untouched.
4. If the existing file is malformed JSON, stop modifying it and report the error.
5. Re-parse the written file to confirm valid JSON.

---

## Part B — Optional Companion Stack

*(Run Steps 5–9 only when the user asked for the full Pi setup.)*

### 5. Install companion Pi packages

Check `$AGENT_DIR/settings.json` before each install; skip any package already present in
`packages` (whether as a string, version-pinned string, or object `{ "source": ... }`) so
existing pins and filters are preserved:

```bash
PI_CODING_AGENT_DIR="$AGENT_DIR" pi install npm:@gotgenes/pi-anthropic-auth
PI_CODING_AGENT_DIR="$AGENT_DIR" pi install npm:@dietrichgebert/ponytail
```

### 6. Restrict Ponytail out of main sessions in `$AGENT_DIR/settings.json`

Run this **after** all `pi install` commands so no subsequent install alters `packages`.

Inspect `packages` in `$AGENT_DIR/settings.json` with `python3` for entries whose source
matches `npm:@dietrichgebert/ponytail` (with or without an `@<version>` suffix, in string
or object form):

- If a single object entry already exists with `"extensions": []` and `"skills": []`, make
  no change (skip backup and write).
- If the entry is a string, replace it in place with:

  ```json
  {
    "source": "<preserved source string>",
    "extensions": [],
    "skills": []
  }
  ```

- If the entry is already an object, preserve its existing keys and add only any missing
  `"extensions": []` or `"skills": []` keys. If the user explicitly customized a non-empty
  `extensions` or `skills` filter on that object, keep their filter and warn in Step 10
  that Ponytail may still load outside Astra subagents.
- Remove any duplicate Ponytail entries.
- Keep every other key and every other package untouched, back up before writing, and
  validate JSON afterwards.

This keeps `@dietrichgebert/ponytail` managed by `pi update` while preventing both its
extension and its 6 skills from loading in main Pi sessions or non-Astra subagents.

### 7. Install the Pi-local `subagent` extension

First guard `$AGENT_DIR/extensions/subagent`:

- If `test -L "$AGENT_DIR/extensions/subagent"` is true (symlink), **skip Step 7** and
  report it (patching through a symlink would edit Pi's own installation).
- If `$AGENT_DIR/extensions/subagent` exists and does **not** contain
  `.managed-by-ping-expert-setup`, **skip Step 7** and report it so existing user
  customizations are never overwritten.

Locate Pi's `@earendil-works/pi-coding-agent` package directory (`PI_PKG_DIR`) and its
bundled `examples/extensions/subagent` directory (try in order):

1. If you are running inside Pi, take the `Examples:` path already shown in Pi's `<docs>`
   system prompt (`PI_PKG_DIR` is its parent directory) and verify
   `$PI_PKG_DIR/examples/extensions/subagent`.
2. Check Pi's managed installer layout: read
   `${PI_MANAGED_INSTALL_ROOT:-$AGENT_DIR/install}/current-version`, then check
   `${install_root}/releases/<ver>/node_modules/@earendil-works/pi-coding-agent`.
3. Otherwise resolve `command -v pi` with `python3` (`os.path.realpath`) and walk up
   parent directories until `package.json` has `"name": "@earendil-works/pi-coding-agent"`,
   then verify `examples/extensions/subagent` beside it.

Record `PI_PKG_DIR` for Step 10 as well. If no bundled `examples/extensions/subagent`
directory is found, skip Step 7 and report it in Step 10.

Locate the companion assets:
- `COMPANION="$REPO_DIR/docs/pi-setup/subagent-companion.ts"`
- `PATCH="$REPO_DIR/docs/pi-setup/subagent-1.9.0.patch"`

Check idempotency if `$AGENT_DIR/extensions/subagent/.managed-by-ping-expert-setup`
already exists:
- Compare the marker's recorded `pi_version`, `upstream_index_sha256`, `patch_sha256`, and
  `companion_sha256` against the current `pi --version`, upstream `index.ts`, `$PATCH`,
  and `$COMPANION`. If all four match, Step 7 is already up to date — leave
  `$AGENT_DIR/extensions/subagent` untouched.

Otherwise stage and patch in a fresh temporary directory (`STAGE_DIR="$(mktemp -d)"`):

1. Copy `$PI_PKG_DIR/examples/extensions/subagent/index.ts` and `agents.ts`, plus
   `$COMPANION` (as `subagent-companion.ts`), into `$STAGE_DIR`, and run
   `chmod -R u+w "$STAGE_DIR"` in case bundled files are read-only.
2. Compute `UPSTREAM_SHA` (SHA-256 of `$STAGE_DIR/index.ts`) and compare it against the
   tested Pi 1.9.0 hash `530aeb84f0d5de60716c50b267bbe53a3b28824fab9534964f339b19b74ecfa0`.
   Set `untested_base=true` if it differs (still proceed to the `git apply --check` gate
   below, and report `"untested base"` in Step 10 if the patch applies).
3. Inside `$STAGE_DIR`, run `git apply` with `GIT_CEILING_DIRECTORIES` set to
   `$(dirname "$STAGE_DIR")` so an enclosing git worktree cannot hijack patch paths (never
   use plain `patch`, which can prompt interactively):

   ```bash
   (
     cd "$STAGE_DIR" &&
     GIT_CEILING_DIRECTORIES="$(dirname "$STAGE_DIR")" git apply --check "$PATCH" &&
     GIT_CEILING_DIRECTORIES="$(dirname "$STAGE_DIR")" git apply "$PATCH"
   )
   ```

   Then confirm the patch actually modified `$STAGE_DIR/index.ts`:

   ```bash
   grep -q "subagent-companion" "$STAGE_DIR/index.ts"
   ```

   If either command fails, delete `$STAGE_DIR`, leave `$AGENT_DIR/extensions/subagent`
   untouched, and report the Pi version and mismatch in Step 10. Do **not** improvise a
   manual merge.
4. Write `$STAGE_DIR/.managed-by-ping-expert-setup` as JSON containing `pi_version`,
   `upstream_index_sha256`, `untested_base`, `patch_sha256`, and `companion_sha256`.
5. Run `mkdir -p "$AGENT_DIR/extensions"`. If a previous managed
   `$AGENT_DIR/extensions/subagent` exists, move it to
   `$AGENT_DIR/backups/ping-expert-setup-<timestamp>/subagent`, then move `$STAGE_DIR` to
   `$AGENT_DIR/extensions/subagent`.

### 8. Install user subagent definitions under `$AGENT_DIR/agents/`

Run `mkdir -p "$AGENT_DIR/agents"`. Copy from `$REPO_DIR/docs/pi-setup/agents/`:

- Always: `codex.md` and `fable.md`.
- **Opt-in only**: `mythos.md`, only if the user explicitly asked for Claude Mythos
  (Mythos requires approved Anthropic organization access).

For each target `$AGENT_DIR/agents/<name>.md`:
- If the file does **not** exist, create it.
- If the file **already exists**, leave it untouched (even if it carries our marker, so
  safety edits such as narrowing `tools:` on `fable.md` are never overwritten on a
  re-run). If its contents differ from the template, note that in Step 10.

### 9. Ensure `gpt-6.3-astra` (and optional `claude-mythos-5-2`) in `$AGENT_DIR/models.json`

Whenever creating or merging into `$AGENT_DIR/models.json`:
- If `$AGENT_DIR/models.json` does not exist yet, create it with this minimal wrapper
  (never add top-level `baseUrl`, `api`, or `apiKey` on `providers["openai-codex"]` or
  `providers["anthropic"]`, so Pi merges cleanly into each built-in provider catalog
  without wiping built-in models):

  ```json
  {
    "$schema": "https://pi.dev/schemas/models.schema.json",
    "providers": {
      "openai-codex": {
        "models": [
          "<model object from docs/pi-setup/models.astra63.json>"
        ]
      }
    }
  }
  ```

- If `$AGENT_DIR/models.json` already exists, back it up to
  `$AGENT_DIR/backups/ping-expert-setup-<timestamp>/` before writing (only if keys
  actually change), merge with `python3` without touching other providers or keys, and
  re-parse JSON.

1. **`openai-codex/gpt-6.3-astra` (required for Part B's `codex.md` unless already built in):**
   - Check Codex auth status non-interactively:

     ```bash
     PI_CODING_AGENT_DIR="$AGENT_DIR" pi auth check --provider openai-codex
     ```

   - If `openai-codex` auth is `ready` and
     `PI_CODING_AGENT_DIR="$AGENT_DIR" pi --list-models openai-codex` already includes
     `gpt-6.3-astra`, skip adding it — Pi's built-in catalog already provides it.
   - Otherwise read `$REPO_DIR/docs/pi-setup/models.astra63.json` (or fetch
     `https://raw.githubusercontent.com/zihaofeng2001/ping-expert/main/docs/pi-setup/models.astra63.json`)
     and add that model object to `providers["openai-codex"].models` in
     `$AGENT_DIR/models.json` (skip if an entry with `"id": "gpt-6.3-astra"` already
     exists).

2. **`anthropic/claude-mythos-5-2` (opt-in only — run only if the user explicitly asked for Claude Mythos):**
   - Check Anthropic auth status non-interactively:

     ```bash
     PI_CODING_AGENT_DIR="$AGENT_DIR" pi auth check --provider anthropic
     ```

     `pi --list-models` hides unauthenticated providers, so only treat `pi --list-models`
     as authoritative when `pi auth check --provider anthropic` exits `0` (`ready`).
   - If Anthropic auth is `ready` and
     `PI_CODING_AGENT_DIR="$AGENT_DIR" pi --list-models anthropic` already includes
     `claude-mythos-5-2`, skip adding it — Pi's built-in catalog already provides it.
   - Otherwise read `$REPO_DIR/docs/pi-setup/models.mythos.json` (or fetch
     `https://raw.githubusercontent.com/zihaofeng2001/ping-expert/main/docs/pi-setup/models.mythos.json`)
     and add that model object to `providers["anthropic"].models` in
     `$AGENT_DIR/models.json` (skip if an entry with `"id": "claude-mythos-5-2"` already
     exists).

3. Step 10.2's `verify-pi-setup.mjs --expect-companion` (plus `--expect-mythos` only if
   Step 9.2 ran) verifies `gpt-6.3-astra` alongside built-in `openai-codex` models (and
   `claude-mythos-5-2` alongside built-in `claude-fable-5-2`) in Pi's `ModelRuntime` even
   before `pi auth login`. If any expected or built-in model is missing or `modelsError`
   is non-null, restore the `models.json` backup and report the error.

---

## Part C — Verify and report

### 10. Run non-interactive checks and report

Run:

1. Package list:

   ```bash
   PI_CODING_AGENT_DIR="$AGENT_DIR" pi list
   ```

   Confirm `ping-expert` is listed; if Part B ran, confirm `@gotgenes/pi-anthropic-auth`
   and `@dietrichgebert/ponytail (filtered)` are listed.

2. Non-interactive extension, skill, and `models.json` load check (no LLM call):
   Find a Node binary: prefer `command -v node`, falling back to Pi's bundled runtime
   `${XDG_DATA_HOME:-$HOME/.local/share}/pi-node/current/bin/node`. If both Node and
   `$PI_PKG_DIR/dist/index.js` exist, run `$REPO_DIR/docs/pi-setup/verify-pi-setup.mjs`:

   ```bash
   "$NODE_BIN" "$REPO_DIR/docs/pi-setup/verify-pi-setup.mjs" \
     --pi-package "$PI_PKG_DIR" \
     --agent-dir "$AGENT_DIR" \
     [--expect-companion] \
     [--expect-mythos]
   ```

   (Pass `--expect-companion` if Part B ran, and `--expect-mythos` only if Step 9.2
   (Claude Mythos) ran.)
   - **Rollback rule**: only if `verify-pi-setup.mjs` ran and reported non-empty
     `subagentErrors`, move `$AGENT_DIR/extensions/subagent` to
     `$AGENT_DIR/backups/ping-expert-setup-<timestamp>/subagent-failed` so Pi still starts
     cleanly, and report the error. Do **not** roll back if `node` itself was missing or
     unsupported (just report that the load check could not run).
   - If `verify-pi-setup.mjs` reports `modelsError`, `hasAstra63: false`,
     `hasOtherCodexModel: false`, or (when `--expect-mythos` ran) `hasMythos: false` /
     `hasFable: false` after Step 9 modified `models.json`, restore the `models.json`
     backup and report the error.

3. `ping-expert` CLI sanity check:

   ```bash
   python3 "$REPO_DIR/ping_expert.py" status
   ```

   Shell `status` and Pi both read `repos` and top-level default advisors from
   `$AGENT_DIR/ping-expert.json` (with explicit shell environment variables taking precedence).

4. Non-interactive provider auth readiness (never read or print secrets):

   ```bash
   PI_CODING_AGENT_DIR="$AGENT_DIR" pi auth check --provider anthropic
   PI_CODING_AGENT_DIR="$AGENT_DIR" pi auth check --provider openai-codex
   ```

   (Check only the providers relevant to what was configured.)

Then report to the user:

- what was installed and where (`$AGENT_DIR`),
- which files were created, modified, backed up, or skipped (and why, including any
  `untested_base` note from Step 7 or existing agent `.md` files left untouched in Step 8),
- which peer advisor(s) and whether the Part B companion stack are enabled,
- any `mcp.json` or `PING_EXPERT_SUBAGENTS` conflict found,
- exact login commands for any provider whose `pi auth check` was not `ready` (for example
  `pi auth login anthropic`, `pi auth login openai-codex`, or `pi auth login google-ai-ultra`),
- if `gpt-6.3-astra` or `claude-mythos-5-2` was added to `models.json`, a note to remove
  each manual entry once Pi's built-in catalog includes it,
- that the user should **start a new `pi` session** (rather than relying on `/reload` in
  an existing session) so package filtering, `models.json`, `extensions/subagent/`, and
  MCP server registration initialize cleanly,
- that `pi update` updates `ping-expert`, `@gotgenes/pi-anthropic-auth`, and
  `@dietrichgebert/ponytail`, while `$AGENT_DIR/extensions/subagent/` is a local patched
  copy that should be refreshed by re-running `SETUP_PI.md` after upgrading Pi.
