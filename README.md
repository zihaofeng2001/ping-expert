# ping-expert

A parallel panel of read-only expert advisors (Claude, Antigravity/Gemini, and/or read-only
Codex) that any coding agent can ping for independent opinions, plus optional Codex
subagents that the agent can hand coding tasks to.

Inspired by https://x.com/jon_barron/status/2126793821606629749

Subagents inspired by https://x.com/wenhaocha1/status/2124906658317152408

The workflow: many worker agents (Gemini, Codex, Claude, or anything else) write the code.
A panel of independent read-only advisors sits beside them — any mix of Claude Code
sessions (persistent per repository and model), Antigravity models (such as Gemini Carbon),
and read-only Codex models (such as GPT-6.3-Astra at `max` effort). Every advisor in the
panel is an equal peer queried in parallel: none knows any rank or sees another's answer,
and their opinions come back in random order. They cannot write code, and you never read
their raw output. When you want an expert take in a worker thread, you tell the worker to
ping an expert. On a longer task the worker also pings on its own, at a few checkpoints.
The worker is free to overrule any advisor, and it must rewrite their takes in its own
words before it shows you anything.

`ping-expert` is the piece that connects the two sides: a single-file MCP server with
no dependencies. A ping is one tool call, so the worker asks, waits, and gets the
answers inside the same turn. Nothing is passed through shared files.

The same server can also give a worker [subagents](#subagents): a separate coding model
that the worker hands tasks to. That part is optional and off by default.

![How ping-expert works: you talk to the workers. Each worker reaches the ping-expert MCP server. ask_expert queries a parallel panel of read-only peer advisors (Claude, Antigravity, Codex) and returns their opinions in random order. The optional run_subagent starts Codex subagents, which write your code inside a sandbox.](docs/ping-expert-flow.png)

## What you get

| Rule | How it is enforced |
|---|---|
| Advisors cannot write code | Hard for what they can change. Claude advisors start with `--tools "Read,Grep,Glob" --restricted` (no edit/shell tool exists, no user settings/hooks/plugins/skills, and file reads stay inside `workdir` and Claude's own neutral `cwd`). Antigravity advisors run with `--settings` deny rules for writing files, running commands and calling MCP servers. Codex advisors run with `-s read-only`, `approval_policy="never"`, `web_search="disabled"`, `--ignore-user-config`, `--ignore-rules`, `--ephemeral`, `--disable apps/plugins/hooks`, `mcp_servers={}`, an isolated temp cwd outside the state dir, and event-stream abort on any non-allowlisted item or MCP call (only empty built-in `codex` resource-listing calls are permitted under `mcp_servers={}`; note: unlike Claude's `--restricted`, Codex read-only commands are not restricted to reads inside `workdir`). |
| [Default advisors per repository](#choose-the-advisors) | Every client uses the repository of the requested `workdir`. Set a panel once with `ping-expert set-advisors` and all linked worktrees share it. |
| Parallel peer panel with no rank or ordering bias | Every active advisor receives the same question in parallel. Each sees only its own answer. Opinions come back in random order, and `caller_model` skips peers in the same model family across all backends. |
| Persistent Claude memory per repository and model | Hard. Each Claude model in the panel keeps one Claude Code session per repository (worktrees share it; per-model file locks let different Claude models answer in parallel). A worker that names its thread asks on a [branch](#branches) of that session instead. Antigravity and Codex advisors are stateless. |
| The worker pings on its own at checkpoints | Soft. The checkpoints are in the server's MCP instructions, in the tool description, and in the rules file (or, in Pi, the extension's system prompt). The worker model decides when one applies; nothing forces it. |
| You never read the advisors' raw output | By design. Advisors have no interface. Their answers go to the worker and to a local log file. |
| The advisors see the uncommitted work | Hard. `ping-expert` runs `git status` and `git diff HEAD` in the worker's checkout once per ping (prioritizing pointed `paths`, source, tests, docs, then generated/asset files, up to `PING_EXPERT_DIFF_LIMIT`, with a temporary full-diff file and line index when truncated) and attaches the result to every peer, so it does not depend on the worker. |
| The worker may overrule any advisor and must rewrite their takes with per-advisor attribution; when it overrules, it must name the risk raised and say why it does not hold | Soft. This is an instruction in the server's MCP instructions, in the tool description and after every answer (grouping shared consensus and calling out each advisor's distinct points by model name). The worker model follows it; nothing forces it. |

## Requirements

- Python 3.9 or newer. Only the standard library is used.
- The [Claude Code](https://code.claude.com/docs) CLI, installed and signed in on the same
  machine (`claude` on your `PATH`). It must know the `--restricted` flag; 2.1.332 is the
  version tested. Each ping uses your Claude usage.
- For subagents or read-only Codex advisors: the [Codex](https://github.com/openai/codex)
  CLI, installed and signed in (`codex` on your `PATH`). 0.172.0 was tested for subagents
  and 0.177.1 for read-only Codex advisors.
- For Antigravity peers (`agy:`): the Antigravity CLI, installed and signed in
  (`agy` on your `PATH`). 1.5.22 is the version tested.
- For the Pi package extension only: Pi with built-in MCP support (`pi` on your `PATH`;
  1.9.0 is the version tested) and `python3` on your `PATH`.
- macOS or Linux. Windows is untested; it has no `flock`, so only pings from the same
  agent session are serialized there.

## Quick setup with Antigravity

Paste this into `agy`. It installs the command, registers the MCP server (with
subagents on if Codex is installed), allows the tools, and adds the rules to your
`~/.gemini/GEMINI.md`:

```text
Set up ping-expert on this machine. Run
curl -fsSL https://raw.githubusercontent.com/zihaofeng2001/ping-expert/main/SETUP.md
and follow the steps it prints, in order. When you are done, tell me what you installed
and which files you changed.
```

The steps are in [SETUP.md](SETUP.md) and the rules in
[GEMINI.sample.md](GEMINI.sample.md); read them first if you want to know what the agent
will do. `agy` asks you to approve the steps that change its own configuration under
`~/.gemini`; in a headless run (`agy -p`) nobody can approve them, so use an interactive
session. Start a new `agy` session afterwards. The [Install](#install) and
[Connect your worker agent](#connect-your-worker-agent) sections below do the same by
hand.

## Quick setup with Pi

If you only want `ping-expert` in Pi, one command is enough (see
[Pi](#connect-your-worker-agent) below):

```bash
pi install git:github.com/zihaofeng2001/ping-expert
```

If you want a fresh Pi machine set up with `ping-expert` **plus** the optional companion
stack — third-party Claude OAuth (`@gotgenes/pi-anthropic-auth`), `@dietrichgebert/ponytail`
scoped exclusively to Astra workers (filtered out of main sessions and Claude subagents),
and unsandboxed Pi-local `subagent` workers (`codex`, `fable`, and opt-in `mythos`, with
`PING_EXPERT_SUBAGENTS` kept off to avoid tool conflicts) — paste this into `pi`:

```text
Set up ping-expert and the full Pi companion stack on this machine. Run
curl -fsSL https://raw.githubusercontent.com/zihaofeng2001/ping-expert/main/SETUP_PI.md
and follow the steps it prints, in order (Part A, Part B, and Part C). When you are done,
tell me what you installed, which files you changed, and any `pi auth login` commands I
still need to run.
```

Add *"Include a peer advisor panel (`claude:claude-fable-5-2:xhigh`,
`agy:gemini-4-carbon-high`, `codex:gpt-6.3-astra:max`)"* or *"Include Claude Mythos
(`claude-mythos-5-2`)"* to that prompt if you want those opt-in pieces too. Read
[SETUP_PI.md](SETUP_PI.md) and [`docs/pi-setup/`](docs/pi-setup/) first if you want to
review what the agent will install and change. Start a new `pi` session afterwards.

## Install

Using Pi? You can install this repository directly as a Pi package instead of installing
the CLI separately — see [Pi](#connect-your-worker-agent) below (`pi install
git:github.com/zihaofeng2001/ping-expert`).

Otherwise, pick one of the three.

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

## Update

> [!IMPORTANT]
> Run the command for the way you installed it, then start a new agent session. A
> session that is already open keeps the old version until it ends.
>
> Upgrading from `ping-claude` (`0.5.0` or earlier)? See
> [Migrating from `ping-claude`](#migrating-from-ping-claude-050-or-earlier) below — old
> `ping-claude` update commands will not update an existing `ping-claude` registration.

Installed with `uv`:

```bash
uv tool install --force git+https://github.com/zihaofeng2001/ping-expert
```

Installed with `pipx`:

```bash
pipx install --force git+https://github.com/zihaofeng2001/ping-expert
```

Installed as a single file: run the `curl` command from [Install](#install) again.

Installed as a Pi package: run `pi update --extensions` (or `pi update
git:github.com/zihaofeng2001/ping-expert` for this package only), then `/reload` or start
a new Pi session. If you also installed the optional Part B companion stack from
[SETUP_PI.md](SETUP_PI.md), `pi/extension.ts` checks at session start whether your local
`extensions/subagent/`, `agents/*.md`, or `models.json` templates drifted and prints the
`sync-pi-setup.mjs --upgrade-only --apply` command to update them without overwriting customizations.

Check the result with `ping-expert --version` (or, for a Pi-only install, `python3
~/.pi/agent/git/github.com/zihaofeng2001/ping-expert/ping_expert.py --version`). For
updates within `ping-expert`, your advisor sessions and logs are kept.

For CLI installs (`uv`, `pipx`, or single file), the command above updates the program
only; the MCP registration, the allowed tools and the rules in your rules file stay as
they were. (For Pi, updating the package updates both `ping_expert.py` and the extension,
including its MCP registration and system-prompt rules.) When a release adds or renames a
tool, a setting or rules, paste the [quick setup](#quick-setup-with-antigravity) prompt
into `agy` again: it can be run any number of times. It replaces the rules between the
`ping-expert` markers in `~/.gemini/GEMINI.md`, so keep rules of your own outside those
markers. If you configured your client by hand, update your client's allowed-tool entries
(for Antigravity, `permissions.allow` below) and any rules file of your own.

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

`ping-expert` speaks MCP over stdio, so every MCP client can start it. The commands
below assume `ping-expert` is on your `PATH`.

**Antigravity CLI (`agy`)**

```bash
agy mcp add --env PING_EXPERT_WAIT=150 ping-expert -- ping-expert
```

Antigravity ends every MCP tool call after 3 minutes, so keep `PING_EXPERT_WAIT` below
180. A call that waits longer comes back as Antigravity's own timeout error, not as the
ticket.

Antigravity asks before each MCP tool call. To approve the two tools once, add this to
`~/.gemini/antigravity-cli/settings.json`. Headless runs (`agy -p`) need it, because
nobody can answer the prompt there.

```json
{ "permissions": { "allow": ["mcp(ping-expert/ask_expert)", "mcp(ping-expert/expert_reply)"] } }
```

**Pi**

Install this repository directly as a Pi package (no separate `uv` or `pipx` install
needed; Pi runs the bundled `ping_expert.py` with `python3`):

```bash
pi install git:github.com/zihaofeng2001/ping-expert
```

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
user-level only — project files are never read, Python handles the [`repos` map](#choose-the-advisors) separately,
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
  "PING_EXPERT_SUBAGENTS": "on",
  "PING_EXPERT_WAIT": 150
}
```

If you override `ping-expert` in `~/.pi/agent/mcp.json` instead, Pi replaces the
extension's registration. Python still reads `repos` directly. For the other settings,
include `command` and `args` (pointing to `ping_expert.py`), `"exposure": "direct"`, a
`"timeout"` of at least `180` (and larger than `PING_EXPERT_WAIT`, since Pi defaults to
`codemode` and 60 s), and any `env` entries directly in `mcp.json`. If you disable
`ping-expert` (`"enabled": false`) or switch it to `codemode` in `mcp.json`, the extension
omits its system-prompt rules once Pi's tool list reflects the override (after the first
prompt's pre-connect fallback, i.e., from the second prompt in a fresh session).

For `status` or `reset` when `ping-expert` is only installed as a Pi package, run
`python3 ~/.pi/agent/git/github.com/zihaofeng2001/ping-expert/ping_expert.py status`.
Shell commands share both the `repos` map and the top-level default advisor panel from
`ping-expert.json` (with shell `PING_EXPERT_*` environment variables taking precedence).
Export `PING_EXPERT_HOME` or `PING_EXPERT_SCOPE` if you customized
them there. To uninstall the Pi package later, run
`pi remove git:github.com/zihaofeng2001/ping-expert` (then `/reload` or start a new Pi
session; your advisor sessions and logs under `~/.local/state/ping-expert` are kept).

For a full from-scratch Pi setup (including optional Claude OAuth, Ponytail scoped only
to Astra subagents, and Pi-local `codex`/`fable`/`mythos` subagents — which leave
`PING_EXPERT_SUBAGENTS` off so Pi's `subagent` tool does not conflict with
`ping-expert`'s built-in subagent rules), see [SETUP_PI.md](SETUP_PI.md).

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

| Client | Result |
|---|---|
| Antigravity CLI with Gemini 4 Neon | Full workflow with a real Claude Fable advisor. Also waited 130 s on one tool call without a timeout. |
| Pi 1.9.0 with Pi package extension | Loaded with `pi -e .` against fake advisor CLIs: waited 62 s (> Pi's 60 s default MCP timeout) and returned both opinions, auto-injected `caller_model` and skipped the same-family second advisor under `gemini-4-carbon`, and honored an `mcp.json` `enabled: false` override. |
| Claude Code 2.1.332 | Tool call works. |
| Pings without asking, Antigravity CLI with Gemini 4 Neon | One run: given a task that deletes files, with no mention of Claude, Neon pinged before it edited anything, changed its plan on the points Claude raised, and reported the exchange in its own words. |
| Gemini CLI, Codex | Not tested yet. The commands above follow each CLI's `mcp add` help. |
| Subagents: Antigravity CLI with Gemini 4 Neon, Codex 0.172.0 with GPT-6.2-Astra | Neon called `run_subagent`, the Astra subagent wrote the file, and Neon checked it. Called directly over MCP, a subagent was also continued by session and was refused a write next to the checkout. |
| Long calls, Antigravity CLI 1.5.20 | A ping that waited 300 s was ended by Antigravity after 3 minutes. |
| A network that drops, Codex 0.172.0, called directly over MCP | The network was cut for 90 s under a running subagent. The waiting call returned 20 s after the subagent noticed and named the loss, returned again when the subagent was back, and the task finished. A subagent that was stopped at the timeout left no command running. |
| Branches, Claude Code 2.1.333 with Claude Haiku, called from a shell | Two named threads asked in the same second. Both answered from what the shared advisor had been told before. One of them then read the other's exchange from its file, and the next ping to the shared advisor named both threads. |
| A second advisor, Antigravity CLI 1.5.22 with Gemini 4 Carbon (High), called from a shell | One ping returned both opinions after 124 s; Claude Haiku had answered after 8 s. Asked to create a file, Carbon reported that `write_file` was refused, and the checkout was unchanged. In separate headless runs with Carbon (Low), the deny rules stopped file writes, commands in and outside the sandbox, and a subagent's write; without them all of these went through. An `unsandboxed(*)` deny rule alone did not stop a command outside the sandbox. |
| Read-only Codex advisor, Codex CLI 0.177.1 with GPT-6.3-Astra (`max`) on macOS, called from a shell | One ping with `PING_EXPERT_SECOND=codex:gpt-6.3-astra:max` returned both Claude and GPT-6.3-Astra (`max`) opinions with `file:line` evidence from an isolated temp directory. In separate macOS probes against `codex exec -s read-only --ignore-user-config --ignore-rules --ephemeral --disable apps --disable plugins --disable hooks -c 'mcp_servers={}'`, both `apply_patch` and shell writes to `/tmp` were blocked, project `AGENTS.md` and `.codex/config.toml` canaries were ignored, and the 355 remote app tools were not loaded. (Linux sandbox behaviour is untested.) |
| Swarms, Antigravity CLI 1.5.20 with Gemini 4 Carbon, headless | In four small swarms the coordinator had the MCP tools and no worker had them; the workers did have the rules file. A worker's shell `ask` command failed inside the terminal sandbox and worked outside it. A worker in a `share` workspace and one in the coordinator's checkout reached the same advisor. These runs used version 0.3.0 (before the rename to `ping-expert`): no swarm has been run with branches yet. |

## Use it

In any worker thread, say what you want checked:

> Ping an expert for a second opinion on the retry change, then tell me your conclusion.

The worker calls `ask_expert` with the question, its own position, and pointers to the
files. The advisor reads the code itself and answers the worker. The worker then reports
to you in its own words: what it asked, where it agrees or disagrees, and what it decided.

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

### Pings without asking

On a longer task the worker does not wait for you. It is told to ping on its own at four
checkpoints:

| Checkpoint | When |
|---|---|
| Plan | Before it commits to a plan or design that spans several files or is hard to change later. |
| Doubt | When it is choosing between approaches and the evidence does not settle it, when a second attempt at the same failure has not fixed it, or when it is about to rely on something about the code that it could not verify. |
| Risk | Before a step that is hard to undo or costly to get wrong: deleting or migrating data, changing a public interface or schema, security, permissions, concurrency, money, or anything that deploys. |
| Done | Before it reports a task as done that took many steps or changed several files. With subagents: once, on the combined result. |

It is also told what not to do: no ping for small, mechanical or easily reverted
changes, all open questions in one ping, and no stopping to ask you first. In its report
it says that it pinged, what the advisor raised, and what it did about it.

The list is yours to change. It is in your rules file, between the `ping-expert`
markers; edit it there to say what counts as important in your work, for example
"before any change under `billing/`". To go back to pings only when you ask, set
`PING_EXPERT_PROACTIVE=off` and delete the checkpoint rules from your rules file. (In Pi,
setting `PING_EXPERT_PROACTIVE` to `off` or `false` in `ping-expert.json` automatically
omits the checkpoint rules from the system prompt.)

Each ping queries every active peer advisor in parallel and typically takes a minute or
more (as long as the slowest active peer). More checkpoints mean more waiting and more
usage across your configured backends.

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

For example, to query Claude Fable, Gemini 4 Carbon (High), and GPT-6.3-Astra (`max`) as
three equal peers in parallel:

```bash
agy mcp add --env PING_EXPERT_WAIT=150 \
  --env PING_EXPERT_ADVISORS=claude:claude-fable-5-2:xhigh,agy:gemini-4-carbon-high,codex:gpt-6.3-astra:max \
  ping-expert -- ping-expert
```

(Legacy `PING_EXPERT_MODEL` / `PING_EXPERT_EFFORT` + `PING_EXPERT_SECOND` still work when
`PING_EXPERT_ADVISORS` is unset; if `PING_EXPERT_ADVISORS` is set, it takes precedence.)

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
  skipped (for example a `claude-fable-5-2` worker skips Claude Fable and asks Carbon +
  Astra; a `gemini-4-carbon` worker skips Carbon and asks Fable + Astra; a `gpt-6.3-astra`
  worker skips Astra 6.3 and asks Fable + Carbon; `gpt-6.2-astra` does not skip
  `gpt-6.3-astra`). If *all* configured peers match `caller_model`, the ping fails fast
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
  pass `exclude` (for example `exclude: ["astra"]`) or `--exclude astra`. (Legacy
  `--model`, `--effort`, `skip_second`, and `--no-second` remain accepted as hidden
  compatibility shims.)

How the three backends compare:

| | Claude (`claude:`) | Antigravity (`agy:`) | Codex (`codex:`) |
|---|---|---|---|
| Run by | Claude Code (`claude -p`) | Antigravity CLI (`agy --print`) | Codex CLI (`codex exec -s read-only`) |
| Read-only | No tool that writes exists in its session (`--restricted`) | Deny rules (`--settings`) block file writes, commands and MCP servers | Read-only sandbox (`-s read-only`, `approval_policy="never"`, `web_search="disabled"`), isolated temp cwd outside the state dir, `--ignore-user-config`, `--ignore-rules`, `--ephemeral`, `--disable apps/plugins/hooks`, `mcp_servers={}`, and event-stream abort on any non-allowlisted item or MCP call (allowing only empty built-in `codex` `list_mcp_resources` / `list_mcp_resource_templates`) |
| Finds code | Reads and searches inside `workdir` | Reads files by path only (tracked file list attached) | Reads and searches via read-only commands (tracked file list attached); note that reads are not restricted to `workdir` |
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
into `cwd/threads/<thread>.md`.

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
[GEMINI.sample.md](GEMINI.sample.md) give a worker the shell command instead:

```bash
ping-expert ask "<question>" --context "<position and evidence>" --thread <its name in the swarm>
```

Antigravity's terminal sandbox does not let the command write its state directory, so
the worker must run it outside the sandbox. To allow that once, add `"command(ping-expert)"`
to `permissions.allow` in `~/.gemini/antigravity-cli/settings.json`. Every agent can then
run `ping-expert` outside the sandbox without asking you. The quick setup adds the rule.

With the sample rules:

- The coordinator pings the shared advisor twice: on the split, before it adds workers,
  and on the combined result.
- A worker pings on its own branch, and only at the Doubt and Risk checkpoints.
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
matches, the server uses its process environment (`PING_EXPERT_ADVISORS` or legacy
variables), then the shared user file's top-level `PING_EXPERT_ADVISORS` (or legacy
keys), then `claude:claude-fable-5-2:xhigh`. An unreadable or malformed user file, a
failed git repository check inside a repository, or an invalid matched panel fails closed
and stops the ping (even when `advisors` is passed).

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

A worker can stay the orchestrator and hand pieces of the work to subagents: a second
coding model that writes the code. The setup this was built for is Gemini 4 Neon as the
orchestrator, GPT-6.3-Astra as the subagents, and Claude Fable (plus optional Gemini 4
Carbon and read-only GPT-6.3-Astra `max`) as the advisors.

The subagents are run by the Codex CLI (`codex exec`). Codex used to have its own MCP
server for this, `codex mcp-server`, but removed it in version 0.154.0, so Codex itself
has nothing left that you could add to your agent. `ping-expert` fills that gap.

Subagents can write, so they are off until you turn them on where you register the
server:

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
Pi, setting `PING_EXPERT_SUBAGENTS` to `on` or `true` in `ping-expert.json` enables the
tools and adds the subagent rules to the system prompt automatically.)

| Tool | Purpose |
|---|---|
| `run_subagent(task, workdir, session?, model?, effort?, wait_seconds?)` | Start a subagent on a task, or continue an earlier one with `session`. Blocks until the report arrives or the wait runs out; then it returns a ticket. |
| `subagent_reply(ticket?, wait_seconds?)` | Keep waiting for a report. Without a ticket it returns this thread's latest subagent. |

Subagents are the opposite of the advisor in every respect:

| | Advisor | Subagents |
|---|---|---|
| Default model | Claude Fable 5.2 | GPT-6.3-Astra |
| Run by | Claude Code | Codex |
| Can write | No | Yes, in the worker's checkout |
| How many | All configured peers run in parallel per ping; concurrent pings to the same Claude model take turns (or branch) | As many as the worker starts; they run side by side |
| Memory | One session shared by every thread | One session per subagent; pass `session` to continue it |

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
| `PING_EXPERT_CONFIG` | `$PI_CODING_AGENT_DIR/ping-expert.json` or `~/.pi/agent/ping-expert.json` | Absolute user file path for the `repos` map. A leading `~/` expands to your home directory. |
| `PING_EXPERT_ADVISORS` | `claude:claude-fable-5-2:xhigh` | Fallback [peer advisor panel](#parallel-peer-advisor-panel) for unmapped repositories. Accepts comma-separated specs or a JSON array in Pi's `ping-expert.json`. |
| `PING_EXPERT_CODEX_FAST` | `on` | Codex's fast mode (`service_tier="fast"`) for read-only Codex advisors: faster answers, more Codex usage on every ping. `off` disables it. |
| `PING_EXPERT_ADVISOR_TIMEOUT` | `0` (inherit `PING_EXPERT_TIMEOUT`) | Optional symmetric per-advisor deadline in seconds applied equally to every peer advisor (Claude, Antigravity, Codex), keeping `PING_EXPERT_TIMEOUT` long for subagents. `0` inherits `PING_EXPERT_TIMEOUT`. |
| `PING_EXPERT_TOOLS` | `Read,Grep,Glob` | Claude advisor tools. Only `Read`, `Grep`, `Glob`, `WebSearch` and `WebFetch` are accepted. The two web tools cannot change files, but a prompt injection in your code could use them to send code out in a URL. |
| `PING_EXPERT_MODEL` / `PING_EXPERT_EFFORT` / `PING_EXPERT_SECOND` | legacy fallback | Used only when `PING_EXPERT_ADVISORS` is unset to compose a peer panel (for backwards compatibility with `0.7.0` configs). |
| `PING_EXPERT_AGY_BIN` | `agy` | Path of the Antigravity CLI, for `agy:` advisors. |
| `PING_EXPERT_PROACTIVE` | `on` | `on` tells the worker to ping on its own at the checkpoints. `off` leaves pings to your request. |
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
folder `cwd/threads` has one file per named thread, with that thread's questions and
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
     state dir with `--ignore-user-config --ignore-rules --ephemeral --disable apps/plugins/hooks`,
     `mcp_servers={}`, `web_search="disabled"`, and an event-stream item/MCP allowlist (permitting only empty built-in `codex` resource-listing probes).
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

## License

MIT
