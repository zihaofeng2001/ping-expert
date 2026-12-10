# ping-expert

Read-only expert advisors (Claude by default, plus an optional second advisor such as
Gemini Carbon) that any coding agent can ping for a second opinion, plus optional Codex
subagents that the agent can hand coding tasks to.

Inspired by https://x.com/jon_barron/status/2126793821606629749

Subagents inspired by https://x.com/wenhaocha1/status/2124906658317152408

The workflow: many worker agents (Gemini, Codex, or anything else) write the code.
Read-only advisors sit beside them — one persistent Claude session per repository, plus an
optional second advisor (such as Gemini Carbon) that answers in parallel. They cannot
write code, and you never read their output. When you want a second opinion in a worker
thread, you tell the worker to ping an expert (or ping Claude). On a longer task the
worker also pings on its own, at a few checkpoints. The worker is free to overrule the
advisors, and it must rewrite their takes in its own words before it shows you anything.

`ping-expert` is the piece that connects the two sides: a single-file MCP server with
no dependencies. A ping is one tool call, so the worker asks, waits, and gets the
answer inside the same turn. Nothing is passed through shared files.

The same server can also give a worker [subagents](#subagents): a second coding model
that the worker hands tasks to. That part is optional and off by default.

![How ping-expert works: you talk to the workers. Each worker reaches the ping-expert MCP server. ask_expert goes through a file lock, one ping at a time, to one read-only Claude session (plus an optional second advisor). The optional run_subagent starts Codex subagents, which write your code inside a sandbox.](docs/ping-expert-flow.png)

## What you get

| Rule | How it is enforced |
|---|---|
| Claude cannot write code | Hard. The advisor starts with `--tools "Read,Grep,Glob"`, so no edit or shell tool exists in its session. `ping-expert` refuses to start if you configure a tool that can write or execute. The session also runs with `--restricted`: your Claude Code settings, hooks, plugins and skills are not loaded, and the file tools cannot read outside the worker's checkout. |
| One advisor for all workers | Hard. Every ping to a model resumes that model's one Claude Code session, and a file lock makes concurrent pings take turns. Worktrees of one repository share an advisor; different repositories get different advisors, and so do different directories outside git. An agent that names its thread asks on a [branch](#branches) of that session instead: a copy that answers at the same time as the others. |
| A second advisor answers beside Claude, if you turn it on | Hard for what it can change. [The second advisor](#a-second-advisor) is a model of the Antigravity CLI. It starts with deny rules for writing files, running commands and calling MCP servers, and Antigravity refuses those tools whatever the model tries. |
| The worker pings on its own at checkpoints | Soft. The checkpoints are in the server's MCP instructions, in the tool description, and in the rules file (or, in Pi, the extension's system prompt). The worker model decides when one applies; nothing forces it. |
| You never read the advisor's output | By design. The advisor has no interface. Its answers go to the worker and to a local log file. |
| The advisors see the uncommitted work | Hard. `ping-expert` runs `git status` and `git diff HEAD` in the worker's checkout and attaches the result to every ping, so it does not depend on the worker. |
| The worker may overrule the advisors and must rewrite their take; when it overrules, it must name the risk raised and say why it does not hold | Soft. This is an instruction in the server's MCP instructions, in the tool description and after every answer. The worker model follows it; nothing forces it. |

## Requirements

- Python 3.9 or newer. Only the standard library is used.
- The [Claude Code](https://code.claude.com/docs) CLI, installed and signed in on the same
  machine (`claude` on your `PATH`). It must know the `--restricted` flag; 2.1.332 is the
  version tested. Each ping uses your Claude usage.
- For subagents only: the [Codex](https://github.com/openai/codex) CLI, installed and
  signed in (`codex` on your `PATH`). 0.172.0 is the version tested.
- For the second advisor only: the Antigravity CLI, installed and signed in (`agy` on
  your `PATH`). 1.5.22 is the version tested.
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

Add *"Include the second advisor (`gemini-4-carbon-high`)"* or *"Include Claude Mythos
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
a new Pi session.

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
model (so same-family second-advisor skipping works without relying on the model to know its
own name; pass `caller_model: ""` to opt out). Pi shares the same advisor sessions, state
directory (`~/.local/state/ping-expert`), and file locks as Antigravity, Claude Code, and
shell `ping-expert ask` calls on the same repository.

To configure `PING_EXPERT_*` settings persistently for Pi, create
`~/.pi/agent/ping-expert.json` (or `$PI_CODING_AGENT_DIR/ping-expert.json` if set;
user-level only — project files are never read, non-`PING_EXPERT_*` keys are ignored,
strings/numbers/booleans are accepted with booleans mapped to `on`/`off`, and shell
environment variables override it):

```json
{
  "PING_EXPERT_SECOND": "gemini-4-carbon-high",
  "PING_EXPERT_SUBAGENTS": "on",
  "PING_EXPERT_WAIT": 150
}
```

If you override `ping-expert` in `~/.pi/agent/mcp.json` instead, Pi replaces the
extension's registration (so settings in `ping-expert.json` no longer reach the server):
include `command` and `args` (pointing to `ping_expert.py`), `"exposure": "direct"`, a
`"timeout"` of at least `180` (and larger than `PING_EXPERT_WAIT`, since Pi defaults to
`codemode` and 60 s), and any `env` entries directly in `mcp.json`. If you disable
`ping-expert` (`"enabled": false`) or switch it to `codemode` in `mcp.json`, the extension
omits its system-prompt rules once Pi's tool list reflects the override (after the first
prompt's pre-connect fallback, i.e., from the second prompt in a fresh session).

For `status` or `reset` when `ping-expert` is only installed as a Pi package, run
`python3 ~/.pi/agent/git/github.com/zihaofeng2001/ping-expert/ping_expert.py status`.
Shell commands read `PING_EXPERT_*` from your shell environment rather than
`ping-expert.json`, so export `PING_EXPERT_HOME` or `PING_EXPERT_SCOPE` if you customized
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

Claude only has the tools `Read`, `Grep` and `Glob`, so it cannot run `git diff`.
`ping-expert` does that for it: every ping carries `git status --short` and
`git diff HEAD` of the worker's checkout, up to 60,000 characters. The worker only has
to pass the right `workdir`, which the tool marks as required. Test output and anything
else that is not in the files still has to go in `context`.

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

Each ping uses Claude at `xhigh` effort and takes a minute or more, and pings to one
repository take turns. More checkpoints mean more waiting and more usage.

### Tools

| Tool | Purpose |
|---|---|
| `ask_expert(question, context?, paths?, workdir, thread?, model?, effort?, caller_model?, skip_second?, wait_seconds?)` | Ask. Blocks until the advisor answers or the wait runs out; then it returns a ticket. With `thread`, the question goes to that thread's [branch](#branches). `caller_model` skips a second advisor in the same model family; `skip_second: true` skips the second advisor for this ping. |
| `expert_reply(ticket?, wait_seconds?)` | Keep waiting for an answer. Without a ticket it returns this thread's latest question. |

A slow answer is never lost. If the wait runs out, or the client gives up on the call,
the advisor keeps working and `expert_reply` collects the result. If the agent session
closes during a question, the server stays until the advisor has finished. If the server
is terminated (`SIGTERM`), it stops the advisor processes too, so no stray process keeps
writing to the session.

### A second advisor

A worker can get two opinions on one ping: Claude's, and that of a second model that the
Antigravity CLI runs. The setup this was built for is a Gemini 4 Neon worker that also
hears Gemini 4 Carbon. Name the model where you register the server:

```bash
agy mcp add --env PING_EXPERT_WAIT=150 --env PING_EXPERT_SECOND=gemini-4-carbon-high ping-expert -- ping-expert
```

`agy models` lists the names. Every ping, from `ask_expert` or from the shell command,
then does this:

- The second advisor gets the same question, context, paths and diff as Claude, at the
  same time. Neither sees the other's answer.
- The answer carries both opinions. The worker is told to say where it agrees or
  disagrees with each, and which one it follows where they disagree.
- If the second advisor fails, the worker gets Claude's answer and one sentence with the
  reason.
- If Claude fails, for example because your usage has run out or Claude Code is signed
  out, the worker waits for the second advisor and gets its opinion alone, with the
  reason why Claude gave none. It is told to say so in its report. The ping fails only
  when neither of them answers.
- To avoid a worker asking its own model family (for example a Gemini 4 Carbon worker
  triggering `PING_EXPERT_SECOND=gemini-4-carbon-high`), the worker can pass its own
  model name in `caller_model` (or `--caller-model` from a shell). `ping-expert` strips
  effort qualifiers (`low`, `medium`, `high`, `xhigh`, `max`, `minimal`, `none`,
  `thinking`, `effort`) and skips the second advisor whenever `caller_model` is in the
  same model family — so `Gemini 4 Carbon (Low)` or `Google Gemini 4 Carbon (High)` skips
  `gemini-4-carbon-high`, while `Gemini 4 Neon (XHigh)` still asks both. Routing prefixes
  such as `antigravity-acp/gemini-4-carbon` are stripped before matching. Because MCP does
  not report the client's active model to the server, this relies on the worker knowing
  and passing `caller_model` (soft) in most clients; in Pi, the `ping-expert` extension
  fills `caller_model` automatically from the active model (pass `caller_model: ""` to opt
  out). If omitted, both advisors are asked.
- To skip the second advisor explicitly for one ping (for example when you ask the worker
  to ask only Claude), pass `skip_second: true` in `ask_expert` or `--no-second` in
  `ping-expert ask`.
- Whenever the second advisor is skipped (either by `caller_model` or `skip_second`), the
  ping does not fall back to it if Claude fails; the error says that it was skipped and
  how to call again if you want to ask it anyway.

How it differs from Claude:

| | Claude | The second advisor |
|---|---|---|
| Run by | Claude Code | The Antigravity CLI (`agy --print`) |
| Read-only | No tool that writes exists in its session | Its tools for files, commands and MCP servers are denied for the run (`--settings`), which also outranks your allow rules |
| Finds code | Reads and searches | Reads files by path only, because commands are denied; `ping-expert` attaches the list of files that git tracks, or outside git of the files in the directory |
| Memory | One session per repository, and branches | None: every ping starts new |
| Usage | Your Claude usage | The Gemini quota of your Antigravity account, the one your worker uses |

The Antigravity CLI takes its prompt only as an argument, so `ping-expert` writes the ping
to a file that only you can read, tells the second advisor to read it, and deletes it
after the run.

Denied commands and MCP servers also keep the second advisor from pinging another advisor
in turn. It can still search the web and start Antigravity subagents; those run under the
same deny rules. Its answers are in `log.jsonl`, not in the files of the branches.

Without a network neither of them answers, because both need it.

A ping takes as long as the slower of the two. In the one run so far, Gemini 4 Carbon
(High) took 124 s on a repository of one file, so with `PING_EXPERT_WAIT=150` expect a
ticket now and then; `expert_reply` collects both opinions.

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

## Choose the model and effort

The primary advisor is Claude Fable 5.2 (`claude-fable-5-2`) at `xhigh` effort unless you
say otherwise.

- **For every ping**: set `PING_EXPERT_MODEL` and `PING_EXPERT_EFFORT` where you register
  the server, for example
  `agy mcp add --env PING_EXPERT_MODEL=opus --env PING_EXPERT_EFFORT=high ping-expert -- ping-expert`.
- **For one ping**: name them in your request, such as "Ping an expert with opus at high
  effort about the retry change". The worker passes `model` and `effort` to `ask_expert`.
  From a shell: `ping-expert ask "..." --model opus --effort high`.

A model is any alias or full model name that your Claude Code account can use: `fable`,
`opus`, `sonnet`, `haiku`, or a full name. That includes a Mythos model if your account
has access to one; give its full model name. If the account cannot use the model, the
worker gets Claude Code's error message instead of an answer.

Effort is one of `low`, `medium`, `high`, `xhigh` and `max`.

Each model is its own advisor with its own memory. A ping to `opus` does not see what
you asked the default model, so a second model gives you an independent opinion.
An alias and the full name it stands for are the same advisor: `fable` and
`claude-fable-5-2` share one session. `ping-expert` learns what an alias stands for from
its first answer. If the full name already had a session by then, that first alias ping
ran in a session of its own and the advisor does not remember it. Every answer states
which model and effort produced it.

## Subagents

A worker can stay the orchestrator and hand pieces of the work to subagents: a second
coding model that writes the code. The setup this was built for is Gemini 4 Neon as the
orchestrator, GPT-6.2-Astra as the subagents, and Claude Fable (plus optional Gemini 4
Carbon) as the advisors.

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
| Default model | Claude Fable 5.2 | GPT-6.2-Astra |
| Run by | Claude Code | Codex |
| Can write | No | Yes, in the worker's checkout |
| How many | One per repository; pings take turns | As many as the worker starts; they run side by side |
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
(GPT-6.2-Astra), the effort (`medium`), the sandbox, and Codex's fast mode. Fast mode is
on by default: answers come quicker and each one uses more of your Codex usage. Turn it
off with `PING_EXPERT_SUBAGENT_FAST=off`. A model that has no fast mode ignores the
setting. A run that takes longer than `PING_EXPERT_TIMEOUT` is
stopped; the error names the session, so the worker can continue it.

If your agent has no MCP, it does not need `ping-expert` for this: it can run
`codex exec -m gpt-6.2-astra -s workspace-write "<task>"` in a shell.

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

All settings are environment variables of the `ping-expert` process. In Pi, set any of
them in `~/.pi/agent/ping-expert.json` (shell environment variables take precedence).

| Variable | Default | Meaning |
|---|---|---|
| `PING_EXPERT_MODEL` | `claude-fable-5-2` | Default advisor model: an alias or a full model name. |
| `PING_EXPERT_EFFORT` | `xhigh` | Default reasoning effort: `low`, `medium`, `high`, `xhigh` or `max`. |
| `PING_EXPERT_TOOLS` | `Read,Grep,Glob` | Advisor tools. Only `Read`, `Grep`, `Glob`, `WebSearch` and `WebFetch` are accepted. The two web tools cannot change files, but a prompt injection in your code could use them to send code out in a URL. |
| `PING_EXPERT_SECOND` | not set | Model of [the second advisor](#a-second-advisor), as `agy models` names it, for example `gemini-4-carbon-high`. Not set or `off`: only Claude is asked. |
| `PING_EXPERT_AGY_BIN` | `agy` | Path of the Antigravity CLI, for the second advisor. |
| `PING_EXPERT_PROACTIVE` | `on` | `on` tells the worker to ping on its own at the checkpoints. `off` leaves pings to your request. |
| `PING_EXPERT_WAIT` | `50` (`150` in Pi) | Seconds a tool call blocks before it returns a ticket. Raise it if your client allows long tool calls, and keep it below the client's own limit. |
| `PING_EXPERT_TIMEOUT` | `1800` | Seconds before one advisor call or one subagent run is abandoned. `0` means no limit. |
| `PING_EXPERT_SCOPE` | per repository, or per directory outside git | Name of the advisor to use. Set one value everywhere to share a single advisor across repositories. |
| `PING_EXPERT_THREAD` | random | Label for this worker thread in the advisor's view. A label alone starts no [branch](#branches). |
| `PING_EXPERT_HOME` | `~/.local/state/ping-expert` | Where sessions and logs are kept. Set to `~/.local/state/ping-claude` to keep sessions from an older `ping-claude` install. |
| `PING_EXPERT_CLAUDE_BIN` | `claude` | Path of the Claude Code CLI. |
| `PING_EXPERT_SUBAGENTS` | `off` | `on` adds the two subagent tools. |
| `PING_EXPERT_SUBAGENT_MODEL` | `gpt-6.2-astra` | Default subagent model: any model your Codex account can use. |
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

1. Find the advisor for the worker's repository (`git rev-parse --git-common-dir`, so
   all worktrees map to the same one). Outside git, the directory itself is the key.
2. Take that advisor's file lock. Other pings wait here. A ping that names its thread
   takes the lock of its own branch instead.
3. Run `claude -p --resume <session>` from a neutral directory, with the chosen model
   and effort, read-only tools, no MCP servers, no user settings or skills
   (`--restricted --disable-slash-commands`), and `--add-dir <the worker's checkout>`.
   The first ping of a branch adds `--fork-session`, which copies the shared session. It
   holds the shared advisor's lock together with other such pings while it does.
4. Return the answer to the worker, followed by the overrule-and-rewrite rule.

If the stored session no longer exists, the next ping starts a new one.

## Development

```bash
python3 -m unittest discover -s tests -v
node --test tests/test_pi_extension.ts
```

The tests run the real server process against fake Claude, Codex, and Antigravity CLIs,
so they need no network and no account.

## License

MIT
