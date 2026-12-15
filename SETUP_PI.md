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
  repository as a Pi package so Pi exposes `mcp__ping_expert__ask_expert`,
  `mcp__ping_expert__expert_reply`, and `mcp__ping_expert__expert_status` directly with
  the right timeouts, prompt rules, `caller_model` injection, and the default three-expert
  panel (`claude:claude-fable-5-2:xhigh`, `agy:gemini-4-carbon-high`,
  `codex:gpt-6.3-astra:max`).
- **Part B (Steps 5–9) — Optional companion stack**: runs **only** when the user's prompt
  asked for the full Pi setup (or explicitly named these pieces):
  - Claude OAuth for **main Pi sessions** via the third-party package
    `npm:@gotgenes/pi-anthropic-auth` (users should review its source and their Anthropic
    subscription terms before use), plus optional `claude-mythos-5-2` `models.json` catalog
    registration if explicitly requested,
  - Ponytail (`npm:@dietrichgebert/ponytail`) installed as a filtered package that
    loads **only** for Astra subagents (never for main Pi sessions),
  - Pi-local coding `subagent` worker: **`codex` on `openai-codex/gpt-6.3-astra:medium`**
    is the sole shipped coding subagent template. Claude Fable is a read-only expert
    advisor, not a shipped coding subagent (existing unmodified `agents/fable.md` or
    `agents/mythos.md` files from earlier versions are safely backed up and removed).

  **Important differences in guarantees and runtime behavior:**
  - Unlike `ping-expert`'s read-only advisors and sandboxed Codex CLI subagent, Pi's local
    `codex` subagent is an **unsandboxed child `pi` process** with write and shell tools
    (`read, bash, edit, write, grep, find, ls`).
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

Run `pi --version`, `python3 --version`, and check the three default expert CLIs
(`claude:claude-fable-5-2:xhigh`, `agy:gemini-4-carbon-high`, `codex:gpt-6.3-astra:max`,
respecting any custom `PING_EXPERT_*_BIN` if set):

- **No `pi` (or Pi older than 1.9.0)**: stop. Tell the user to install or upgrade Pi
  (1.9.0+ with built-in MCP support), then run this setup again.
- **No `python3` (or older than 3.9)**: stop. Tell the user Python 3.9+ is required.
- **`claude` (`claude --version`)**: required for `claude:` experts. Note that Pi's
  Anthropic OAuth plugin does **not** replace the signed-in `claude` CLI that
  `ping-expert`'s read-only advisor runs.
- **`agy` (`command -v agy` and `agy models`)**: verify `gemini-4-carbon-high` (or any
  requested `agy:<model>`) appears in `agy models` using a short timeout (for example,
  10 seconds via `python3` `subprocess.run(..., timeout=10)` so an unauthenticated `agy`
  cannot hang).
- **`codex` (`codex --version`)**: 0.177.1+ tested for read-only Codex advisors (0.172.0+
  for built-in `run_subagent`). Note that Pi-local `codex` subagents in Part B use Pi's
  `openai-codex` auth, not the Codex CLI.

If **none** of the three expert CLIs (`claude`, `agy`, `codex`) is available, stop and tell
the user to install and sign in to at least one (recommended: all three for the default
panel), then run this setup again. If 1 or 2 are missing or unauthenticated, continue and
report which expert CLIs are missing in Step 10 (and warn if only a single expert CLI is
available and could be skipped by same-family matching). Do **not** freeze a reduced
`PING_EXPERT_ADVISORS` subset unless the user explicitly asked for a smaller panel.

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
Step 10, run the companion scripts directly from `$REPO_DIR/docs/pi-setup/` (they import
`$REPO_DIR/pi/companion-drift.mjs`, so do not download individual `.mjs` files in
isolation; if pinned to an older release tag that lacks `docs/pi-setup/sync-pi-setup.mjs`,
update the package or point `REPO_DIR` at a current checkout and note that in Step 10).

### 3. Check `$AGENT_DIR/mcp.json` for overrides

If `$AGENT_DIR/mcp.json` exists, inspect it for any `ping-expert` or legacy `ping-claude`
server entry. Do **not** edit `mcp.json` automatically: a `ping-expert` entry in
`mcp.json` overrides the extension's registration and its environment settings.
Python still reads the `repos` map and top-level default advisor settings directly.
Record any matching entry and report it in Step 10.

### 4. Configure `ping-expert.json` (only if non-default settings are needed)

Resolve the effective config file path once (matching `pi/extension.ts`, where
`PING_EXPERT_CONFIG` redirects **all** Pi and Python settings when set):

```bash
CONFIG_FILE="$(python3 -c 'import os, sys; c = (os.environ.get("PING_EXPERT_CONFIG") or "").strip(); print(os.path.abspath(os.path.expanduser(c)) if c else os.path.join(sys.argv[1], "ping-expert.json"))' "$AGENT_DIR")"
```

`pi/extension.ts` already defaults `PING_EXPERT_WAIT` to `150` and
`PING_EXPERT_SUBAGENTS` to `off`. Do not create `$CONFIG_FILE` unless a non-default value
is actually needed:

- For a **repository-specific panel**, after verifying the requested models and backing
  up `$CONFIG_FILE` as described below, run
  `python3 "$REPO_DIR/ping_expert.py" set-advisors <specs> --workdir <checkout>`.
  Verify the [repository setting](README.md#choose-the-advisors) with
  `python3 "$REPO_DIR/ping_expert.py" status --workdir <checkout>`.
  This updates the `repos` map in `$CONFIG_FILE`, shared with other clients.
- **Global peer advisor panel**: by default, leave `"PING_EXPERT_ADVISORS"` unset so the
  server's built-in three-expert panel (`claude:claude-fable-5-2:xhigh`,
  `agy:gemini-4-carbon-high`, `codex:gpt-6.3-astra:max`) applies automatically. Do **not**
  write a reduced subset just because one CLI was missing in Step 1. Only if the user
  explicitly asked for a different global panel (and Step 1 verified the requested
  CLIs/models), set `"PING_EXPERT_ADVISORS"` in `$CONFIG_FILE` (as a JSON string array or
  comma-separated string) — and only if neither `PING_EXPERT_ADVISORS` nor legacy
  `PING_EXPERT_SECOND` is already configured. (If an existing legacy key such as
  `PING_EXPERT_MODEL`, `PING_EXPERT_EFFORT`, or `PING_EXPERT_SECOND` in `$CONFIG_FILE` or
  the environment pins the panel instead of the three-expert default, report it in Step 10.)
- **Built-in Codex subagents (Part A only, no Part B)**: only if the user explicitly asked
  for `ping-expert`'s built-in sandboxed Codex subagents without Part B, and
  `codex --version` succeeds, set `"PING_EXPERT_SUBAGENTS": "on"` in `$CONFIG_FILE`
  (unless already set).
- **Conflict check when Part B is running**: check both `$CONFIG_FILE` and the shell
  environment variable `PING_EXPERT_SUBAGENTS`. If either enables subagents
  (`on`/`true`/`1`/`yes`), do **not** silently flip `$CONFIG_FILE`; warn in Step 10
  that `PING_EXPERT_SUBAGENTS=on` injects *"Use no other kind of subagent"* into the
  system prompt and conflicts with Pi's local `subagent` tool, so the user should set it
  to `"off"` in `$CONFIG_FILE` (or unset the env var).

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

This keeps `@dietrichgebert/ponytail` managed by `pi update --extensions` while preventing
both its extension and its 6 skills from loading in main Pi sessions or non-Astra subagents.

### 7. Locate `PI_PKG_DIR` and `NODE_BIN`, and check built-in models

First locate a Node binary (`NODE_BIN`): prefer `command -v node`, falling back to Pi's
bundled runtime `${XDG_DATA_HOME:-$HOME/.local/share}/pi-node/current/bin/node`.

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

Record `PI_PKG_DIR` and `NODE_BIN` for Steps 8–10.

Before adding missing model entries to `$AGENT_DIR/models.json`, check whether Pi's
built-in catalog already provides them **only when the entry is absent from
`$AGENT_DIR/models.json`** (an existing stale official entry in `models.json` is always
upgraded in place regardless of `pi --list-models`, because `pi --list-models` includes
entries loaded from `models.json`):

- **`openai-codex/gpt-6.3-astra`**: if `$AGENT_DIR/models.json` does **not** already
  contain `"id": "gpt-6.3-astra"` under `providers["openai-codex"].models`, run:

  ```bash
  PI_CODING_AGENT_DIR="$AGENT_DIR" pi auth check --provider openai-codex
  ```

  If auth exits `0` (`ready`) and
  `PI_CODING_AGENT_DIR="$AGENT_DIR" pi --list-models openai-codex` already lists
  `gpt-6.3-astra`, record `--skip-astra-model` for Step 8.
- **`anthropic/claude-mythos-5-2` (opt-in only — only if the user explicitly asked for Claude Mythos)**:
  if `$AGENT_DIR/models.json` does **not** already contain `"id": "claude-mythos-5-2"`
  under `providers["anthropic"].models`, run:

  ```bash
  PI_CODING_AGENT_DIR="$AGENT_DIR" pi auth check --provider anthropic
  ```

  (`pi --list-models` hides unauthenticated providers, so only treat it as authoritative
  when `pi auth check --provider anthropic` exits `0`.) If auth is `ready` and
  `PI_CODING_AGENT_DIR="$AGENT_DIR" pi --list-models anthropic` already lists
  `claude-mythos-5-2`, record `--skip-mythos-model` for Step 8.

### 8. Sync `extensions/subagent/`, `agents/*.md`, and `models.json`

Use the deterministic helper `$REPO_DIR/docs/pi-setup/sync-pi-setup.mjs` (it shares the
exact same manifest and canonical hashing logic as `pi/extension.ts` and
`verify-pi-setup.mjs`). Run a dry-run (`--check`, the default) first if you want to
preview the plan, then run with `--apply`:

```bash
"$NODE_BIN" "$REPO_DIR/docs/pi-setup/sync-pi-setup.mjs" \
  --agent-dir "$AGENT_DIR" \
  --pi-package "$PI_PKG_DIR" \
  [--include-mythos] \
  [--skip-astra-model] \
  [--skip-mythos-model] \
  --apply
```

Pass `--include-mythos` **only** if the user explicitly asked to register Claude Mythos
(`anthropic/claude-mythos-5-2`) in `$AGENT_DIR/models.json` for **main Pi sessions**
(Mythos requires approved Anthropic organization access; `--include-mythos` never installs
a coding subagent). If `anthropic/claude-mythos-5-2` already exists in `models.json` as an
unmodified outdated official entry, `sync-pi-setup.mjs` upgrades it in place even without
`--include-mythos`.

What `sync-pi-setup.mjs --apply` touches, skips, and backs up:

- **`$AGENT_DIR/extensions/subagent/`**:
  - Skips if `extensions/subagent` is a symlink (never patches Pi's own install), exists
    without `.managed-by-ping-expert-setup` (unmanaged user extension), or has locally
    hand-edited files relative to `installed_files` recorded in the marker.
  - Skips rebuild when all content hashes (`patch_sha256`, `companion_sha256`, and all
    upstream `examples/extensions/subagent/*.ts` files) already match — even if Pi's
    version string bumped with identical upstream files.
  - Otherwise stages all upstream `examples/extensions/subagent/*.ts` files plus
    `docs/pi-setup/subagent-companion.ts` in a temporary directory, gates on
    `git apply --check` with `GIT_CEILING_DIRECTORIES` isolated, verifies `index.ts`
    references `subagent-companion`, records `upstream_files` and `installed_files` in
    `.managed-by-ping-expert-setup` (setting `untested_base: true` if upstream `index.ts`
    or `agents.ts` differs from the tested Pi 1.9.0 base), backs up any prior managed copy
    to `$AGENT_DIR/backups/ping-expert-setup-<timestamp>/subagent`, and swaps the staged
    directory into place safely (including across filesystems such as `/tmp` -> NFS `$HOME`).
    If `git apply` fails, it leaves `$AGENT_DIR/extensions/subagent` untouched; do **not**
    improvise a manual merge.
- **`$AGENT_DIR/agents/codex.md`** (the sole Pi-local coding subagent, on
  `openai-codex/gpt-6.3-astra:medium`) and retired official templates (`fable.md`,
  `mythos.md`):
  - Missing `codex.md`: installs the official template from `$REPO_DIR/docs/pi-setup/agents/codex.md`.
  - Matches current template SHA-256: leaves untouched (`up-to-date`).
  - Matches a known prior official template SHA-256 (from `pi/companion-drift.mjs` or
    `$AGENT_DIR/.ping-expert-pi-setup.json`): backs up the old file to
    `$AGENT_DIR/backups/ping-expert-setup-<timestamp>/agents/` and upgrades it in place.
  - Differs from all official template hashes (customized or symlinked): leaves untouched
    and reports a warning (calling out deprecated historical models such as
    `openai-codex/gpt-6.2-astra`).
  - Retired official templates (`fable.md`, `mythos.md` from earlier versions): if a regular
    file matches an authoritative retired official SHA-256 from `pi/companion-drift.mjs`,
    copies and verifies it under `$AGENT_DIR/backups/ping-expert-setup-<timestamp>/agents/`
    and removes it so only GPT-6.3-Astra (`codex`) remains as a managed coding subagent. Any
    customized or symlinked copy is left untouched with a warning.
- **`$AGENT_DIR/models.json`**:
  - Inspects existing entries **first** using recursive key-sorted canonical JSON SHA-256
    so formatting/indentation differences do not cause false mismatches.
  - Existing entry matching current template: `up-to-date`. Existing unmodified stale
    official entry: backs up `models.json` and updates that entry in place while keeping
    all other providers and models untouched. Customized entry: left untouched with a
    warning. Malformed `models.json`: left untouched and reported as an error.
  - Absent entry (unless skipped via `--skip-astra-model` / `--skip-mythos-model` or
    opt-in Mythos without `--include-mythos`): merges the minimal provider entry
    (never adding top-level `baseUrl`, `api`, or `apiKey` on `providers["openai-codex"]`
    or `providers["anthropic"]` so built-in models survive), validates JSON by re-parsing
    after write, and records verified official hashes in
    `$AGENT_DIR/.ping-expert-pi-setup.json` (never recording customized hashes).

### 9. Check `sync-pi-setup.mjs` output before verification

Inspect the JSON report printed by `sync-pi-setup.mjs --apply`:
- Confirm `ok: true` (if `errors` is non-empty, stop modifying the failed target and report
  the exact error in Step 10).
- Note any `warnings` (for example `skip-customized` on an agent file whose `tools:` or
  `model:` was edited, or `untested_base: true`) so you include them in Step 10.
- Step 10.2's `verify-pi-setup.mjs --expect-companion` (plus `--expect-mythos` only if
  `--include-mythos` ran) verifies `gpt-6.3-astra` alongside built-in `openai-codex`
  models (and `claude-mythos-5-2` alongside built-in `claude-fable-5-2`) in Pi's
  `ModelRuntime` even before `pi auth login`, as well as validating each agent's
  frontmatter `model:` and confirming zero stale official templates remain.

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

2. Non-interactive extension, skill, `models.json`, and companion drift check (no LLM call):
   If Part B was skipped, locate `NODE_BIN` (`command -v node` or
   `${XDG_DATA_HOME:-$HOME/.local/share}/pi-node/current/bin/node`) and `PI_PKG_DIR`
   using the lookup in Step 7. If both `$NODE_BIN` and `$PI_PKG_DIR/dist/index.js` exist,
   run `$REPO_DIR/docs/pi-setup/verify-pi-setup.mjs`:

   ```bash
   "$NODE_BIN" "$REPO_DIR/docs/pi-setup/verify-pi-setup.mjs" \
     --pi-package "$PI_PKG_DIR" \
     --agent-dir "$AGENT_DIR" \
     [--expect-companion] \
     [--expect-mythos]
   ```

   (Pass `--expect-companion` if Part B ran, and `--expect-mythos` only if
   `--include-mythos` ran in Step 8.)
   - **Surgical rollback rules** (never trigger rollback on general drift failures in
     `failures` alone):
     - Only if Step 8 actually installed or upgraded `$AGENT_DIR/extensions/subagent` in
       this run (`subagent.applied === true`) **and** `verify-pi-setup.mjs` reported
       non-empty `subagentErrors`, move `$AGENT_DIR/extensions/subagent` to
       `$AGENT_DIR/backups/ping-expert-setup-<timestamp>/subagent-failed` (and restore any
       `subagent.backupPath` if upgrading a prior working copy) so Pi still starts cleanly,
       and report the error. Never move an unmanaged or skipped `extensions/subagent`, and
       do **not** roll back if `node` itself was missing or unsupported (just report that
       the load check could not run).
     - Only if Step 8 modified or created `$AGENT_DIR/models.json` in this run
       (`models.applied === true`) **and** `verify-pi-setup.mjs` reports `modelsError`,
       `hasAstra63: false`, `hasOtherCodexModel: false`, or (when `--expect-mythos` ran)
       `hasMythos: false` / `hasFable: false`, restore `models.backupPath` (or remove the
       newly created `$AGENT_DIR/models.json` if there was no prior file) and report the
       error.
   - Review both `failures` and `warnings` (including customized agent/model warnings and
     any deprecated-model warning such as `openai-codex/gpt-6.2-astra`) and report them.

3. `ping-expert` CLI sanity check:

   ```bash
   python3 "$REPO_DIR/ping_expert.py" status
   ```

   Shell `status` and Pi both read `repos` and top-level default advisors from
   `$CONFIG_FILE` (`$AGENT_DIR/ping-expert.json` unless `PING_EXPERT_CONFIG` is set),
   with explicit shell environment variables taking precedence.

4. Non-interactive provider auth readiness (never read or print secrets):

   ```bash
   PI_CODING_AGENT_DIR="$AGENT_DIR" pi auth check --provider anthropic
   PI_CODING_AGENT_DIR="$AGENT_DIR" pi auth check --provider openai-codex
   ```

   (Check only the providers relevant to what was configured.)

Then report to the user:

- what was installed and where (`$AGENT_DIR`),
- which files were created, upgraded, backed up, or skipped (and why, including any
  `untested_base` note, customized `agents/*.md` / `models.json` files left untouched, or
  deprecated-model warnings from Step 8 / Step 10),
- which peer advisor(s) are active, which of the three default expert CLIs (`claude`, `agy`
  with `gemini-4-carbon-high`, `codex`) are ready or missing (and how to install/sign in to
  missing CLIs or narrow the panel with `set-advisors` / `PING_EXPERT_ADVISORS`, plus any
  legacy setting pinning the panel), and whether the Part B companion stack is enabled,
- any `mcp.json` or `PING_EXPERT_SUBAGENTS` conflict found,
- exact login commands for any provider whose `pi auth check` was not `ready` (for example
  `pi auth login anthropic`, `pi auth login openai-codex`, or `pi auth login google-ai-ultra`),
- if `gpt-6.3-astra` or `claude-mythos-5-2` was added to `models.json`, a note to remove
  each manual entry once Pi's built-in catalog includes it,
- that the user should **start a new `pi` session** (rather than relying on `/reload` in
  an existing session) so package filtering, `models.json`, `extensions/subagent/`, and
  MCP server registration initialize cleanly,
- that `pi update git:github.com/zihaofeng2001/ping-expert` updates just the unpinned
  package and `pi update --extensions` updates all installed packages, including the
  companion npm packages. Plain `pi update` updates Pi itself, not its packages.
- If Part B ran, explain that `pi/extension.ts` checks at session start for outdated
  managed files in `$AGENT_DIR/extensions/subagent/`, `agents/*.md`, and `models.json`.
  If the warning includes a `sync-pi-setup.mjs --upgrade-only --apply` command, tell the
  user to run the exact command shown and restart Pi. They can opt out of these checks
  via `"PING_EXPERT_CHECK_DRIFT": "off"` in `$CONFIG_FILE` (by default
  `$AGENT_DIR/ping-expert.json`).
