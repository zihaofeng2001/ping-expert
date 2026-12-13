# Set up ping-expert with the Antigravity CLI

These steps are written for a coding agent that runs in the Antigravity CLI (`agy`) on
the user's machine. Do them in order. Change nothing that a step does not name. Do not
install or sign in to the Claude Code CLI or the Codex CLI yourself: if one is missing,
say so and go on as the step tells you.

*(Using Pi instead of Antigravity? See [SETUP_PI.md](SETUP_PI.md) for the agent-runnable
Pi guide, or [README.md](README.md#connect-your-worker-agent) to install the Pi package
directly.)*

Steps 3 to 5 change files under `~/.gemini`, which the Antigravity sandbox protects. Ask
the user for permission to run those steps outside the sandbox. If a step fails or the
user refuses it, stop there and report the step and the error; do not try another way.

## 1. Check what is installed

Run `claude --version`, `codex --version` and `uv --version`.

- No `claude`: stop. Tell the user to install Claude Code and sign in, then to run this
  setup again.
- No `codex`: go on with subagents off. Steps 3, 4 and 5 say what that changes.
- No `uv`: use the second command in step 2.

## 2. Install the command

```bash
uv tool install --force git+https://github.com/zihaofeng2001/ping-expert
```

Without `uv`:

```bash
mkdir -p ~/.local/bin && curl -fsSL https://raw.githubusercontent.com/zihaofeng2001/ping-expert/main/ping_expert.py \
  -o ~/.local/bin/ping-expert && chmod +x ~/.local/bin/ping-expert
```

Find the absolute path of the command: `command -v ping-expert`, or
`~/.local/bin/ping-expert` if that prints nothing. Run `<that path> --version`. It must
print a version number. Use this absolute path in step 3.

If `command -v ping-expert` printed nothing, the command is not on the user's `PATH`.
Go on, and say so in step 6: agents without MCP tools, such as the workers of a swarm,
call `ping-expert` by its name and do not find it until its directory is on the `PATH`.

## 3. Register the MCP server

First run `agy mcp list`. If `ping-expert` or an older `ping-claude` server is listed,
read its environment variables in `~/.gemini/config/mcp_config.json` (preferring
`ping-expert` if both are present) so you can carry over any custom settings (such as
`ADVISORS`, `SECOND`, `MODEL`, `EFFORT`, `WAIT`, `HOME`, `NOTIFY`). Map any `PING_CLAUDE_*` names to
`PING_EXPERT_*` (with `PING_CLAUDE_BIN` becoming `PING_EXPERT_CLAUDE_BIN`). If you cannot
read that file or find the entry's variables, go on with the defaults below and say so in
step 6.

With `codex` installed:

```bash
agy mcp add --env PING_EXPERT_WAIT=150 --env PING_EXPERT_SUBAGENTS=on ping-expert -- <absolute path>
```

Without `codex`, leave out `--env PING_EXPERT_SUBAGENTS=on`. Where a carried-over setting
overlaps a default above, use the carried-over value (except `PING_EXPERT_SUBAGENTS=on`
without `codex`). If subagents end up off — because `codex` is missing or because the
carried-over setting turns them off — treat subagents as off in steps 4 and 5 as well.

For a panel requested for a specific repository, run
`ping-expert set-advisors <specs> --workdir <checkout>` on the host running the server.
Verify the selected panel and source with `ping-expert status --workdir <checkout>`.
This [repository setting](README.md#choose-the-advisors) applies across clients. Keep
the existing default for other repositories.

Only if the user asked for a global multi-advisor panel (or carried `ADVISORS` / `SECOND` over
from an existing registration), add `--env PING_EXPERT_ADVISORS=<specs>` with a
comma-separated list of equal peer specs (`claude:<model>[:<effort>]`, `agy:<model>`,
`codex:<model>[:<effort>]`, for example
`claude:claude-fable-5-2:xhigh,agy:gemini-4-carbon-high,codex:gpt-6.3-astra:max`).
When migrating a legacy `PING_EXPERT_SECOND` value (such as bare `gemini-4-carbon-high`),
prefix bare Antigravity names with `agy:` and include the Claude peer
(`claude:<model>:<effort>,agy:<second>`), because `PING_EXPERT_ADVISORS` requires explicit
backend prefixes. Otherwise leave it out to default to `claude:claude-fable-5-2:xhigh`:
each configured peer advisor runs in parallel and uses its corresponding account quota on
every ping.

Only if `agy mcp list` showed `ping-claude`, remove the old registration now that
`ping-expert` is added:

```bash
agy mcp remove ping-claude
```

## 4. Allow the tools

In `~/.gemini/antigravity-cli/settings.json`, add whichever of these six entries are
missing from the list `permissions.allow`. With subagents off, add only the first four.
Create the file, the `permissions` object or the list if it is not there. If the list
still has `"command(ping-claude)"` or any entry starting with `"mcp(ping-claude/"`,
remove those entries. Keep every other key and every other entry that is already in the
file.

```json
"mcp(ping-expert/ask_expert)",
"mcp(ping-expert/expert_reply)",
"mcp(ping-expert/expert_status)",
"command(ping-expert)",
"mcp(ping-expert/run_subagent)",
"mcp(ping-expert/subagent_reply)"
```

The fourth entry is for agents that have no MCP tools, such as the workers of a swarm:
it lets them run `ping-expert ask` in a shell, outside the terminal sandbox, without
asking the user.

Check that the file is still valid JSON.

## 5. Add the rules

Fetch the rules:

```bash
curl -fsSL https://raw.githubusercontent.com/zihaofeng2001/ping-expert/main/GEMINI.sample.md
```

With subagents off, remove the line that starts with `<!-- ping-expert:subagents` and
every line after it up to, but not including, `<!-- ping-expert:end -->`. Those rules
name a tool that the server does not offer then.

Update `~/.gemini/GEMINI.md` without removing or changing anything else in the file:

- If it already contains `<!-- ping-expert:start -->` through `<!-- ping-expert:end -->`,
  replace that block with the rules. If it also contains a legacy
  `<!-- ping-claude:start -->` through `<!-- ping-claude:end -->` block, remove that
  legacy block too.
- Otherwise, if it contains `<!-- ping-claude:start -->` through `<!-- ping-claude:end -->`,
  replace that block with the rules.
- Otherwise, append the rules to the end of the file, after one empty line if the file has
  text in it; create the file if it does not exist.

## 6. Check and report

Run `agy mcp list` and `<absolute path> status`. Also check `command -v ping-claude` and
`~/.local/bin/ping-claude` (plus the command path of any removed `ping-claude` entry),
without uninstalling it (other clients may still use it). Then tell the user:

- what you installed and where,
- whether subagents are on, and why not if they are off,
- which files you changed,
- if `PING_CLAUDE_NOTIFY` was carried over as `PING_EXPERT_NOTIFY`, to update that notify
  script or command to read `PING_EXPERT_EVENT` and `PING_EXPERT_MESSAGE`,
- if an older `ping-claude` binary was found, its path so they can uninstall it once all
  clients have switched to `ping-expert`,
- that the new tools appear in the next `agy` session, not in this one.
