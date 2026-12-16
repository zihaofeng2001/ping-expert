#!/usr/bin/env python3
"""A stand-in for the Codex CLI, so the subagent tests need no network and no account.

It understands `codex exec [resume <session>] --json ... -`, prints the same kind of
JSON events as the real CLI, records every finished call in $FAKE_LOG, and sleeps
$FAKE_SLEEP seconds. A model the account cannot use is an error, as with the real CLI.

$FAKE_COMMAND is a command the subagent runs; with $FAKE_CHILD_PID a real process stands
in for it, in a process group of its own as Codex starts them. $FAKE_OFFLINE is how many
seconds the network is gone: the fake prints what the real CLI prints while it reconnects.
$FAKE_FAIL is the message of a turn that fails. $FAKE_STDERR is what a call prints to
stderr when it fails without a JSON event.
"""
import json
import os
import re
import subprocess
import sys
import time
import uuid

args = sys.argv[1:]
if args and args[0] == "features":
    feat_log = os.environ.get("FAKE_CODEX_FEATURES_LOG")
    if feat_log:
        with open(feat_log, "a") as f:
            f.write(json.dumps({
                "args": args, "cwd": os.getcwd(),
                "no_color": os.environ.get("NO_COLOR"),
                "codex_home": os.environ.get("CODEX_HOME"),
            }) + "\n")
    feat_sleep = float(os.environ.get("FAKE_CODEX_FEATURES_SLEEP", "0"))
    if feat_sleep:
        time.sleep(feat_sleep)
    feat_err = os.environ.get("FAKE_CODEX_FEATURES_STDERR")
    if feat_err:
        sys.stderr.write(feat_err + "\n")
    feat_exit = int(os.environ.get("FAKE_CODEX_FEATURES_EXIT", "0"))
    if feat_exit == 0 and not os.environ.get("FAKE_CODEX_FEATURES_EMPTY"):
        feat_out = os.environ.get("FAKE_CODEX_FEATURES") or "\n".join([
            "apps                                     stable             true",
            "plugins                                  stable             true",
            "hooks                                    stable             true",
        ])
        sys.stdout.write(feat_out)
        if not feat_out.endswith("\n"):
            sys.stdout.write("\n")
    sys.exit(feat_exit)

if args and args[0] == "sandbox":
    probe_log = os.environ.get("FAKE_CODEX_SANDBOX_LOG")
    if probe_log:
        with open(probe_log, "a") as f:
            f.write(json.dumps({"args": args, "cwd": os.getcwd()}) + "\n")
    sleep_s = float(os.environ.get("FAKE_CODEX_SANDBOX_SLEEP", "0"))
    if sleep_s:
        time.sleep(sleep_s)
    fail_msg = os.environ.get("FAKE_CODEX_SANDBOX_FAIL")
    if fail_msg:
        sys.stderr.write(fail_msg + "\n")
        sys.exit(int(os.environ.get("FAKE_CODEX_SANDBOX_EXIT", "1")))
    sys.exit(0)

prompt = sys.stdin.read()
started = time.time()
is_advisor = "-s" in args and "read-only" in args


def value(flag):
    return args[args.index(flag) + 1] if flag in args else None


def emit(event):
    print(json.dumps(event), flush=True)


pid_file = os.environ.get("FAKE_CODEX_PID" if is_advisor else "FAKE_PID") or (
    os.environ.get("FAKE_PID") if not is_advisor else None
)
if pid_file:
    with open(pid_file, "w") as f:
        f.write(str(os.getpid()))

resumed = args[2] if args[:2] == ["exec", "resume"] else None
emit({"type": "thread.started", "thread_id": resumed or str(uuid.uuid4())})
# like the real CLI: a warning arrives as an error item, and is not a failure
emit({"type": "item.completed", "item": {"id": "item_0", "type": "error", "message": "A warning."}})
emit({"type": "turn.started"})

model = value("--model")
if model == "unavailable-model":
    message = "The '%s' model is not supported when using Codex with a ChatGPT account." % model
    emit({"type": "error", "message": message})
    emit({"type": "turn.failed", "error": {"message": message}})
    sys.exit(1)


def command_event(kind, command, exit_code=None):
    emit({"type": kind, "item": {"id": "item_c", "type": "command_execution", "command": command,
                                 "aggregated_output": "", "exit_code": exit_code,
                                 "status": "in_progress" if exit_code is None else "completed"}})


command = os.environ.get("FAKE_COMMAND")
if command and not is_advisor:
    command_event("item.started", command)
    if os.environ.get("FAKE_CHILD_PID"):  # it also inherits our stdout, the pipe ping-expert reads
        child = subprocess.Popen(["sleep", "30"], start_new_session=True)
        with open(os.environ["FAKE_CHILD_PID"], "w") as f:
            f.write(str(child.pid))

if not is_advisor and os.environ.get("FAKE_SUBAGENT_EVENTS"):
    for ev in json.loads(os.environ["FAKE_SUBAGENT_EVENTS"]):
        emit(ev)

if is_advisor and os.environ.get("FAKE_CODEX_DISALLOWED"):
    emit({"type": "item.started", "item": {"id": "item_bad", "type": os.environ["FAKE_CODEX_DISALLOWED"]}})
    time.sleep(30)

if is_advisor and os.environ.get("FAKE_CODEX_EVENTS"):
    for ev in json.loads(os.environ["FAKE_CODEX_EVENTS"]):
        emit(ev)
    if os.environ.get("FAKE_CODEX_HANG_AFTER_EVENTS"):
        time.sleep(30)

offline = float(os.environ.get("FAKE_OFFLINE", "0"))
if offline and not is_advisor:
    emit({"type": "error", "message": "Reconnecting... 2/5 (stream disconnected before completion: "
                                      "Connection reset by peer (os error 54))"})
    emit({"type": "item.completed", "item": {"id": "item_e", "type": "error",
                                             "message": "stream disconnected before completion"}})
    emit({"type": "error", "message": "Reconnecting... waiting for network (Connection failed: "
                                      "error sending request)"})
    time.sleep(offline)
    command_event("item.completed", "echo back", 0)

if os.environ.get("FAKE_STDERR") and not is_advisor:
    sys.stderr.write(os.environ["FAKE_STDERR"] + "\n")
    sys.exit(1)

fail_msg = os.environ.get("FAKE_CODEX_ERROR") if is_advisor else os.environ.get("FAKE_FAIL")
if fail_msg:
    if is_advisor:  # simulate commentary emitted before failure; advisor must not return commentary
        emit({"type": "item.completed", "item": {"id": "item_c", "type": "agent_message", "text": "Checking..."}})
    emit({"type": "error", "message": fail_msg})
    emit({"type": "turn.failed", "error": {"message": fail_msg}})
    sys.exit(1)

sleep_for = float(os.environ.get("FAKE_CODEX_SLEEP", "0") if is_advisor else os.environ.get("FAKE_SLEEP", "0"))
time.sleep(sleep_for)

spill_match = re.search(r"Full diff saved for this ping only \(removed after this turn\): (.+)", prompt)
spill_info = None
if spill_match:
    sp = spill_match.group(1).strip()
    if os.path.isfile(sp):
        with open(sp, "rb") as sf:
            spill_text = sf.read().decode("utf-8", errors="replace")
        spill_info = {"path": sp, "exists": True, "mode": oct(os.stat(sp).st_mode & 0o777), "text": spill_text}
    else:
        spill_info = {"path": sp, "exists": False}

log_path = (os.environ.get("FAKE_CODEX_ADVISOR_LOG") if is_advisor else None) or os.environ["FAKE_LOG"]
with open(log_path, "a") as f:
    f.write(json.dumps({"args": args, "prompt": prompt, "cwd": os.getcwd(),
                        "subagents": os.environ.get("PING_EXPERT_SUBAGENTS"),
                        "in_advisor": os.environ.get("PING_EXPERT_IN_ADVISOR"),
                        "git_locks": os.environ.get("GIT_OPTIONAL_LOCKS"),
                        "spill": spill_info,
                        "start": started, "end": time.time()}) + "\n")

if os.environ.get("FAKE_CODEX_NO_DEFAULT_REPLY"):
    pass
elif is_advisor and "Question:\n" in prompt:
    question = prompt.split("Question:\n", 1)[-1].splitlines()[0]
    emit({"type": "item.completed", "item": {"id": "item_1", "type": "agent_message", "text": "Checking files."}})
    emit({"type": "item.completed", "item": {"id": "item_2", "type": "agent_message",
                                             "text": "FAKE CODEX ADVISOR on: " + question}})
else:
    task = prompt.split("Task:\n", 1)[-1].splitlines()[0]
    emit({"type": "item.completed", "item": {"id": "item_1", "type": "agent_message", "text": "Working on it."}})
    emit({"type": "item.completed", "item": {"id": "item_2", "type": "agent_message",
                                             "text": "FAKE REPORT on: " + task}})
emit({"type": "turn.completed", "usage": {"output_tokens": 40}})
