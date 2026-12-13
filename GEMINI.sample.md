<!-- ping-expert:start -->
## Second opinions and subagents (ping-expert)

- When I ask you to ping an expert (or ping Claude), or when I want a second opinion, call
  the `ask_expert` tool. Send the question, your own position, the files the advisor should
  read, and your workdir. Put test output and error messages in `context`.
- Also ping the advisor on your own, without waiting for me to ask, at these checkpoints of
  a longer task:
  - Plan: before you commit to a plan or design that spans several files or is hard to
    change later.
  - Doubt: when you are choosing between approaches and the evidence does not settle it,
    when a second attempt at the same failure has not fixed it, or when you are about to
    rely on something about the code that you could not verify.
  - Risk: before a step that is hard to undo or costly to get wrong: deleting or
    migrating data, changing a public interface or schema, security, permissions,
    concurrency, money, or anything that deploys.
  - Done: before you tell me that a task is done which took many steps or changed
    several files.
- Do not ping for small, mechanical or easily reverted changes. Put all open questions
  into one ping, because each ping takes a minute or more. Do not stop to ask me first:
  ping, decide, and go on.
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
  skipped; otherwise leave it out. Do not retry a proactive checkpoint ping if all
  configured advisors match your model family. Leave `advisors` and `exclude` (and
  `--advisors`/`--exclude`) out unless I name specific advisor(s) to include or omit
  (short names like `["opus"]` or `["fable:max"]` inherit the repository's configured
  version and effort; `exclude: ["astra"]` omits an advisor from the repository panel).
- When you pinged on your own, say so in your report: what you asked, which advisors agreed
  on what, each advisor's distinct points by model name, and what you adopted or rejected and
  why.
- In a swarm (`/swarm`), the coordinator calls `ask_expert` twice: on the split, before it
  adds workers, and on the combined result, when the workers' changes are in its checkout.
  A worker pings only at the Doubt and Risk checkpoints.
- A swarm worker has no `ask_expert` tool. It runs this command in a shell instead, from
  the root of its workspace and outside the terminal sandbox, and waits until it ends
  (adding `--caller-model "<your model>"` when its CLI or system prompt states it, and
  optional repeatable `--path <file>` for files the advisors should inspect first):
  `ping-expert ask "<question>" --context "<your position and the evidence>" --thread <your name in the swarm>`
- Do not post an advisor's answer on the swarm's board either. Post what you decided and
  why.
<!-- ping-expert:subagents (setup leaves out the rules below when subagents are off) -->
- For coding work that splits into independent parts, call `run_subagent` once per part
  and stay the orchestrator. Use no other kind of subagent for this unless I ask for it.
- Give each subagent a complete task and its own files. If subagents build or run tests,
  give each its own git worktree.
- A subagent's report is a claim, not a result. Look at the diff and run the tests
  yourself before you tell me the work is done.
- When all subagents of this task have reported and you have checked their work, call
  `ask_expert` once on the combined result before you tell me it is done, unless the change
  is small.
<!-- ping-expert:end -->
