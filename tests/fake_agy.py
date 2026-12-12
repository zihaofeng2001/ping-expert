#!/usr/bin/env python3
"""A stand-in for the Antigravity CLI, so the tests of the second advisor need no network
and no account.

It understands `agy --print=<prompt> --model ... --output-format json`, reads the file that
the prompt names as the model would, records every call with that file's text in $FAKE_AGY_LOG, sleeps $FAKE_AGY_SLEEP seconds, and prints the same JSON as the real CLI.
$FAKE_AGY_ERROR is the error of a run that fails.
"""
import json
import os
import re
import sys
import time

args = sys.argv[1:]
started = time.time()
asked = next((arg[len("--print="):] for arg in args if arg.startswith("--print=")), "")
named = re.search(r"Read the file (\S+) in full", asked)
prompt, mode = "", None
if named:
    with open(named.group(1)) as f:
        prompt = f.read()
    mode = oct(os.stat(named.group(1)).st_mode & 0o777)

pid_file = os.environ.get("FAKE_AGY_PID")
if pid_file:
    with open(pid_file, "w") as f:
        f.write(str(os.getpid()))

time.sleep(float(os.environ.get("FAKE_AGY_SLEEP", "0")))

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

with open(os.environ["FAKE_AGY_LOG"], "a") as f:
    f.write(json.dumps({"args": [arg for arg in args if not arg.startswith("--print=")], "prompt": prompt,
                        "asked": asked, "file": named and named.group(1), "mode": mode,
                        "in_advisor": os.environ.get("PING_EXPERT_IN_ADVISOR"),
                        "spill": spill_info,
                        "cwd": os.getcwd(), "start": started, "end": time.time()}) + "\n")

if os.environ.get("FAKE_AGY_ERROR"):
    print(json.dumps({"status": "ERROR", "response": "", "error": os.environ["FAKE_AGY_ERROR"]}))
    sys.exit(1)

question = prompt.split("Question:\n", 1)[-1].splitlines()[0]
print(json.dumps({"conversation_id": "c", "status": "SUCCESS", "response": "FAKE SECOND on: " + question + "\n",
                  "num_turns": 1}))
