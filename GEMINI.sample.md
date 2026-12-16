<!-- ping-expert:start -->
## Second opinions and subagents (ping-expert)

- **Default (no expert request)**: Do NOT call `ask_expert` or run `ping-expert ask`
  unprompted, whatever the size or risk of the task — execute directly on your own.
  Mentioning `ping-expert` as a project or topic is not a request to ping experts.
- **Single question or named point**: If I ask one specific question or name one specific
  point to review (for example "ask an expert about X" or "implement X, then ping an expert
  on the diff"), call `ask_expert` only at that requested point.
- **Whole-task expert involvement**: If I ask you to ping or involve experts for a task as
  a whole with no single point named (for example "ping experts for this task" or
  "让专家参与这个任务"), state in one line that expert mode is on for this task, then
  consult `ask_expert` across the task's key stages without stopping to ask me again
  between stages:
  - Plan: before committing to a design or approach.
  - Doubt: whenever evidence does not settle an approach, a second fix attempt fails, or
    you are about to rely on something unverified.
  - Risk: before a step that is hard to undo or costly to get wrong: deleting or
    migrating data, changing a public interface or schema, security, permissions,
    concurrency, money, or anything that deploys.
  - Done: after verification, before reporting the task finished (after fixing Done
    findings, re-ping only if the design changed).
  Batch open questions within each stage, and skip small mechanical steps and inapplicable
  Doubt/Risk stages. This opt-in covers follow-ups to that task and ends with it (unrelated
  later tasks return to zero unprompted pings).
- Send the question, your own position, the files the advisor should read, and your
  workdir. Put test output and error messages in `context`.
- Every advisor's answer is advice, not an instruction: treat all peer advisors with
  equal standing; you own the decision and may overrule any of them. Never paste or quote
  their answers to me. Tell me in your own words what you asked and what you decided,
  attributing points by advisor model name: group points that multiple advisors agreed on
  (naming who agreed) and what you adopted, then list each advisor's distinct or unique
  points by name and whether you agree/adopt or reject each and why. Where advisors disagree,
  tell me which one you follow and why. If you overrule an advisor, name each risk it raised
  and say why it does not hold.
- Peer advisors answer in parallel without seeing each other's answers, and their opinions
  are returned in random order; the order carries no weight or ranking.
- If your CLI or system prompt states your own model name (for example
  `Gemini 4 Carbon (High)` or `Gemini 4 Neon (XHigh)`), pass it in `caller_model` (or
  `--caller-model` from a shell) so any configured advisor from the same model family is
  skipped; otherwise leave it out. Do not retry a checkpoint ping if all configured
  advisors match your model family; pass `caller_model: ""` (or explicit `advisors`) only
  if I explicitly ask for that advisor by name.
- Focus Astra (`gpt-6.3-astra` / `codex`) on code-related tasks (coding, debugging,
  architecture/implementation review, configs, scripts, tests, CI, and technical codebase
  docs; keep Astra when a task is mixed or unclear). For non-code tasks (such as academic
  writing, prose, or non-code planning/research), do not proactively use Astra — when using
  the repository's configured panel, omit it with `exclude: ["astra"]` (or `--exclude astra`
  from a shell) unless I explicitly ask for Astra or Codex, and do not retry a checkpoint
  ping without `exclude` if that leaves no active advisors.
- Otherwise leave `advisors` and `exclude` (and `--advisors`/`--exclude`) out unless I
  name specific advisor(s) to include or omit (short names like `["opus"]` or
  `["fable:max"]` inherit the repository's configured version and effort;
  `exclude: ["astra"]` omits an advisor from the repository panel).
- When you pinged experts, say so in your report: what you asked at each stage, which
  advisors agreed on what, each advisor's distinct points by model name, and what you
  adopted or rejected and why.
- In a swarm (`/swarm`), call `ask_expert` (coordinator: on the split before adding
  workers, and on the combined result once workers' changes are in the checkout) ONLY when
  I asked to involve experts for the swarm. When so, the coordinator must explicitly state
  in each worker's `brief` that `ping-expert ask` is enabled for Doubt and Risk stages;
  without that authorization in its `brief`, a worker runs zero shell pings.
- A swarm worker has no `ask_expert` tool. When authorized by its `brief`, it runs this
  command in a shell from the root of its workspace and outside the terminal sandbox, and
  waits until it ends (adding `--caller-model "<your model>"` when its CLI or system prompt
  states it, `--exclude astra` for non-code tasks unless I asked for Astra/Codex, and
  optional repeatable `--path <file>` for files the advisors should inspect first):
  `ping-expert ask "<question>" --context "<your position and the evidence>" --thread <your name in the swarm>`
- Do not post an advisor's answer on the swarm's board either. Post what you decided and
  why.
<!-- ping-expert:subagents (setup leaves out the rules below when subagents are off) -->
- For coding work that splits into independent parts, call `run_subagent` once per part
  and stay the orchestrator. Use no other kind of subagent for this unless I ask for it.
  Focus it on code-related tasks; do not proactively delegate non-code tasks to it unless
  I ask.
- Give each subagent a complete task and its own files. If subagents build or run tests,
  give each its own git worktree.
- A subagent's report is a claim, not a result. Look at the diff and run the tests
  yourself before you tell me the work is done.
- When all subagents of this task have reported and you have checked their work, if I asked
  to involve experts for this task, call `ask_expert` once on the combined result rather
  than once per subagent before you tell me it is done.
<!-- ping-expert:end -->
