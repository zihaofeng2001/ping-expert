# ping-expert

Ask your coding agent to **ping an expert** — for a one-off question, a specific step, or
across every key stage of a task — for independent, read-only peer reviews in parallel. No
expert sees another's answer, and opinions come back in random order. Your main agent writes
the code itself or delegates it to a **subagent**, checks the result, weighs or overrules
the experts' takes, and tells you what it decided in its own words.

| Main session | Install | Update | Who writes code when you delegate? |
|---|---|---|---|
| Antigravity (`agy`) | [Install](#quick-setup-with-antigravity) | [Update](#agy-cli-and-rules) | With Codex installed: `run_subagent` → Codex CLI → GPT-6.3-Astra (`medium`), sandboxed |
| Pi (`pi`) | [Install](#quick-setup-with-pi) | [Update](#pi-package-and-local-subagents) | With the optional companion setup: `subagent` → child Pi process → GPT-6.3-Astra (`medium`), unsandboxed |

Both clients use the same `ping-expert` MCP server program for reviews. **By default,
every review queries three read-only experts in parallel: Claude Fable 5.2 (`xhigh`),
Gemini 4 Carbon (High), and GPT-6.3-Astra (`max`).** Experts in the calling model's
family are skipped automatically. For delegated coding, the sole shipped/default coding
subagent in both `agy` and Pi is **GPT-6.3-Astra (`medium`)**; Claude Fable is a read-only
expert, not a shipped coding subagent. You can
[narrow or customize the panel](#default-three-expert-panel) per repository or globally.

[Usage examples](#use-it) · [Manual CLI install](#manual-cli-install) · [Other MCP clients](#connect-your-worker-agent) · [Configuration](#configuration)

## Install

Both setups use Python 3.9+ and the signed-in CLIs for the [three default experts](#requirements)
(`claude`, `agy`, and `codex`). Setup still completes as long as at least one
non-same-family expert CLI is available (`claude` or `codex` inside `agy`; any of the
three in Pi), and tells you how to sign in to the rest or narrow the panel.

### Quick setup with Antigravity

Paste this into an **interactive `agy` session**. You'll need to approve changes under
`~/.gemini`, which you can't do in a headless `agy -p` run.

```text
Set up ping-expert on this machine. Run
curl -fsSL https://raw.githubusercontent.com/zihaofeng2001/ping-expert/main/SETUP.md
and follow the steps it prints, in order. When you are done, tell me what you installed
and which files you changed.
```

[SETUP.md](SETUP.md) installs the CLI, registers the MCP server with the default
three-expert panel, allows the tools and adds [rules](GEMINI.sample.md) to
`~/.gemini/GEMINI.md`. If it finds `codex` on your `PATH`, it enables `run_subagent`
(GPT-6.3-Astra `medium`) unless your existing registration turns it off.
**Start a new `agy` session.**

### Quick setup with Pi

**For reviews only**, run this in a terminal with Pi 1.9.0+ and `python3` on your `PATH`:

```bash
pi install git:github.com/zihaofeng2001/ping-expert
```

The package bundles `ping_expert.py` and registers the MCP tools and prompt rules.
You don't need a separate `ping-expert` CLI or an `mcp.json` edit. The package alone
does **not** install Pi-local coding subagents.

**For reviews and the Pi-local GPT-6.3-Astra (`medium`) coding subagent**, paste this into `pi` instead. It also
works if you already installed the package:

```text
Set up ping-expert and the full Pi companion stack on this machine. Run
curl -fsSL https://raw.githubusercontent.com/zihaofeng2001/ping-expert/main/SETUP_PI.md
and follow Parts A, B and C in order. Tell me what you installed, which files you
changed, and any `pi auth login` commands I still need to run.
```

[Part B of SETUP_PI.md](SETUP_PI.md#part-b--optional-companion-stack) adds the sole
Pi-local coding subagent, **`codex` (GPT-6.3-Astra `medium`)**, with Ponytail loaded only
for Astra subagents. On Node 22.19+, it also installs third-party
`pi-openai-long-context` (**872k** `openai-codex` context / **1.05M** API-key `openai`
context via `openai-long-context.json`), and on Pi 1.10.0+ (Node 22.19+) adds third-party
`pi-openai-codex-compat` (**Fast** mode `service_tier: "priority"`, Codex native remote
compaction at 90%, and Codex `apply_patch` / `exec_command` tools via
`openai-codex-compat.json`) for both main Pi sessions and Pi-local `openai-codex`
subagents (note: Fast mode uses 2x rate/quota and requests above 272k tokens use
long-context rates across up to 4 parallel subagents, and in main sessions both also apply
to supported API-key `openai/*` models at direct API billing; both remain configurable or
toggleable with `/codex-settings` and `/long-context`). It also installs third-party Claude
OAuth for using Claude in your **main Pi session** (plus opt-in `claude-mythos-5-2`
`models.json` registration if you ask for Claude Mythos in that prompt — never as a coding
subagent). For the GPT-6.3-Astra subagent, sign in through Pi with
`pi auth login openai-codex` if needed.

This local `codex` subagent has **unsandboxed file and shell access**. Keep
`PING_EXPERT_SUBAGENTS=off` (the Pi default). This turns off the server's built-in Codex
CLI subagents, not Pi's local `subagent` tool.

For either option, finish any requested sign-ins and **start a new `pi` session**.

## Update

If you use both clients, update both installs. They share [repository advisor settings](#choose-the-advisors)
but run separate copies of the server. Updates keep your advisor sessions and logs.
Coming from `ping-claude` 0.5.0 or earlier? [Migrate first](#migrating-from-ping-claude-050-or-earlier).

> [!NOTE]
> **Updating from an earlier `ping-expert` install with no panel configured?** The
> built-in default panel is now all three experts (`claude:claude-fable-5-2:xhigh`,
> `agy:gemini-4-carbon-high`, `codex:gpt-6.3-astra:max`), which sends your uncommitted diff
> to all three CLIs and uses each account's quota (including Codex fast mode; set
> `PING_EXPERT_CODEX_FAST=off` to disable fast mode). To keep Claude Fable only, set
> `PING_EXPERT_ADVISORS=claude:claude-fable-5-2:xhigh` or run
> `ping-expert set-advisors claude:claude-fable-5-2:xhigh`.

### agy: CLI and rules

**Used the quick setup?** Paste the [same prompt](#quick-setup-with-antigravity) into
interactive `agy` again. It updates the CLI, MCP registration, tool permissions and rules.
If you've installed Codex since the last setup, this can enable writable subagents unless
the MCP registration explicitly sets `PING_EXPERT_SUBAGENTS=off`. Keep custom rules
outside the `ping-expert` markers in `~/.gemini/GEMINI.md`.

**Installed manually?** Update the CLI the same way you installed it:

| Install method | Update command |
|---|---|
| `uv` | `uv tool install --force git+https://github.com/zihaofeng2001/ping-expert` |
| `pipx` | `pipx install --force git+https://github.com/zihaofeng2001/ping-expert` |
| Single file | Rerun the [single-file download](#manual-cli-install). |

These commands update only the executable. If tools or rules changed, also update your
[client configuration](#connect-your-worker-agent) and [rules](GEMINI.sample.md).
Check `ping-expert --version` and `agy mcp list`, then **start a new `agy` session**.

### Pi: package and local subagents

To update **only ping-expert** (the bundled server, extension and prompt rules):

```bash
pi update git:github.com/zihaofeng2001/ping-expert
```

To update **all installed packages**, including the companion npm packages, use
`pi update --extensions` instead. Plain `pi update` updates Pi itself, not its packages.
Check `pi list` for the installed source; a pinned tag or commit stays pinned.

**Start a new `pi` session.** If you installed Part B, package updates don't rewrite your
local `extensions/subagent/`, `agents/*.md` or `models.json`. If Pi reports outdated or
retired managed files (including earlier unmodified `agents/fable.md` or
`agents/mythos.md`), run the exact `sync-pi-setup.mjs --upgrade-only --apply` command it
prints, then restart Pi. The sync backs up retired official files before removing them,
skips customizations, and never writes preference files (`settings.json`,
`openai-long-context.json`, `openai-codex-compat.json`). Existing Part B users upgrading
from an earlier setup who want the new Codex Fast, native compaction, and 872k long-context
defaults should also run `pi update` (to `1.10.0+`) and re-run Part B of
[SETUP_PI.md](SETUP_PI.md).

## Use it

**Check the setup without starting a review.** Ask in either client:

> Use `expert_status` to show this repository's panel and which experts would be queried.

**Review only.** No subagent needed:

> Ping an expert about the retry change. Could it submit the same request twice?

**Delegate, then review.** Pick the prompt for your setup:

- **agy:** “Use `run_subagent` to have Astra implement the retry fix. Check the diff,
  run the tests, then ping an expert on the result.”
- **Pi with Part B:** “Use the local `subagent` tool with agent `codex` to implement
  the retry fix. Check the diff, run the tests, then ping an expert on the result.”

In Pi, `codex` is the name of a [child Pi agent](docs/pi-setup/agents/codex.md) using
`openai-codex/gpt-6.3-astra:medium`, **not** the Codex CLI. It runs with `--no-mcp`.

In both workflows the **main session** calls `ask_expert` (`mcp__ping_expert__ask_expert`
in Pi). The server attaches the checkout's Git status and diff. If the call returns a
ticket, the main session collects the answers with `expert_reply`. When you want experts
involved across a whole task, ask your agent to involve experts for the task to engage
[multi-stage checkpoints](#pings-without-asking) (or enable `PING_EXPERT_PROACTIVE=on` to
ping automatically without asking).

<a id="review-with-three-experts"></a>
### Default three-expert panel

Unless explicitly overridden, `ping-expert` launches all three experts in parallel as
separate, read-only CLI processes. Each uses its own CLI login and quota, not Pi's model
providers.

| Default expert | Launched by `ping-expert` |
|---|---|
| Claude Fable 5.2 (`xhigh`) | Claude Code: `claude -p` |
| Gemini 4 Carbon (High) | Antigravity: `agy --print` |
| GPT-6.3-Astra (`max`) | Codex: `codex exec -s read-only` |

The server automatically skips experts in the **calling model's** family. Pi fills
`caller_model` from the main session; the `agy` rules ask the agent to pass it when known.
With the default panel, a Claude Fable 5.2 main session asks Carbon and GPT-6.3-Astra; a
Gemini 4 Carbon main session asks Fable and GPT-6.3-Astra; a GPT-6.3-Astra main session
asks Fable and Carbon. Delegating coding to the GPT-6.3-Astra (`medium`) subagent alone
does **not** skip the GPT-6.3-Astra (`max`) expert.

To **customize or narrow** the panel for one repository (for example, to use Claude Fable
only on a machine without `agy` or `codex`), run **one** command from that repository.
With the CLI:

```bash
ping-expert set-advisors claude:claude-fable-5-2:xhigh
```

With only the Pi package installed:

```bash
python3 "${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/git/github.com/zihaofeng2001/ping-expert/ping_expert.py" \
  set-advisors claude:claude-fable-5-2:xhigh
```

The [repository setting](#choose-the-advisors) takes effect on the next ping in both
clients (`set-advisors --clear` removes the repository path override so it falls back to
your scope/global default or the built-in three-expert panel).

## What you get

The diagram shows the server's built-in Codex subagents. Pi's optional local subagents
replace the lower path; the expert review path is the same. In the diagram and reference
sections below, "worker" refers to your main agent session calling `ping-expert`.

![How ping-expert works: you talk to the workers. Each worker reaches the ping-expert MCP server. ask_expert queries a parallel panel of read-only peer advisors (Claude, Antigravity, Codex) and returns their opinions in random order. The optional run_subagent starts Codex subagents, which write your code inside a sandbox.](docs/ping-expert-flow.png)

<details>
<summary>What the server enforces and what depends on the agent</summary>

| Rule | How it is enforced |
|---|---|
| Advisors cannot write code | Hard for what they can change. Claude advisors start with `--tools "Read,Grep,Glob" --restricted` (no edit/shell tool exists, no user settings/hooks/plugins/skills, and file reads stay inside `workdir` and Claude's own neutral `cwd`). Antigravity advisors run with `--settings` deny rules for writing files, running commands and calling MCP servers. Codex advisors run with `-s read-only`, `approval_policy="never"`, `web_search="disabled"`, `--ignore-user-config`, `--ignore-rules`, `--ephemeral`, `--disable apps/plugins/hooks` (plus any supported optional flags discovered via `codex features list`, such as `view_image`, `image_generation`, `goals`, `sleep_tool`, `browser_use`, `computer_use`, `multi_agent`, `multi_agent_v2`; if the feature probe fails or returns unparseable output, it is not cached and Code Mode `tool_call` items fail closed), an isolated temp cwd outside the state dir, and fail-closed event-stream abort on any non-allowlisted item, `tool_call` (only Code Mode `exec`/`wait` are permitted when the feature probe succeeds), or MCP call. In standard mode (`mcp_servers={}`), only read-only sandboxed commands and empty built-in `codex` resource-listing calls are permitted (unlike Claude's `--restricted`, Codex read-only shell commands are not confined to `workdir`). When `PING_EXPERT_CODEX_ROFS` is active (`on`, or `auto` on restricted Linux hosts such as Ubuntu 24.04 AppArmor where `codex sandbox` / `bwrap` fails), `rofs` file tools (`read_file`, `list_dir`, `find_files`, `grep_files`, registered with `required=true`) are confined to `workdir` plus any turn-scoped diff spill file; shell tools (`shell_tool`, `unified_exec`) and `view_image` are disabled alongside `-s read-only` and fail-closed event-stream abort on any `command_execution`, `file_change`, or unauthorized MCP call. |
| Astra stays focused on code-related tasks | Soft by default. The server instructions, tool description, rules file, and Pi extension instruct agents to omit Astra with `exclude: ["astra"]` (or `--exclude astra`) on non-code tasks when using the configured panel, unless explicitly requested. For permanently non-code repositories, `ping-expert set-advisors` removes Astra from the repository's default panel (explicit one-off `advisors` selectors remain available if requested). |
| [Default advisors per repository](#choose-the-advisors) | Hard. Every client uses the repository of the requested `workdir`. Set a panel once with `ping-expert set-advisors` and all linked worktrees share it. |
| Parallel peer panel with no rank or ordering bias | Hard for parallel dispatch, isolation, and random order. Every active advisor receives the same question in parallel, sees only its own answer, and returns in random order; `caller_model` skips same-family peers across all backends (auto-filled in Pi; rule-driven in other clients). |
| Persistent Claude memory per repository and model | Hard. Each Claude model in the panel keeps one Claude Code session per repository (worktrees share it; per-model file locks let different Claude models answer in parallel). A worker that names its thread asks on a [branch](#branches) of that session instead. Antigravity and Codex advisors are stateless. |
| The worker pings only when asked (or proactively if `PING_EXPERT_PROACTIVE=on`) | Soft. The request-scoped stages (or proactive checkpoints when `PING_EXPERT_PROACTIVE=on`) live in the server's MCP instructions, in the tool description, and in the rules file (or, in Pi, the extension's system prompt). The worker model follows them; nothing forces it. |
| You never read the advisors' raw output | By design. Advisors have no interface. Their answers go to the worker and to a local log file. |
| The advisors see the uncommitted work | Hard. `ping-expert` runs `git status` and `git diff HEAD` in the worker's checkout once per ping (prioritizing pointed `paths`, source, tests, docs, then generated/asset files, up to `PING_EXPERT_DIFF_LIMIT`, with a temporary full-diff file and line index when truncated) and attaches the result to every peer, so it does not depend on the worker. |
| The worker may overrule any advisor and must rewrite their takes with per-advisor attribution; when it overrules, it must name the risk raised and say why it does not hold | Soft. This is an instruction in the server's MCP instructions, in the tool description and after every answer (grouping shared consensus and calling out each advisor's distinct points by model name). The worker model follows it; nothing forces it. |

</details>

## Requirements

- Python 3.9 or newer. Only the standard library is used.
- For the default three-expert panel (install and sign in to all three, or narrow the panel
  to the CLIs you have):
  - [Claude Code](https://code.claude.com/docs) CLI (`claude` on your `PATH`; must know
    `--restricted`; 2.1.332 tested) for `claude:` experts.
  - Antigravity CLI (`agy` on your `PATH`; 1.5.22 tested) for `agy:` experts.
  - [Codex](https://github.com/openai/codex) CLI (`codex` on your `PATH`; 0.177.1 and 0.178.0
    tested for read-only Codex experts, 0.172.0 and 0.178.0 for built-in `run_subagent`) for
    `codex:` experts and built-in coding subagents.
- For the Pi package extension only: Pi with built-in MCP support (`pi` on your `PATH`;
  1.9.0+ for core reviews, 1.10.0+ and Node 22.19+ for the full Part B Codex companion
  stack; 1.10.0 is the version tested) and `python3` on your `PATH`.
- macOS or Linux. Windows is untested; it has no `flock`, so only pings from the same
  agent session are serialized there.

## Manual CLI install

For a manual `agy` setup or another MCP client, pick one method, then
[connect your worker agent](#connect-your-worker-agent). [Pi](#quick-setup-with-pi)
already bundles the server.

With `uv`:

```bash
uv tool install git+https://github.com/zihaofeng2001/ping-expert
```

With `pipx`:

```bash
pipx install git+https://github.com/zihaofeng2001/ping-expert
```

As a single file, on any machine that has Python:

```bash
mkdir -p ~/.local/bin && curl -fsSL https://raw.githubusercontent.com/zihaofeng2001/ping-expert/main/ping_expert.py \
  -o ~/.local/bin/ping-expert && chmod +x ~/.local/bin/ping-expert
```

To try it without installing anything, straight from GitHub:

```bash
uvx --from git+https://github.com/zihaofeng2001/ping-expert ping-expert --version
```

Prebuilt packages (`.whl`, `.tar.gz`), the single-file `ping_expert.py` script, and
`SHA256SUMS.txt` are also attached to each
[GitHub Release](https://github.com/zihaofeng2001/ping-expert/releases). To pin a
version with `uv`, `pipx`, or `pi install`, append `@v0.7.0` (or another tag; `pi install`
requires `v0.7.0` or later, since earlier tags predate `package.json`) to the repository
URL.

### Migrating from `ping-claude` (`0.5.0` or earlier)

Version `0.6.0` renamed the project, package, CLI, and MCP server from `ping-claude` to
`ping-expert`, renamed the tools `ask_claude` / `claude_reply` to `ask_expert` /
`expert_reply`, renamed all `PING_CLAUDE_*` environment variables to `PING_EXPERT_*` (with
`PING_CLAUDE_BIN` becoming `PING_EXPERT_CLAUDE_BIN`, and notify scripts receiving
`PING_EXPERT_EVENT` / `PING_EXPERT_MESSAGE`), and moved the default state directory from
`~/.local/state/ping-claude` to `~/.local/state/ping-expert`.

- **Antigravity (`agy`)**: paste the [quick setup](#quick-setup-with-antigravity) prompt
  into `agy`. It installs `ping-expert`, carries over any custom `PING_CLAUDE_*`
  environment variables from your existing `ping-claude` MCP entry, removes the old
  `ping-claude` MCP registration and `permissions.allow` entries, and replaces the old
  `<!-- ping-claude:start -->` block in `~/.gemini/GEMINI.md`.
- **Other MCP clients**: install `ping-expert`, register the `ping-expert` MCP server
  with `PING_EXPERT_*` variables, remove the old `ping-claude` server, and update your
  client's allowed-tool entries and rules file.
- **Notify scripts**: for any client, update any `PING_EXPERT_NOTIFY` script or command
  to read `PING_EXPERT_EVENT` and `PING_EXPERT_MESSAGE` instead of the old names.
- **Sessions and logs**: `ping-expert` starts fresh sessions under
  `~/.local/state/ping-expert`. Because Claude Code keys session transcripts by the
  advisor's working directory path inside the state directory, moving the old folder does
  not preserve Claude's memory. If you want to keep existing sessions, set
  `PING_EXPERT_HOME=~/.local/state/ping-claude`; otherwise `~/.local/state/ping-claude`
  (which holds logs and code excerpts) can be deleted once no client uses `ping-claude`.
- **Old binary**: until every client is switched over, `ping-claude` and `ping-expert`
  use separate state directories and locks. Once all clients use `ping-expert`, uninstall
  the old command (`uv tool uninstall ping-claude`, `pipx uninstall ping-claude`, or
  `rm ~/.local/bin/ping-claude`).

## Connect your worker agent

`ping-expert` is a single-file MCP server that speaks stdio. The manual commands below
assume `ping-expert` is on your `PATH`. [Pi installs it as a package](#quick-setup-with-pi) instead.

**Antigravity CLI (`agy`)**

```bash
agy mcp add --env PING_EXPERT_WAIT=150 ping-expert -- ping-expert
```

Antigravity ends every MCP tool call after 3 minutes, so keep `PING_EXPERT_WAIT` below
180. A call that waits longer comes back as Antigravity's own timeout error, not as the
ticket.

Antigravity asks before each MCP tool call. To approve the review tools once, merge
these entries into `permissions.allow` in `~/.gemini/antigravity-cli/settings.json`.
Headless runs (`agy -p`) need them, because nobody can answer the prompt there.

```json
{ "permissions": { "allow": ["mcp(ping-expert/ask_expert)", "mcp(ping-expert/expert_reply)", "mcp(ping-expert/expert_status)"] } }
```

For automatic pings, add [the sample rules](GEMINI.sample.md) to `~/.gemini/GEMINI.md`.
Omit the subagent block unless you [enable Codex subagents](#subagents). See
[SETUP.md](SETUP.md) for the full permission list and how to preserve existing settings.

**Pi package configuration**

The Pi extension registers `ping-expert` with `exposure: "direct"`, sets `PING_EXPERT_WAIT=150`
and Pi's MCP request `timeout` to `max(60, wait + 30)` (180 s by default, overriding Pi's
60 s default), injects the checkpoint and rewrite rules into the system prompt, clamps
oversized `wait_seconds` calls to `max(0, timeout - 15)`, fills missing or resolves
relative/`~` `workdir` values, and fills `caller_model` automatically from Pi's active
model (so same-family peer skipping works without relying on the model to know its own
name; pass `caller_model: ""` to opt out). Pi shares the same advisor sessions, state
directory (`~/.local/state/ping-expert`), and file locks as Antigravity, Claude Code, and
shell `ping-expert ask` calls on the same repository.

To configure `PING_EXPERT_*` settings persistently for Pi, create
`~/.pi/agent/ping-expert.json` (or `$PI_CODING_AGENT_DIR/ping-expert.json` if set;
user-level only — project files are never read, Python reads the [`repos` map](#choose-the-advisors)
and top-level default advisor settings directly,
strings/numbers/booleans are accepted with booleans mapped to `on`/`off`,
`PING_EXPERT_ADVISORS` also accepts a JSON array of strings, and shell environment
variables override it):

```json
{
  "PING_EXPERT_ADVISORS": [
    "claude:claude-fable-5-2:xhigh",
    "agy:gemini-4-carbon-high",
    "codex:gpt-6.3-astra:max"
  ],
  "PING_EXPERT_SUBAGENTS": "off",
  "PING_EXPERT_WAIT": 150
}
```

If you override `ping-expert` in `~/.pi/agent/mcp.json` instead, Pi replaces the
extension's registration. Python still reads `repos` and top-level default advisor settings
directly. For the other settings,
include `command` and `args` (pointing to `ping_expert.py`), `"exposure": "direct"`, a
`"timeout"` of at least `180` (and larger than `PING_EXPERT_WAIT`, since Pi defaults to
`codemode` and 60 s), and any `env` entries directly in `mcp.json`. If you disable
`ping-expert` (`"enabled": false`) or switch it to `codemode` in `mcp.json`, the extension
omits its system-prompt rules once Pi's tool list reflects the override (after the first
prompt's pre-connect fallback, i.e., from the second prompt in a fresh session).

For shell commands with a Pi-only install, use the bundled script. For example:

```bash
python3 "${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/git/github.com/zihaofeng2001/ping-expert/ping_expert.py" --version
python3 "${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/git/github.com/zihaofeng2001/ping-expert/ping_expert.py" status
```

Shell commands share both the `repos` map and the top-level default advisor panel from
`ping-expert.json` (with shell `PING_EXPERT_*` environment variables taking precedence).
Export `PING_EXPERT_HOME` or `PING_EXPERT_SCOPE` if you customized
them there. To uninstall the Pi package later, run
`pi remove git:github.com/zihaofeng2001/ping-expert` (then `/reload` or start a new Pi
session; your advisor sessions and logs under `~/.local/state/ping-expert` are kept).

**Claude Code** (for example Sonnet workers that ping a Fable advisor)

```bash
claude mcp add ping-expert -- ping-expert
```

**Gemini CLI**

```bash
gemini mcp add ping-expert ping-expert
```

**Codex**

```bash
codex mcp add ping-expert -- ping-expert
```

**No MCP at all**: let the agent run a shell command instead.

```bash
ping-expert ask "Is fetch_with_retry safe to call from async handlers?" \
  --context "I think it is fine as is, because three attempts is plenty."
```

When several agents ask this way, give each its name with `--thread <name>`: it then asks
on its own [branch](#branches). An agent that runs its commands in a sandbox must run
this one outside it, because the command writes to its state directory and starts Claude
Code.

### What has been tested

<details>
<summary>Client versions, tested workflows and limitations</summary>

| Client | Result |
|---|---|
| Antigravity CLI with Gemini 4 Neon | Full workflow with a real Claude Fable advisor. Also waited 130 s on one tool call without a timeout. |
| Pi 1.9.0 with Pi package extension | Loaded with `pi -e .` against fake advisor CLIs: waited 62 s (> Pi's 60 s default MCP timeout) and returned both opinions, auto-injected `caller_model` and skipped the same-family second advisor under `gemini-4-carbon`, and honored an `mcp.json` `enabled: false` override. Also verified `subagent-1.9.0.patch` + `pi-openai-long-context` load cleanly on Pi 1.9.0 with `pi-openai-codex-compat` skipped. |
| Pi 1.10.0 with Part B Codex companion stack (`pi-openai-long-context` 0.8.0 + `pi-openai-codex-compat` 0.0.44 + Ponytail 5.4.0) | `verify-pi-setup.mjs --expect-companion --expect-codex-compat` passed with zero failures. Live headless Astra child (`openai-codex/gpt-6.3-astra:medium`, `--no-session --no-extensions -e ...`) verified `contextWindow: 872000`, outgoing `service_tier: "priority"`, `reasoning.effort: "medium"`, `ponytail` prompt section, active tools `read, grep, find, ls, apply_patch, exec_command, write_stdin` (no `image_gen.imagegen`), real `exec_command` + `apply_patch` execution, valid JSONL stdout, and clean exit. Separate probes confirmed a `read, grep, find, ls` child stayed read-only with no `apply_patch`/`exec_command` leakage, and main sessions kept `subagent` active on both Neon (1M) and Astra (872k) without loading Ponytail. |
| Claude Code 2.1.332 | Tool call works. |
| Pings without asking, Antigravity CLI with Gemini 4 Neon | One run: given a task that deletes files, with no mention of Claude, Neon pinged before it edited anything, changed its plan on the points Claude raised, and reported the exchange in its own words. |
| Gemini CLI, Codex | Not tested yet. The commands above follow each CLI's `mcp add` help. |
| Subagents: Antigravity CLI with Gemini 4 Neon, Codex 0.172.0 with GPT-6.2-Astra | Neon called `run_subagent`, the Astra subagent wrote the file, and Neon checked it. Called directly over MCP, a subagent was also continued by session and was refused a write next to the checkout. |
| Long calls, Antigravity CLI 1.5.20 | A ping that waited 300 s was ended by Antigravity after 3 minutes. |
| A network that drops, Codex 0.172.0, called directly over MCP | The network was cut for 90 s under a running subagent. The waiting call returned 20 s after the subagent noticed and named the loss, returned again when the subagent was back, and the task finished. A subagent that was stopped at the timeout left no command running. |
| Branches, Claude Code 2.1.333 with Claude Haiku, called from a shell | Two named threads asked in the same second. Both answered from what the shared advisor had been told before. One of them then read the other's exchange from its file, and the next ping to the shared advisor named both threads. |
| A second advisor, Antigravity CLI 1.5.22 with Gemini 4 Carbon (High), called from a shell | One ping returned both opinions after 124 s; Claude Haiku had answered after 8 s. Asked to create a file, Carbon reported that `write_file` was refused, and the checkout was unchanged. In separate headless runs with Carbon (Low), the deny rules stopped file writes, commands in and outside the sandbox, and a subagent's write; without them all of these went through. An `unsandboxed(*)` deny rule alone did not stop a command outside the sandbox. |
| Read-only Codex advisor, Codex CLI 0.177.1 with GPT-6.3-Astra (`max`) on macOS, called from a shell | One ping with `PING_EXPERT_SECOND=codex:gpt-6.3-astra:max` returned both Claude and GPT-6.3-Astra (`max`) opinions with `file:line` evidence from an isolated temp directory. In separate macOS probes against `codex exec -s read-only --ignore-user-config --ignore-rules --ephemeral --disable apps --disable plugins --disable hooks -c 'mcp_servers={}'`, both `apply_patch` and shell writes to `/tmp` were blocked, project `AGENTS.md` and `.codex/config.toml` canaries were ignored, and the 355 remote app tools were not loaded. (Linux sandbox behaviour is untested.) |
| Read-only Codex advisor & subagent resume, Codex CLI 0.178.0 with GPT-6.3-Astra on macOS, called from a shell | Standard mode (`low` and `max`) and `PING_EXPERT_CODEX_ROFS=on` (`low`) returned `file:line` answers through Code Mode (`tool_call` `exec`/`wait`) after probing `codex features list` to disable optional Code Mode tools (`view_image`, `image_generation`, `goals`, `sleep_tool`, `browser_use`, `computer_use`). In live probes, `apply_patch` was rejected by `-s read-only`, `collaboration.*` tools were not exposed inside Code Mode `tools.*` (only as direct tools emitting `tool_call`, e.g. `collaborationlist_agents`, which unit tests verify aborts fail-closed), and `codex exec` + `codex exec resume` succeeded cleanly. |
| Swarms, Antigravity CLI 1.5.20 with Gemini 4 Carbon, headless | In four small swarms the coordinator had the MCP tools and no worker had them; the workers did have the rules file. A worker's shell `ask` command failed inside the terminal sandbox and worked outside it. A worker in a `share` workspace and one in the coordinator's checkout reached the same advisor. These runs used version 0.3.0 (before the rename to `ping-expert`): no swarm has been run with branches yet. |

</details>

## What happens when you ping

The main agent calls `ask_expert` with the question, its own position, and pointers to the
files. Each advisor reads the code independently. The main agent reports what it asked,
where the advisors agree or disagree, and what it decided.

The server gives the worker these rules three times: when it connects (the MCP
`instructions`), in the tool description, and again after every answer. Not every client
shows the first two to the model from the start. Antigravity lists only the tool names
and lets the model read a description when it is about to call the tool, so there the
rules reach the model only once it pings. Put the rules in
[GEMINI.sample.md](GEMINI.sample.md) into the worker's rules file (`AGENTS.md`,
`GEMINI.md`, or similar) to have them in place from the first message. Without that,
the worker does not ping on its own. The quick setup does it for you. (In Pi, the package
extension injects these rules into the system prompt automatically, so no rules file edit
is needed.)

Claude (`Read`, `Grep`, `Glob`) and Antigravity (`command(*)` denied) cannot run `git diff`.
`ping-expert` does that for them: every ping carries `git status --short`, a summary of
changed files, and a prioritized `git diff HEAD` of the worker's checkout, up to 80,000
characters by default (`PING_EXPERT_DIFF_LIMIT`). Files pointed at in `paths` (or `--path`
on the CLI) come first, followed by core source/config, tests, docs, and finally generated
files, lockfiles, and assets (respecting `.gitattributes` `linguist-generated`, `generated`,
and `-diff`). Within a tier that exceeds the remaining budget, smaller files are kept whole
before large diffs are truncated cleanly on hunk/line boundaries. When a diff is truncated,
`ping-expert` writes the prioritized full patch (whole chunks up to a 2 MB spill cap; raw
diffs exceeding a 10 MB safety cap fall back to `--stat` summary only) to a temporary `0600`
file readable by each advisor for that turn only and appends exact line ranges and continuation
line numbers so advisors can read missing hunks directly. The worker only has to pass the right
`workdir`, which the tool marks as required. Test output and anything else that is not in the
files still has to go in `context`.

### Opt-in checkpoints (default) and proactive mode

<a id="pings-without-asking"></a>

By default (`PING_EXPERT_PROACTIVE=off`), the worker **never pings experts unprompted** —
whatever the size or risk of the task, if you do not ask for experts it executes directly.
When you do ask, the rules separate two scopes:

- **One question or named point** (for example *"ask an expert about X"* or *"implement X,
  then ping an expert on the diff"*): pings **only at that requested point**.
- **Whole-task expert involvement** (for example *"ping experts for this task"* or
  *"让专家参与这个任务"*): engages experts across the task's key stages without stopping
  to ask again between stages (and ends when that task finishes):

| Stage | When |
|---|---|
| Plan | Before committing to a design or approach. |
| Doubt | Whenever evidence does not settle an approach, a second fix attempt fails, or the worker is about to rely on something unverified. |
| Risk | Before a step that is hard to undo or costly to get wrong: deleting or migrating data, changing a public interface or schema, security, permissions, concurrency, money, or anything that deploys. |
| Done | After verification, before reporting the task finished (with subagents: once on the combined result rather than once per subagent; after fixing Done findings, re-ping only if the design changed). |

The rules live in [GEMINI.sample.md](GEMINI.sample.md) (between the `ping-expert` markers
in `~/.gemini/GEMINI.md`) and in Pi's extension prompt. To switch back to **automatic
proactive checkpoints** without asking on every longer task, set
`PING_EXPERT_PROACTIVE=on` (in your MCP env or `~/.pi/agent/ping-expert.json`; shell env
takes precedence, and `ping-expert status` shows the active setting and source). Existing
`agy` users upgrading from an earlier install keep their previous `~/.gemini/GEMINI.md`
rules until they re-run `SETUP.md`, while Pi users pick up the new `off` default on
package update.

Each ping queries every active peer advisor in parallel and typically takes a minute or
more (as long as the slowest active peer). More stages mean more waiting and more usage
across your configured backends.

### Tools

| Tool | Purpose |
|---|---|
| `ask_expert(question, context?, paths?, workdir, thread?, advisors?, exclude?, caller_model?, wait_seconds?)` | Ask the repository's configured peer advisors in parallel. Blocks until they answer or the wait runs out; then returns a ticket. With `thread`, persistent Claude advisors give you a [branch](#branches). `advisors` selects specific advisor(s) for one ping (short names like `["opus"]` or `["fable:max"]` inherit the repository's configured version and effort; explicit `backend:model` specs allow one-off advisors outside the panel). `exclude` omits named advisor(s) or backends (for example `["astra"]`) while keeping same-family skipping on the rest. `caller_model` skips any configured peer in the same model family. |
| `expert_reply(ticket?, wait_seconds?)` | Keep waiting for an answer. Without a ticket it returns this thread's latest question. |
| `expert_status(workdir, caller_model?)` | Read-only view of the active advisor panel, config source, repository scope, and stored Claude sessions for `workdir` (with optional `caller_model` skip preview). |

A slow answer is never lost. If the wait runs out, or the client gives up on the call,
the advisor keeps working and `expert_reply` collects the result. If the agent session
closes during a question, the server stays until the advisor has finished. If the server
is terminated (`SIGTERM`), it stops the advisor processes too, so no stray process keeps
writing to the session.

<a id="a-second-advisor"></a>
### Parallel peer advisor panel

`ping-expert` queries the [selected advisors](#choose-the-advisors) **in parallel as
equal peers** — there is no primary/second/third hierarchy, none of the advisors is told
any rank or sees another advisor's answer, and their opinions come back in **random
order** on every ping:

- `claude:<model>[:<effort>]` — Claude Code CLI (`claude -p --tools ... --restricted`),
  effort in `low`, `medium`, `high`, `xhigh` (default), or `max`. Persistent per-model
  session and branches.
- `agy:<model>` — Antigravity CLI (`agy --print`), as `agy models` lists it (for example
  `agy:gemini-4-carbon-high`). Stateless, read-only deny rules.
- `codex:<model>[:<effort>]` — Codex CLI (`codex exec -s read-only`), effort in `low`,
  `medium`, `high`, `xhigh` (default), or `max` (for example `codex:gpt-6.3-astra:max`).
  Stateless, read-only sandbox.

All three peers (`claude:claude-fable-5-2:xhigh`, `agy:gemini-4-carbon-high`,
`codex:gpt-6.3-astra:max`) are enabled by default. See
[Default three-expert panel](#default-three-expert-panel) to customize per repository.
For a different global default, set `PING_EXPERT_ADVISORS` instead. It takes precedence
over legacy `PING_EXPERT_MODEL` / `PING_EXPERT_EFFORT` + `PING_EXPERT_SECOND`.

Every ping, from `ask_expert` or from `ping-expert ask`, then does this:

- Every active peer advisor receives the same question, context, paths, and uncommitted
  diff at the same time. None knows any rank or sees another's answer.
- Surviving opinions are shuffled into random order and returned with a peer-panel
  contract telling the worker to treat all advisors with equal standing, group shared
  consensus (naming who agreed), and call out each advisor's distinct points by model name
  with what was adopted or rejected and why.
- If one or more peers fail (or time out under `PING_EXPERT_ADVISOR_TIMEOUT`), the worker
  still gets every surviving opinion plus a uniform note naming each failed peer and the
  reason. The ping fails only when zero peers answer.
- Same-family skipping runs **symmetrically across all peers** (Claude, Antigravity, and
  Codex alike): if `caller_model` matches a configured peer's model family, that peer is
  skipped (for example a `claude-fable-5-2` worker skips Claude Fable 5.2 and asks Carbon +
  GPT-6.3-Astra; a `gemini-4-carbon` worker skips Carbon and asks Fable + GPT-6.3-Astra; a
  `gpt-6.3-astra` worker skips GPT-6.3-Astra and asks Fable + Carbon; `gpt-6.2-astra` does
  not skip `gpt-6.3-astra`). If *all* configured peers match `caller_model`, the ping fails fast
  without spawning any CLI and tells the worker not to retry a proactive checkpoint ping
  (passing `caller_model: ""` or explicit `advisors` opts out when the user explicitly
  asked to ping anyway). In Pi, `caller_model` is filled automatically from the active
  model.
- To ask specific advisor(s) for a single ping, pass `advisors` in `ask_expert` (or
  `--advisors` in `ping-expert ask`). Short names such as `["opus"]`, `["fable:max"]`,
  or `["claude:opus"]` match the repository's configured panel first and inherit its
  pinned version and effort (unless effort is explicitly overridden); pass an explicit
  `backend:model` spec (for example `["claude:sonnet:high"]` or
  `["codex:gpt-6.3-astra:max"]`) for a one-off advisor outside the repository panel.
  Explicitly selected `advisors` bypass same-family skipping. To omit specific advisor(s)
  or backends from the repository's panel while keeping same-family skipping on the rest,
  pass `exclude` (for example `exclude: ["astra"]` on non-code tasks) or `--exclude astra`.
  Known default advisors/backends that are already absent from the repository's panel are
  ignored (unknown typos still error). By default, worker instructions keep Astra focused on
  code-related tasks and omit it via `exclude: ["astra"]` on non-code tasks unless explicitly
  requested; for permanently non-code repositories, `ping-expert set-advisors` removes Astra
  from the repository's default panel (explicit one-off `advisors` selectors remain available
  when requested). (Legacy
  `--model`, `--effort`, `skip_second`, and `--no-second` remain accepted as hidden
  compatibility shims.)

How the three backends compare:

| | Claude (`claude:`) | Antigravity (`agy:`) | Codex (`codex:`) |
|---|---|---|---|
| Run by | Claude Code (`claude -p`) | Antigravity CLI (`agy --print`) | Codex CLI (`codex exec -s read-only`) |
| Read-only | No tool that writes exists in its session (`--restricted`) | Deny rules (`--settings`) block file writes, commands and MCP servers | Read-only sandbox (`-s read-only`, `approval_policy="never"`, `web_search="disabled"`), isolated temp cwd outside the state dir, `--ignore-user-config`, `--ignore-rules`, `--ephemeral`, `--disable apps/plugins/hooks` (plus supported optional features probed via `codex features list` such as `view_image`, `image_generation`, `goals`, `sleep_tool`, `browser_use`, `computer_use`, `multi_agent`), and fail-closed event-stream abort on any non-allowlisted item, `tool_call` (only Code Mode `exec`/`wait` are permitted), or MCP call. Standard mode uses `mcp_servers={}` (allowing only empty built-in `codex` resource-listing calls); `rofs` mode (`PING_EXPERT_CODEX_ROFS`) also disables `shell_tool`, `unified_exec`, and `view_image`, and exposes only the internal read-only `rofs` MCP server (`required=true`) |
| Finds code | Reads and searches inside `workdir` | Reads files by path only (tracked file list attached) | Standard mode: reads and searches via read-only commands (tracked file list attached; reads are not restricted to `workdir`). `rofs` mode: inspects files via read-only `rofs` MCP tools (`read_file`, `list_dir`, `find_files`, `grep_files`) confined to `workdir` plus any turn-scoped diff spill file |
| Memory | One persistent session per repository and model, plus branches | None: every ping starts new | None: every ping starts new (`--ephemeral`) |
| Usage | Your Claude usage | Gemini quota of your Antigravity account | Your Codex usage (`PING_EXPERT_CODEX_FAST=on` uses Codex's fast tier on every ping for faster `max`-effort answers; set `off` to disable) |

Note on Codex advisors and `--ignore-user-config`: ignoring `~/.codex/config.toml` keeps
user MCP servers, hooks, and plugins out of read-only advisor runs, which also means
custom Codex `model_provider` or proxy settings in `config.toml` are not loaded for
Codex advisors.

The Antigravity CLI takes its prompt only as an argument, so `ping-expert` writes the ping
to a file that only you can read, tells the Antigravity advisor to read it, and deletes it
after the run. Denied commands and MCP servers keep the Antigravity advisor from pinging
another advisor in turn; it can still search the web and start Antigravity subagents,
which run under the same deny rules. Every advisor subprocess also receives
`PING_EXPERT_IN_ADVISOR=1`, which makes nested `ping-expert` calls refuse to run. All
advisors' answers are recorded uniformly in `log.jsonl`; only Claude branch answers go
into `cwd/threads/<model>/<thread>.md`.

Note on parsing: colons (`:`) in `PING_EXPERT_ADVISORS` (and `advisors`) separate the
backend prefix, model, and optional effort (`claude:<model>[:<effort>]`, `agy:<model>`,
`codex:<model>[:<effort>]`); duplicate Claude models in one panel are rejected because
Claude sessions are keyed by model.

Without a network none of them answers, because all need it.

A ping takes as long as the slowest active peer (bounded symmetrically by
`PING_EXPERT_ADVISOR_TIMEOUT` if set, else `PING_EXPERT_TIMEOUT`). With
`PING_EXPERT_WAIT=150` expect a ticket now and then; `expert_reply` collects all opinions.

### Branches

One shared session is right for a few worker threads: each of them profits from what the
others asked. It is wrong for many agents that work on one task at the same time, such as
the members of a swarm. Their pings would wait in one line, and each agent's questions
would fill the context of all the others.

Such an agent names itself: `thread` in `ask_expert`, or `--thread` in the shell command.
It then asks on its own branch of the advisor.

- A branch starts as a copy of the shared session (`claude --resume <session>
  --fork-session`), so it knows the code and the plan that the shared advisor knows. If
  nobody has asked the shared advisor yet, the branch starts empty.
- After that it hears only its own thread, and the shared session does not grow with what
  the branches ask.
- Branches answer at the same time. Only the copying waits until the shared advisor is
  at rest.
- Every ping lists what the other branches were asked since the shared advisor's last
  ping, one line per thread, and names the files with the full exchanges. Claude reads
  them when the question touches that thread's work. A ping to the shared advisor gets
  the same list.
- When the shared advisor is asked again, the branches are out of date. A thread's next
  ping then starts a new branch from what the shared advisor knows by now, and Claude is
  pointed to the file with that thread's earlier exchanges.

So an orchestrator pings without a name, before it hands out the work and when the work
is back, and its agents ping with their names in between. The last rule also keeps a name
from carrying over: today's `verifier` does not continue the branch of yesterday's
`verifier` once the shared advisor has been asked in between.

A branch carries the whole shared session, and each of its pings reads it. Run
`ping-expert reset` before a large task if the shared advisor's memory is old.

### Antigravity swarms

In a swarm (`/swarm`), the coordinator has the MCP tools and the workers do not
(Antigravity CLI 1.5.20). The workers do read your rules file, so a rule that only names
`ask_expert` sends them to a tool they do not have. The rules in
[GEMINI.sample.md](GEMINI.sample.md) give workers a shell command instead. Each uses
its own name for `--thread`. For example, a worker named `retry` could run:

```bash
ping-expert ask "Could a retry submit the request twice?" \
  --context "The retry loop does not set an idempotency key." --thread retry
```

Antigravity's terminal sandbox does not let the command write its state directory, so
the worker must run it outside the sandbox. To allow that once, add `"command(ping-expert)"`
to `permissions.allow` in `~/.gemini/antigravity-cli/settings.json`. Every agent can then
run `ping-expert` outside the sandbox without asking you. The quick setup adds the rule.

With the sample rules (default opt-in mode):

- The coordinator pings the shared advisor (on the split before adding workers, and on
  the combined result) **only when you asked to involve experts for the swarm**, and
  explicitly authorizes workers in each worker's `brief`.
- A worker pings on its own branch at Doubt and Risk stages **only when its `brief`
  explicitly authorizes `ping-expert ask`** (zero shell pings otherwise).
- Nobody posts an advisor's answer on the swarm's board.

Workers with a `share` or `branch` workspace work in git worktrees of your repository, so
they reach the same advisor. Two things about their diffs:

- A new workspace starts with the coordinator's uncommitted changes. The diff that goes
  with a worker's ping shows those as well as the worker's own.
- The diff is `git diff HEAD`. Once a worker has committed in its workspace, or once its
  branch is merged into your checkout, the diff no longer shows that work. Claude can
  still read the files, but is not shown what changed.

## Choose the advisors

Run `set-advisors` inside a repository to choose its default panel. Antigravity, Pi,
Claude Code, Codex and the shell share this setting when they run ping-expert 0.9.0+
under the same user on the same machine.

```bash
ping-expert set-advisors claude:opus:high,agy:gemini-4-carbon-high
ping-expert status    # shows the repository, scope, selected panel and source
ping-expert set-advisors claude:sonnet:medium --workdir ~/src/another-repo
ping-expert set-advisors --clear   # remove the current repository's path entry
```

Each `ask_expert`, `ask`, or `expert_status` reads the user config again for its `workdir`,
even in a running MCP server. Subdirectories and linked worktrees share the repository
identity (main checkout path for normal repositories, or the shared git common directory
for bare repositories and `--separate-git-dir` layouts). Outside Git, each directory has
its own setting. Run `set-advisors` on the host that serves the ping when working remotely.

The command updates only a path entry under `repos` in `~/.pi/agent/ping-expert.json`
(or `$PI_CODING_AGENT_DIR/ping-expert.json`). You can also edit this user file by hand.
Each key is a full checkout path (including `~/`) or a scope from `ping-expert status`.
Each value is an array of advisor specs or a comma-separated string.

```json
{
  "PING_EXPERT_ADVISORS": [
    "claude:claude-fable-5-2:xhigh",
    "agy:gemini-4-carbon-high",
    "codex:gpt-6.3-astra:max"
  ],
  "repos": {
    "~/src/app": ["claude:opus:high", "agy:gemini-4-carbon-high"],
    "lib-a1b2c3d4": ["claude:sonnet:medium"]
  }
}
```

Precedence for each call: an exact path in `repos` wins over a scope; both replace the
entire client default panel and keep automatic `caller_model` skipping. If neither
matches, the server uses environment `PING_EXPERT_ADVISORS`, then the shared user file's
top-level `PING_EXPERT_ADVISORS`, then legacy variables (`PING_EXPERT_MODEL` /
`PING_EXPERT_EFFORT` / `PING_EXPERT_SECOND`, merged per key with environment over file),
then the built-in three-expert default (`claude:claude-fable-5-2:xhigh`,
`agy:gemini-4-carbon-high`, `codex:gpt-6.3-astra:max`). An unreadable or malformed user
file, a failed git repository check inside a repository, or an invalid matched panel fails
closed and stops the ping (even when `advisors` is passed).

For a one-off selection, pass `advisors` to `ask_expert` (or `--advisors` to
`ping-expert ask`): short names like `opus`, `fable:max`, or `claude:opus` resolve against
the repository's panel and inherit its version and effort (unless overridden), while an
explicit `backend:model` spec not in the panel runs ad-hoc without changing the saved
setting. To omit advisor(s) from the repository's panel for one ping, pass `exclude` (or
`--exclude`), which keeps automatic same-family skipping on the remaining peers.

To keep the user config elsewhere, set `PING_EXPERT_CONFIG` to the same absolute JSON file
path in each client and the shell. Both `repos` and top-level `PING_EXPERT_ADVISORS`
defaults are read live by Python across Antigravity, Pi, Claude Code, Codex, and shell
commands (with per-client environment variables taking precedence for unmapped repos). The
server never searches the checkout for a configuration file.

A Claude model is any alias or full model name that your Claude Code account can use:
`fable`, `opus`, `sonnet`, `haiku`, or a full name (including a Mythos model if your
account has access). Effort for Claude and Codex advisors is one of `low`, `medium`,
`high`, `xhigh`, and `max`.

Each Claude model keeps its own persistent session and memory per repository. An alias
and the full name it stands for share one session (`fable` and `claude-fable-5-2`). Every
answer states which model (and effort, when applicable) produced it.

## Subagents

This section covers the server's **built-in** `run_subagent` tool, which launches the
Codex CLI (`codex exec`). It does not describe [Pi's local `subagent` tool](#quick-setup-with-pi).
For example, Gemini 4 Neon can delegate a change to GPT-6.3-Astra (`medium`), then ask
Claude Fable 5.2 (`xhigh`), Gemini 4 Carbon (High), and a separate, read-only
GPT-6.3-Astra (`max`) to review it.

The server leaves these tools off by default. The [agy quick setup](#quick-setup-with-antigravity)
enables them when Codex is installed unless explicitly disabled. To enable them manually:

```bash
agy mcp add --env PING_EXPERT_WAIT=150 --env PING_EXPERT_SUBAGENTS=on ping-expert -- ping-expert
```

For headless runs, also allow `mcp(ping-expert/run_subagent)` and
`mcp(ping-expert/subagent_reply)`. Then say what you want delegated:

> Give the parser, the CLI flags and the tests to three subagents. Check their work,
> then ping an expert on the result.

Say "subagents" outright. A worker that is not told to delegate often writes the code
itself or uses the subagents its own CLI comes with. To make it the habit, put the
subagent rules of [GEMINI.sample.md](GEMINI.sample.md) into the worker's rules file. (In
Pi **without Part B**, setting `PING_EXPERT_SUBAGENTS` to `on` or `true` in
`ping-expert.json` enables the tools and adds the subagent rules to the system prompt.)

| Tool | Purpose |
|---|---|
| `run_subagent(task, workdir, session?, model?, effort?, wait_seconds?)` | Start a subagent on a task, or continue an earlier one with `session`. Blocks until the report arrives or the wait runs out; then it returns a ticket. |
| `subagent_reply(ticket?, wait_seconds?)` | Keep waiting for a report. Without a ticket it returns this thread's latest subagent. |

| | Expert review | Built-in coding subagents |
|---|---|---|
| Default model(s) | Claude Fable 5.2 (`xhigh`), Gemini 4 Carbon (High), GPT-6.3-Astra (`max`) | GPT-6.3-Astra (`medium`) |
| Run by | Claude Code, Antigravity or Codex CLI | Codex CLI |
| Can write | No | Yes, in the worker's checkout |
| How many | All active peers in parallel; concurrent pings to the same Claude model take turns (or branch) | As many as the worker starts; they run side by side |
| Memory | Shared per repository and model for Claude; none for other backends | One session per subagent; pass `session` to continue it |

What holds, and how firmly:

| Rule | How it is enforced |
|---|---|
| A subagent writes only in the worker's checkout | Hard. Codex always starts with its `workspace-write` sandbox and with `workdir` as its directory; `ping-expert` never passes a flag that turns the sandbox off. The sandbox also lets it write to the system's temporary directories. |
| The worker checks the work before it relies on it | Soft. Every report is followed by the instruction to look at the diff and run the tests. |
| Subagents stay out of each other's way | Not enforced. Two subagents in one checkout can overwrite each other's edits, and their builds and test runs can collide even when their files differ. The worker is told to give them separate files, and separate worktrees when they build or test. |
| A subagent starts no subagents of its own | Hard for the usual case. If Codex has `ping-expert` among its own MCP servers, the copy inside a subagent gets `PING_EXPERT_SUBAGENTS=off`. An `on` written into Codex's own MCP configuration would override that, so do not put one there. |
| A subagent does not commit or push | Soft. It is told so in its prompt. |
| A stopped subagent leaves no command running | Hard on macOS and Linux. When a subagent is stopped, by `PING_EXPERT_TIMEOUT` or because the server is terminated, every process it started is stopped with it. A process that it detached on purpose, such as a daemon, is not found. |

A subagent is your normal Codex: your `~/.codex/config.toml`, your `AGENTS.md` and the
MCP servers of Codex all apply. `ping-expert` sets four things over that: the model
(GPT-6.3-Astra), the effort (`medium`), the sandbox, and Codex's fast mode. Fast mode is
on by default: answers come quicker and each one uses more of your Codex usage. Turn it
off with `PING_EXPERT_SUBAGENT_FAST=off`. A model that has no fast mode ignores the
setting. A run that takes longer than `PING_EXPERT_TIMEOUT` is
stopped; the error names the session, so the worker can continue it.

If your agent has no MCP, it does not need `ping-expert` for this: it can run
`codex exec -m gpt-6.3-astra -s workspace-write "<task>"` in a shell.

### While a subagent runs, and when the network drops

`ping-expert` reads the events of a subagent while it works, so the worker that waits is
not left guessing:

- Each "still working" reply names the subagent's latest step and how long ago it was,
  for example ``running `make test` `` 240 s ago. A command that hangs shows up here.
- Codex waits and reconnects by itself when the network drops. When a subagent has had no
  network for `PING_EXPERT_OFFLINE_AFTER` seconds (20 unless you change it), the waiting
  call returns at once and says so. The worker is told to tell you, to keep waiting, and
  not to start a second subagent for the task. A shorter drop is not reported.
- When the subagent works again, the waiting call returns once more and says that the
  network is back.
- Every error of a subagent that had started names its session, so the worker can
  continue it when the network is back. An error that looks like a lost connection says so.

A ping needs no such watch: Claude Code retries by itself for about three minutes and
then returns an error, and `ping-expert` adds that the network looks lost.

To hear of it yourself, also when no agent is waiting, set `PING_EXPERT_NOTIFY` to a
command. `ping-expert` runs it in a shell when a subagent loses the network, when it is
back, and when a ping or a subagent could not finish. The command finds the kind of event
(`offline`, `online` or `failed`) in `PING_EXPERT_EVENT` and one sentence for a person in
`PING_EXPERT_MESSAGE`. A script is the easiest value to pass, for example on macOS:

```bash
#!/bin/sh
osascript -e 'display notification (system attribute "PING_EXPERT_MESSAGE") with title "ping-expert"'
```

On Linux, `notify-send ping-expert "$PING_EXPERT_MESSAGE"` does the same.

The subagent's sandbox has no network access unless your Codex configuration turns it on
(`network_access` under `[sandbox_workspace_write]`). So what a subagent can lose is its
connection to its model; commands such as `ssh` do not get out in the first place.

## Configuration

The [repository advisor map](#choose-the-advisors) is shared across clients. Configure
server defaults with environment variables. Pi also accepts them in
`~/.pi/agent/ping-expert.json` (shell environment variables take precedence).

| Variable | Default | Meaning |
|---|---|---|
| `PING_EXPERT_CONFIG` | `$PI_CODING_AGENT_DIR/ping-expert.json` or `~/.pi/agent/ping-expert.json` | Absolute user file path for the shared `repos` map and default advisor settings (and Pi's other `PING_EXPERT_*` settings). A leading `~/` expands to your home directory. |
| `PING_EXPERT_ADVISORS` | `claude:claude-fable-5-2:xhigh,agy:gemini-4-carbon-high,codex:gpt-6.3-astra:max` | Fallback [peer advisor panel](#parallel-peer-advisor-panel) for unmapped repositories. Accepts comma-separated specs or a JSON array in Pi's `ping-expert.json`. |
| `PING_EXPERT_CODEX_FAST` | `on` | Codex's fast mode (`service_tier="fast"`) for read-only Codex advisors: faster answers, more Codex usage on every ping. `off` disables it. |
| `PING_EXPERT_CODEX_ROFS` | `auto` | Read-only filesystem (`rofs`) MCP backend for Codex advisors (`auto`, `on`, or `off`). In `auto`, Linux hosts run a cached `codex sandbox` probe and automatically fall back to bwrap-free `rofs` mode when `bwrap` is blocked (e.g., Ubuntu 24.04 with `kernel.apparmor_restrict_unprivileged_userns = 1`). In `rofs` mode, `rofs` file tools are confined to `workdir` plus any turn-scoped diff spill file, and `shell_tool`, `unified_exec`, and `view_image` are disabled alongside `-s read-only` and fail-closed event-stream abort. Non-Linux hosts stay in standard mode under `auto`; `on` forces `rofs` mode on any OS, and `off` forces standard mode. Note: applies to read-only Codex advisors only (`run_subagent` still uses Codex's `workspace-write` sandbox). |
| `PING_EXPERT_ADVISOR_TIMEOUT` | `0` (inherit `PING_EXPERT_TIMEOUT`) | Optional symmetric per-advisor deadline in seconds applied equally to every peer advisor (Claude, Antigravity, Codex), keeping `PING_EXPERT_TIMEOUT` long for subagents. `0` inherits `PING_EXPERT_TIMEOUT`. |
| `PING_EXPERT_TOOLS` | `Read,Grep,Glob` | Claude advisor tools. Only `Read`, `Grep`, `Glob`, `WebSearch` and `WebFetch` are accepted. The two web tools cannot change files, but a prompt injection in your code could use them to send code out in a URL. |
| `PING_EXPERT_MODEL` / `PING_EXPERT_EFFORT` / `PING_EXPERT_SECOND` | legacy fallback | Used only when `PING_EXPERT_ADVISORS` is unset; setting any of them switches unmapped repositories from the three-expert default to legacy `claude:<model>:<effort>` (+ optional `PING_EXPERT_SECOND`) mode for backwards compatibility with `0.7.0` configs. |
| `PING_EXPERT_AGY_BIN` | `agy` | Path of the Antigravity CLI, for `agy:` advisors. |
| `PING_EXPERT_PROACTIVE` | `off` | `off` (default) never pings unprompted: one question or named point pings once, while asking to involve experts for a task engages Plan/Doubt/Risk/Done stages. `on` restores automatic unprompted checkpoints on longer tasks. Resolved from process env first, then `~/.pi/agent/ping-expert.json`, then `off`. |
| `PING_EXPERT_WAIT` | `50` (`150` in Pi) | Seconds a tool call blocks before it returns a ticket. Raise it if your client allows long tool calls, and keep it below the client's own limit. |
| `PING_EXPERT_DIFF_LIMIT` | `80000` | Maximum characters of uncommitted `git status`, stat summary, and prioritized `git diff HEAD` attached inline to one ping (positive integer). When a diff exceeds this limit, a temporary full-diff spill file (whole chunks up to 2 MB; raw diffs over 10 MB fall back to `--stat` only) with line ranges is provided to each advisor for that turn. |
| `PING_EXPERT_TIMEOUT` | `1800` | Seconds before one advisor call or one subagent run is abandoned. `0` means no limit. |
| `PING_EXPERT_SCOPE` | per repository, or per directory outside git | Override the session scope and scope lookup key. Path entries still take precedence. Sharing one scope also shares Claude memory for each model. |
| `PING_EXPERT_THREAD` | random | Label for this worker thread in the advisor's view. A label alone starts no [branch](#branches). |
| `PING_EXPERT_HOME` | `~/.local/state/ping-expert` | Where sessions and logs are kept. Set to `~/.local/state/ping-claude` to keep sessions from an older `ping-claude` install. |
| `PING_EXPERT_CLAUDE_BIN` | `claude` | Path of the Claude Code CLI. |
| `PING_EXPERT_SUBAGENTS` | `off` | `on` adds the two subagent tools. |
| `PING_EXPERT_SUBAGENT_MODEL` | `gpt-6.3-astra` | Default subagent model: any model your Codex account can use. |
| `PING_EXPERT_SUBAGENT_EFFORT` | `medium` | Default subagent effort: `low`, `medium`, `high`, `xhigh`, `max` or `ultra`. |
| `PING_EXPERT_SUBAGENT_FAST` | `on` | Codex's fast mode for subagents: quicker, and more usage per answer. `off` leaves the speed to your Codex configuration. |
| `PING_EXPERT_CODEX_BIN` | `codex` | Path of the Codex CLI. |
| `PING_EXPERT_OFFLINE_AFTER` | `20` | Seconds a subagent may be without network before the worker is told. A shorter drop heals by itself. |
| `PING_EXPERT_NOTIFY` | not set | A shell command that tells you when a subagent loses the network, when it is back, and when a ping or a subagent could not finish. It gets `PING_EXPERT_EVENT` and `PING_EXPERT_MESSAGE`. |
| `PING_EXPERT_CHECK_DRIFT` | `on` | Pi extension only: checks at interactive session start whether managed Part B companion files drifted from the installed package. Set `off` to disable. |

## State and logs

```bash
ping-expert status   # defaults, advisor sessions and branches for the repository you are in
ping-expert reset    # forget those sessions and branches; the next ping starts a new one
ping-expert reset --model opus   # forget only one model's session and its branches
```

One session collects every ping that names no thread, so it grows. Claude Code compacts
it when it gets too long; reset it when the advisor's memory is no longer useful.

Each repository has a directory under `PING_EXPERT_HOME` with its session ids, one per
model and one per branch, and `log.jsonl`, which records every question and answer. Its
folder `cwd/threads/<model>` has one file per named thread, with that thread's questions and
answers for the other sessions of the advisor to read; each answer names the model that
gave it, and a reset removes the files of the branches it forgets. These two are the only places
where the advisors' raw output is kept. The directory is readable by your user only.

## How it works

Each agent session starts its own `ping-expert` process. A ping does this:

1. Compute the checkout path and scope from `workdir` and `git rev-parse --git-common-dir`.
   Resolve the [repository's panel](#choose-the-advisors) and skip peers in the same
   model family as `caller_model` unless explicit `advisors` were passed.
2. Run `git status --short` and a single prioritized `git diff HEAD` (capped at
   `PING_EXPERT_DIFF_LIMIT`, with a temporary per-invocation full-diff file when truncated)
   once for the checkout and launch every active peer advisor concurrently in parallel
   threads (with `PING_EXPERT_IN_ADVISOR=1` and `PING_EXPERT_SUBAGENTS=off` to prevent
   recursion).
3. Each peer runs under its backend's read-only guardrails:
   - `claude:` acquires its per-model (or per-model/per-thread branch) file lock under a
     shared repo lock and runs `claude -p --resume <session>` from a neutral directory
     with `--restricted --disable-slash-commands --add-dir <workdir>` (forking the shared
     session on a branch's first ping).
   - `agy:` runs `agy --print` from a neutral directory with `--settings` deny rules for
     writes, commands, and MCP servers.
   - `codex:` runs `codex exec -s read-only` from an isolated temp directory outside the
     state dir with `--ignore-user-config --ignore-rules --ephemeral --disable apps/plugins/hooks`
     (plus supported optional feature flags discovered via `codex features list`, such as
     `view_image`, `image_generation`, `goals`, `sleep_tool`, `browser_use`, `computer_use`,
     and `multi_agent`; if that probe fails it is not cached and Code Mode `tool_call` fails
     closed), `web_search="disabled"`, and a fail-closed event-stream item/`tool_call`/MCP
     allowlist (only Code Mode `exec`/`wait` `tool_call` items are permitted when the feature
     probe succeeds). Standard mode
     uses `mcp_servers={}` (permitting only empty built-in `codex` resource-listing probes);
     when `PING_EXPERT_CODEX_ROFS` is active, it also disables `shell_tool`, `unified_exec`,
     and `view_image`, attaches the internal read-only `rofs` MCP server (`required=true`),
     and aborts on any `command_execution`, `file_change`, or unauthorized MCP call.
4. Shuffle surviving opinions into random order (recording `order_seed` in `log.jsonl`)
   and return them with the equal-standing overrule-and-rewrite contract, plus uniform
   notes for any failed or skipped peers.

If a stored Claude session no longer exists, the next ping starts a new one.

## Development

```bash
python3 -m unittest discover -s tests -v
node --test tests/test_pi_extension.ts
```

The tests run the real server process against fake Claude, Codex, and Antigravity CLIs,
so they need no network and no account.

## Inspiration

[Expert reviews](https://x.com/jon_barron/status/2126793821606629749) · [Coding subagents](https://x.com/wenhaocha1/status/2124906658317152408)

## License

MIT
