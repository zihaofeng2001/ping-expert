"""Offline tests: the real server process, driven over stdio, against a fake Claude CLI."""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "ping_expert.py")
FAKE = os.path.join(HERE, "fake_claude.py")
FAKE_CODEX = os.path.join(HERE, "fake_codex.py")
FAKE_AGY = os.path.join(HERE, "fake_agy.py")
sys.path.insert(0, os.path.dirname(HERE))
import ping_expert  # noqa: E402


class Client:
    """A minimal MCP client: one server process, JSON-RPC over its stdio."""

    def __init__(self, env, cwd):
        self.proc = subprocess.Popen(
            [sys.executable, SCRIPT], cwd=cwd, env=env, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.next_id = 0

    def request(self, method, params=None):
        self.next_id += 1
        message = {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}}
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise AssertionError("server closed its output: " + self.proc.stderr.read())
            reply = json.loads(line)
            if reply.get("id") == self.next_id:
                return reply

    def tool(self, name, **arguments):
        result = self.request("tools/call", {"name": name, "arguments": arguments})["result"]
        return result["content"][0]["text"], result["isError"]

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=30)
        self.proc.stdout.close()
        self.proc.stderr.close()


class PingExpertTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="ping-expert-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.workdir = os.path.join(self.tmp, "work")
        os.mkdir(self.workdir)
        fake_bin, fake_codex_bin = os.path.join(self.tmp, "claude"), os.path.join(self.tmp, "codex")
        fake_agy_bin = os.path.join(self.tmp, "agy")
        for path, script in ((fake_bin, FAKE), (fake_codex_bin, FAKE_CODEX), (fake_agy_bin, FAKE_AGY)):
            with open(path, "w") as f:
                f.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, script))
            os.chmod(path, 0o755)
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("PING_EXPERT_", "PING_CLAUDE_"))
        }
        self.env.update(
            PING_EXPERT_CLAUDE_BIN=fake_bin,
            PING_EXPERT_CODEX_BIN=fake_codex_bin,
            PING_EXPERT_AGY_BIN=fake_agy_bin,
            FAKE_AGY_LOG=os.path.join(self.tmp, "agy.jsonl"),
            PING_EXPERT_HOME=os.path.join(self.tmp, "state"),
            PING_EXPERT_SCOPE="test",
            FAKE_LOG=os.path.join(self.tmp, "calls.jsonl"),
            FAKE_SESSIONS=os.path.join(self.tmp, "sessions.json"),
        )

    def client(self, **extra):
        client = Client(dict(self.env, **extra), self.workdir)
        self.addCleanup(client.close)
        return client

    def calls(self):
        """Every successful call the fake Claude CLI received, oldest first."""
        try:
            with open(self.env["FAKE_LOG"]) as f:
                return sorted((json.loads(line) for line in f), key=lambda call: call["start"])
        except OSError:
            return []

    def cli(self, *args, **extra):
        return subprocess.run(
            [sys.executable, SCRIPT] + list(args), cwd=self.workdir, env=dict(self.env, **extra),
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
        )

    @staticmethod
    def flag(call, name):
        return call["args"][call["args"].index(name) + 1]

    def test_handshake_lists_both_tools(self):
        client = self.client()
        init = client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})["result"]
        self.assertEqual(init["protocolVersion"], "2025-06-18")
        self.assertEqual(init["capabilities"], {"tools": {}})
        self.assertEqual(init["serverInfo"]["name"], "ping-expert")
        newer = client.request("initialize", {"protocolVersion": "2099-01-01"})["result"]
        self.assertEqual(newer["protocolVersion"], "2025-11-25")
        tools = client.request("tools/list")["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools], ["ask_expert", "expert_reply"])
        self.assertEqual(client.request("ping")["result"], {})
        self.assertEqual(client.request("resources/list")["error"]["code"], -32601)

    def test_removed_tool_names_are_rejected(self):
        client = self.client()
        for old in ("ask_claude", "claude_reply"):
            reply = client.request("tools/call", {"name": old, "arguments": {"question": "hi"}})
            self.assertIn("error", reply)
            self.assertIn("Unknown tool", reply["error"]["message"])
        self.assertEqual(self.calls(), [])

    def test_answer_carries_the_contract_and_the_advisor_is_read_only(self):
        text, failed = self.client().tool(
            "ask_expert", question="Is the retry loop safe?", context="I think yes", paths=["a.py"])
        self.assertFalse(failed)
        self.assertIn("FAKE ANSWER to: Is the retry loop safe?", text)
        self.assertIn("may overrule it", text)
        self.assertIn("in your own words", text)
        self.assertIn("name each specific risk", text)
        self.assertIn('<expert_opinion model="claude-fable-5-2" effort="xhigh">', text)

        call = self.calls()[0]
        self.assertEqual(self.flag(call, "--model"), "claude-fable-5-2")
        self.assertEqual(self.flag(call, "--effort"), "xhigh")
        self.assertEqual(self.flag(call, "--tools"), "Read,Grep,Glob")
        for switch in ("--strict-mcp-config", "--restricted", "--disable-slash-commands"):
            self.assertIn(switch, call["args"])
        self.assertEqual(self.flag(call, "--add-dir"), self.workdir)
        self.assertNotEqual(os.path.realpath(call["cwd"]), self.workdir)
        self.assertIn("I think yes", call["prompt"])
        self.assertIn("- %s" % os.path.join(self.workdir, "a.py"), call["prompt"])  # not Claude's cwd

    def test_every_ping_resumes_the_same_session(self):
        self.client().tool("ask_expert", question="first")
        self.client().tool("ask_expert", question="second")  # a second agent session
        first, second = self.calls()
        self.assertEqual(self.flag(second, "--resume"), self.flag(first, "--session-id"))

    def test_model_and_effort_can_be_chosen_for_one_ping(self):
        client = self.client()
        client.tool("ask_expert", question="default advisor")
        text, failed = client.tool("ask_expert", question="another model", model="opus", effort="low")
        client.tool("ask_expert", question="default advisor again")
        self.assertFalse(failed)
        self.assertIn('<expert_opinion model="claude-opus-5-5" effort="low">', text)  # what really answered

        default, chosen, again = self.calls()
        self.assertEqual((self.flag(chosen, "--model"), self.flag(chosen, "--effort")), ("opus", "low"))
        self.assertIn("--session-id", chosen["args"])  # each model has its own memory
        self.assertEqual(self.flag(again, "--resume"), self.flag(default, "--session-id"))

    def test_alias_and_full_name_reach_the_same_advisor(self):
        client = self.client()
        client.tool("ask_expert", question="full name")
        client.tool("ask_expert", question="alias, not yet known", model="fable")
        client.tool("ask_expert", question="alias again", model="fable")
        client.tool("ask_expert", question="full name again")
        first, _, alias, full = self.calls()
        self.assertEqual(self.flag(alias, "--model"), "fable")
        self.assertEqual(self.flag(alias, "--resume"), self.flag(first, "--session-id"))
        self.assertEqual(self.flag(full, "--resume"), self.flag(first, "--session-id"))

    def test_alias_first_then_full_name(self):
        client = self.client()
        client.tool("ask_expert", question="alias", model="fable")
        client.tool("ask_expert", question="full name")
        first, second = self.calls()
        self.assertEqual(self.flag(second, "--resume"), self.flag(first, "--session-id"))

    def test_environment_sets_the_default_model_and_effort(self):
        self.client(PING_EXPERT_MODEL="sonnet", PING_EXPERT_EFFORT="High").tool("ask_expert", question="q")
        self.client(PING_CLAUDE_MODEL="sonnet").tool("ask_expert", question="q2")  # legacy prefix is ignored
        first, second = self.calls()
        self.assertEqual((self.flag(first, "--model"), self.flag(first, "--effort")), ("sonnet", "high"))
        self.assertEqual(self.flag(second, "--model"), "claude-fable-5-2")

    def test_bad_model_or_effort_never_reaches_claude(self):
        client = self.client()
        for arguments in ({"model": "--dangerously-skip-permissions"}, {"effort": "bogus"}):
            text, failed = client.tool("ask_expert", question="q", **arguments)
            self.assertTrue(failed, text)
        self.assertEqual(self.calls(), [])
        run = self.cli("serve", PING_EXPERT_EFFORT="bogus")
        self.assertEqual(run.returncode, 1)
        self.assertIn("effort must be one of", run.stderr)

    def test_model_the_account_cannot_use_is_reported_to_the_agent(self):
        text, failed = self.client().tool("ask_expert", question="q", model="unavailable-model")
        self.assertTrue(failed)
        self.assertIn("may not have access", text)

    def test_slow_answer_returns_a_ticket_then_the_reply(self):
        client = self.client(FAKE_SLEEP="1.5")
        text, failed = client.tool("ask_expert", question="slow one", wait_seconds=0)
        self.assertFalse(failed)
        ticket = re.search(r"ticket (\w+)", text).group(1)
        self.assertNotIn("FAKE ANSWER", text)
        text, failed = client.tool("expert_reply", ticket=ticket, wait_seconds=30)
        self.assertFalse(failed)
        self.assertIn("FAKE ANSWER to: slow one", text)
        self.assertIn("FAKE ANSWER to: slow one", client.tool("expert_reply")[0])  # no ticket: latest

    def test_expert_reply_without_a_question_is_an_error(self):
        client = self.client()
        for arguments in ({}, {"ticket": "nope"}):
            text, failed = client.tool("expert_reply", **arguments)
            self.assertTrue(failed, text)
            self.assertIn("No question is waiting", text)

    def test_claude_that_never_answers_is_stopped_at_the_timeout(self):
        pid_file = os.path.join(self.tmp, "pid")
        text, failed = self.client(FAKE_SLEEP="30", FAKE_PID=pid_file, PING_EXPERT_TIMEOUT="1").tool(
            "ask_expert", question="hello?")
        self.assertTrue(failed)
        self.assertIn("PING_EXPERT_TIMEOUT", text)
        self.assertGone(pid_file)

    def test_lost_network_is_named_in_the_error_of_a_ping(self):
        gone = "API Error: Connection dropped (ECONNRESET). Check the proxy set in https_proxy, then try again."
        text, failed = self.client(FAKE_ERROR=gone).tool("ask_expert", question="anyone there?")
        self.assertTrue(failed)
        self.assertIn("The advisor could not finish: " + gone, text)
        self.assertIn("This looks like a lost network connection. Tell the user so", text)
        self.assertIn("lost network connection", self.cli("ask", "from the shell", FAKE_ERROR=gone).stderr)
        text, failed = self.client().tool("ask_expert", question="q", model="unavailable-model")
        self.assertTrue(failed)
        self.assertNotIn("network", text)  # another kind of error is not blamed on the network

    def test_closed_session_lets_claude_finish(self):
        client = self.client(FAKE_SLEEP="1.5")
        client.tool("ask_expert", question="still wanted", wait_seconds=0)
        client.close()  # the agent session ends; the server waits for Claude
        self.assertEqual(len(self.calls()), 1)
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            self.assertIn("FAKE ANSWER to: still wanted", json.loads(f.readline())["answer"])

    def wait_for_pid(self, pid_file):
        for _ in range(200):
            try:
                with open(pid_file) as f:
                    if f.read():
                        return
            except OSError:
                pass
            time.sleep(0.05)
        self.fail("the fake Claude CLI never started")

    def test_terminated_server_takes_claude_with_it(self):
        pid_file = os.path.join(self.tmp, "pid")
        client = self.client(FAKE_SLEEP="30", FAKE_PID=pid_file)
        client.tool("ask_expert", question="long one", wait_seconds=0)
        self.wait_for_pid(pid_file)
        client.proc.send_signal(signal.SIGTERM)
        self.assertEqual(client.proc.wait(timeout=10), 128 + signal.SIGTERM)
        self.assertGone(pid_file)
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            self.assertIn("error", json.loads(f.readline()))

    def test_terminated_while_waiting_for_its_turn_exits_at_once(self):
        pid_file = os.path.join(self.tmp, "pid")
        holder = self.client(FAKE_SLEEP="4", FAKE_PID=pid_file)
        holder.tool("ask_expert", question="holds the lock", wait_seconds=0)
        self.wait_for_pid(pid_file)
        waiting = self.client()
        waiting.tool("ask_expert", question="queued", wait_seconds=0)
        waiting.proc.send_signal(signal.SIGTERM)
        self.assertEqual(waiting.proc.wait(timeout=2), 128 + signal.SIGTERM)
        self.assertEqual(self.calls(), [])  # the holder is still busy, and the queued ping never ran

    def test_terminated_shell_ask_logs_the_interruption(self):
        pid_file = os.path.join(self.tmp, "pid")
        proc = subprocess.Popen([sys.executable, SCRIPT, "ask", "from the shell"], cwd=self.workdir,
                                env=dict(self.env, FAKE_SLEEP="30", FAKE_PID=pid_file),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.wait_for_pid(pid_file)
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=10), 128 + signal.SIGTERM)
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            self.assertEqual(json.loads(f.readline())["error"], "interrupted")

    def test_talkative_helper_model_is_not_taken_for_the_advisor(self):
        text, _ = self.client(FAKE_HELPER_TOKENS="999").tool("ask_expert", question="q", model="fable")
        self.assertIn('<expert_opinion model="claude-fable-5-2"', text)
        self.assertIn("alias:    fable -> claude-fable-5-2", self.cli("status").stdout)

    def assertGone(self, pid_file):
        with open(pid_file) as f:
            pid = int(f.read())
        for _ in range(100):  # a process that lost its parent is cleared away a moment later
            try:
                os.kill(pid, 0)
            except ProcessLookupError:  # no orphan left to write to the session
                return
            time.sleep(0.05)
        self.fail("process %d still runs" % pid)

    def test_without_flock_threads_still_take_turns(self):
        self.addCleanup(setattr, ping_expert, "fcntl", ping_expert.fcntl)
        ping_expert.fcntl = None
        path, inside, overlaps = os.path.join(self.tmp, "lock"), [], []

        def work():
            with ping_expert.FileLock(path):
                overlaps.append(len(inside))
                inside.append(1)
                time.sleep(0.05)
                inside.pop()

        workers = [threading.Thread(target=work) for _ in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertEqual(overlaps, [0, 0, 0, 0])

    def test_parallel_threads_take_turns(self):
        clients = [self.client(FAKE_SLEEP="1"), self.client(FAKE_SLEEP="1")]
        workers = [
            threading.Thread(target=client.tool, args=("ask_expert",),
                             kwargs={"question": "q%d" % i, "wait_seconds": 60})
            for i, client in enumerate(clients)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        first, second = self.calls()
        self.assertGreaterEqual(second["start"], first["end"])
        self.assertEqual(self.flag(second, "--resume"), self.flag(first, "--session-id"))

    def test_lost_session_starts_a_new_one(self):
        state = os.path.join(self.env["PING_EXPERT_HOME"], "test")
        os.makedirs(state)
        with open(os.path.join(state, "sessions.json"), "w") as f:
            json.dump({"claude-fable-5-2": {"session_id": "gone", "pings": 7}}, f)
        text, failed = self.client().tool("ask_expert", question="still there?")
        self.assertFalse(failed)
        self.assertIn("FAKE ANSWER", text)
        with open(os.path.join(state, "sessions.json")) as f:
            stored = json.load(f)["claude-fable-5-2"]["session_id"]
        self.assertEqual(stored, self.flag(self.calls()[0], "--session-id"))

    def stored(self):
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "sessions.json")) as f:
            return json.load(f)

    def together(self, *pings):
        """Send pings at the same time, each from an agent session of its own: (client, arguments)."""
        workers = [threading.Thread(target=client.tool, args=("ask_expert",),
                                    kwargs=dict(arguments, wait_seconds=60)) for client, arguments in pings]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

    def test_thread_that_names_itself_asks_on_a_branch_of_the_shared_advisor(self):
        client = self.client()
        self.assertIn("thread", client.request("tools/list")["result"]["tools"][0]["inputSchema"]["properties"])
        client.tool("ask_expert", question="the plan")
        text, failed = client.tool("ask_expert", question="my part", thread="parser")
        self.assertFalse(failed, text)
        client.tool("ask_expert", question="my part again", thread="parser")
        client.tool("ask_expert", question="another model", thread="parser", model="opus")
        shared, branch, again, other = self.calls()
        self.assertEqual(self.flag(branch, "--resume"), self.flag(shared, "--session-id"))  # a copy of it
        self.assertIn("--fork-session", branch["args"])
        self.assertIn("[ping from worker thread parser, on its own branch | workdir", branch["prompt"])
        self.assertNotIn("on its own branch", shared["prompt"])
        self.assertEqual(self.flag(again, "--resume"), self.flag(branch, "--session-id"))  # it keeps its branch
        self.assertNotIn("--fork-session", again["args"])
        self.assertNotIn("--resume", other["args"])  # each model has its own advisor and its own branches
        status = self.cli("status").stdout
        self.assertIn("session:  claude-fable-5-2  pings=1", status)  # the branch left it as it was
        self.assertIn("branch:   parser of claude-fable-5-2  pings=2", status)
        self.assertIn("branch:   parser of claude-opus-5-5  pings=1", status)

    def test_branch_without_a_shared_advisor_starts_on_its_own(self):
        client = self.client()
        client.tool("ask_expert", question="first", thread="docs")
        client.tool("ask_expert", question="second", thread="docs")
        first, second = self.calls()
        self.assertNotIn("--fork-session", first["args"])
        self.assertEqual(self.flag(second, "--resume"), self.flag(first, "--session-id"))

    def test_branch_starts_over_once_the_shared_advisor_was_asked_again(self):
        client = self.client()
        client.tool("ask_expert", question="the plan")
        client.tool("ask_expert", question="my part", thread="parser")
        client.tool("ask_expert", question="a decision for everyone")
        client.tool("ask_expert", question="my part, later", thread="parser")
        plan, first, _, later = self.calls()
        self.assertIn("--fork-session", later["args"])  # a copy of what the shared advisor knows now
        self.assertEqual(self.flag(later, "--resume"), self.flag(plan, "--session-id"))
        self.assertNotEqual(self.flag(later, "--session-id"), self.flag(first, "--session-id"))
        self.assertIn("on an earlier branch that you do not remember: threads/parser.md", later["prompt"])
        self.assertNotIn("earlier branch", first["prompt"])
        self.assertEqual(self.stored()["claude-fable-5-2/parser"]["pings"], 1)

    def test_lost_branch_is_copied_again(self):
        client = self.client()
        client.tool("ask_expert", question="the plan")
        client.tool("ask_expert", question="my part", thread="parser")
        sessions = self.stored()
        sessions["claude-fable-5-2/parser"]["session_id"] = "gone"
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "sessions.json"), "w") as f:
            json.dump(sessions, f)
        text, failed = client.tool("ask_expert", question="my part again", thread="parser")
        self.assertFalse(failed, text)
        plan, _, again = self.calls()
        self.assertIn("--fork-session", again["args"])
        self.assertEqual(self.flag(again, "--resume"), self.flag(plan, "--session-id"))

    def test_branches_answer_side_by_side(self):
        self.client().tool("ask_expert", question="the plan")
        self.together((self.client(FAKE_SLEEP="1"), {"question": "one", "thread": "parser"}),
                      (self.client(FAKE_SLEEP="1"), {"question": "two", "thread": "docs"}))
        _, first, second = self.calls()
        self.assertLess(second["start"], first["end"])  # both copy the shared advisor at the same time
        self.together((self.client(FAKE_SLEEP="1"), {"question": "one again", "thread": "parser"}),
                      (self.client(FAKE_SLEEP="1"), {"question": "everyone"}))
        first, second = self.calls()[3:]
        self.assertLess(second["start"], first["end"])  # a branch does not wait for the shared advisor
        self.assertEqual(self.stored()["claude-fable-5-2"]["pings"], 2)  # nor lose what each of them stored
        self.assertEqual(self.stored()["claude-fable-5-2/parser"]["pings"], 2)

    def test_shared_advisor_is_copied_only_while_it_rests(self):
        self.client().tool("ask_expert", question="the plan")
        self.client().tool("ask_expert", question="the docs", thread="docs")
        pid_file = os.path.join(self.tmp, "pid")
        busy = self.client(FAKE_SLEEP="1.5", FAKE_PID=pid_file)
        busy.tool("ask_expert", question="a decision for everyone", wait_seconds=0)
        self.wait_for_pid(pid_file)
        text, failed = self.client().tool("ask_expert", question="my part", thread="parser", wait_seconds=60)
        self.assertFalse(failed, text)
        _, _, decision, branch = self.calls()
        self.assertGreaterEqual(branch["start"], decision["end"])
        self.assertIn("- docs: 1 ping", decision["prompt"])
        self.assertNotIn("- docs:", branch["prompt"])  # what it copies was told while it waited
        self.assertEqual(self.stored()["claude-fable-5-2/parser"]["base_pings"], 2)  # it knows the decision

    def test_advisor_is_told_what_other_branches_asked_and_where_to_read_it(self):
        client = self.client()
        client.tool("ask_expert", question="Is the token type\nright?", context="I think so", thread="parser")
        client.tool("ask_expert", question="Is the README right?", thread="docs")
        client.tool("ask_expert", question="Is all of it done?")
        client.tool("ask_expert", question="And the lexer?", thread="lexer")
        parser, docs, shared, lexer = self.calls()
        self.assertNotIn("Other threads asked you", parser["prompt"])
        self.assertIn("- parser: 1 ping, the last one 0 min ago: Is the token type right? (threads/parser.md)",
                      docs["prompt"])
        self.assertNotIn("- docs:", docs["prompt"])  # a branch remembers its own pings
        for name in ("parser", "docs"):
            self.assertIn("- %s: 1 ping" % name, shared["prompt"])
        self.assertNotIn("Other threads asked you", lexer["prompt"])  # the shared advisor it copies was told
        client.tool("ask_expert", question="And the parser again?", thread="parser")
        client.tool("ask_expert", question="And the docs again?", thread="docs")
        client.tool("ask_expert", question="And the docs once more?", thread="docs")
        parser, docs, more = self.calls()[4:]
        self.assertIn("- lexer: 1 ping", parser["prompt"])
        self.assertIn("- lexer: 1 ping", docs["prompt"])
        self.assertIn("- parser: 1 ping", docs["prompt"])
        self.assertNotIn("Other threads asked you", more["prompt"])  # told once, and not again
        kept = os.path.join(shared["cwd"], "threads")  # inside the directory the advisor's file tools reach
        with open(os.path.join(kept, "parser.md")) as f:
            exchange = f.read()
        self.assertIn("Question:\nIs the token type\nright?\n", exchange)
        self.assertIn("Worker's context (unverified):\nI think so\n", exchange)
        self.assertIn("Answer of claude-fable-5-2:\nFAKE ANSWER to: Is the token type\n", exchange)
        # Exact completion time prevents rounded seconds (e.g. 0.06s -> 0.1s) from placing a finished
        # branch ping after the shared advisor ping that already read it.
        now, quick = time.time(), os.path.join(self.tmp, "quick-branch")
        os.mkdir(quick)
        with open(os.path.join(quick, "log.jsonl"), "w") as f:
            f.write(json.dumps({"ts": now - 0.1, "ended": now - 0.04, "seconds": 0.1, "branch": True,
                                "thread": "quick", "question": "fast?", "answer": "yes"}) + "\n")
        self.assertEqual(ping_expert.other_branches(quick, "lexer", now - 0.02, False), [])
        self.assertEqual(self.cli("reset").returncode, 0)
        self.assertEqual(os.listdir(kept), [])

    def test_shell_ask_with_a_thread_uses_a_branch(self):
        self.assertEqual(self.cli("ask", "the plan", PING_EXPERT_THREAD="coordinator").returncode, 0)
        run = self.cli("ask", "my part", "--thread", "@Parser worker")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("FAKE ANSWER to: my part", run.stdout)
        plan, branch = self.calls()
        self.assertNotIn("on its own branch", plan["prompt"])  # a label from the environment is only a label
        self.assertIn("--fork-session", branch["args"])
        self.assertIn("[ping from worker thread Parser-worker, on its own branch |", branch["prompt"])
        self.assertIn("branch:   Parser-worker of claude-fable-5-2  pings=1", self.cli("status").stdout)
        kept = os.path.join(self.env["PING_EXPERT_HOME"], "test", "cwd", "threads")
        self.assertEqual(os.listdir(kept), ["Parser-worker.md"])
        self.assertEqual(self.cli("reset", "--model", "claude-fable-5-2").returncode, 0)
        self.assertIn("(none yet)", self.cli("status").stdout)
        self.assertEqual(os.listdir(kept), [])  # with what its branches had asked
        run = self.cli("ask", "q", "--thread", "...")
        self.assertEqual(run.returncode, 1)
        self.assertIn("thread must be a name", run.stderr)

    def test_state_directory_that_cannot_be_written_is_explained(self):
        blocker = os.path.join(self.tmp, "file")
        open(blocker, "w").close()
        run = self.cli("ask", "q", PING_EXPERT_HOME=os.path.join(blocker, "state"))
        self.assertEqual(run.returncode, 1)
        self.assertIn("Cannot write the state directory", run.stderr)
        self.assertIn("outside the sandbox", run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(self.calls(), [])

    def test_state_directory_expands_tilde_and_relative_paths(self):
        for configured, expected in (("~/kept-state", os.path.join(self.tmp, "kept-state", "test")),
                                     ("rel-state", os.path.join(self.workdir, "rel-state", "test"))):
            text, failed = self.client(
                HOME=self.tmp, PING_EXPERT_HOME=configured, PING_EXPERT_SECOND="gemini-4-carbon-high"
            ).tool("ask_expert", question="where is state?")
            self.assertFalse(failed, text)
            self.assertIn("FAKE ANSWER to: where is state?", text)
            self.assertIn("FAKE SECOND on: where is state?", text)
            self.assertTrue(os.path.isfile(os.path.join(expected, "sessions.json")))
            self.assertEqual(os.listdir(os.path.join(expected, "second")), [])
        self.assertFalse(os.path.exists(os.path.join(self.workdir, "~")))

    def second_calls(self):
        try:
            with open(self.env["FAKE_AGY_LOG"]) as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    def test_second_advisor_is_off_until_a_model_is_named(self):
        client = self.client()
        text, _ = client.tool("ask_expert", question="q")
        self.assertNotIn("second", text)
        self.assertNotIn("second advisor", client.request("initialize")["result"]["instructions"])
        self.assertEqual(self.second_calls(), [])
        self.assertIn("second:   off", self.cli("status").stdout)
        self.assertIn("second:   gemini-4-carbon-high",
                      self.cli("status", PING_EXPERT_SECOND="gemini-4-carbon-high").stdout)
        run = self.cli("serve", PING_EXPERT_SECOND="--dangerously-skip-permissions")
        self.assertEqual(run.returncode, 1)
        self.assertIn("PING_EXPERT_SECOND", run.stderr)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_second_advisor_answers_the_same_ping_read_only_and_at_the_same_time(self):
        subprocess.run(["git", "init", "-q", self.workdir], check=True)
        with open(os.path.join(self.workdir, "retry.py"), "w") as f:
            f.write("x = 1\n")
        subprocess.run(["git", "-C", self.workdir, "add", "retry.py"], check=True)
        client = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high", FAKE_SLEEP="1", FAKE_AGY_SLEEP="1")
        for told in (client.request("initialize")["result"]["instructions"],
                     client.request("tools/list")["result"]["tools"][0]["description"]):
            self.assertIn("a second advisor, the model gemini-4-carbon-high", told)
        text, failed = client.tool("ask_expert", question="Is the retry loop safe?", context="I think yes",
                                   paths=["retry.py"], workdir=self.workdir, wait_seconds=60)
        self.assertFalse(failed, text)
        self.assertIn('<expert_opinion model="claude-fable-5-2" effort="xhigh">\nFAKE ANSWER to: Is the retry', text)
        self.assertIn('<expert_opinion model="gemini-4-carbon-high">\nFAKE SECOND on: Is the retry loop safe?\n'
                      '</expert_opinion>', text)
        self.assertIn("neither saw the other's answer", text)
        self.assertIn("Where they disagree, say which one you follow and why.", text)
        self.assertIn("Do not paste or quote them to the user", text)

        claude, second = self.calls()[0], self.second_calls()[0]
        self.assertLess(second["start"], claude["end"])  # side by side, not one after the other
        self.assertLess(claude["start"], second["end"])
        self.assertEqual(self.flag(second, "--model"), "gemini-4-carbon-high")
        self.assertEqual(json.loads(self.flag(second, "--settings")),
                         {"permissions": {"deny": ["write_file(*)", "command(*)", "mcp(*)"]}})
        self.assertEqual(self.flag(second, "--add-dir"), self.workdir)
        self.assertIn("--disable-slash-commands", second["args"])
        self.assertFalse([arg for arg in second["args"] if "skip-permissions" in arg])
        self.assertNotEqual(os.path.realpath(second["cwd"]), self.workdir)
        self.assertTrue(second["prompt"].startswith("You are a second-opinion advisor"))
        self.assertLess(len(second["asked"]), 400)  # the ping is in a file, not in the process list
        self.assertNotIn("I think yes", second["asked"])
        self.assertEqual(second["mode"], "0o600")
        self.assertEqual(os.path.dirname(second["file"]), os.path.realpath(second["cwd"]))
        self.assertFalse(os.path.exists(second["file"]))  # and the file is gone afterwards
        for part in ("I think yes", "- %s" % os.path.join(self.workdir, "retry.py"), "$ git status",
                     "Files of the checkout, relative to %s (collected by ping-expert):\nretry.py" % self.workdir):
            self.assertIn(part, second["prompt"])
        self.assertNotIn("FAKE ANSWER", second["prompt"])  # it does not see Claude's answer
        self.assertNotIn("second-opinion advisor for a coding agent", claude["prompt"])
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            logged = [json.loads(line) for line in f]
        self.assertEqual(sorted(entry.get("second", "") for entry in logged), ["", "gemini-4-carbon-high"])
        self.assertIn("FAKE SECOND on", [entry for entry in logged if entry.get("second")][0]["answer"])

    def test_second_advisor_that_fails_does_not_cost_claudes_answer(self):
        text, failed = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high",
                                   FAKE_AGY_ERROR="quota exhausted for this model").tool("ask_expert", question="q")
        self.assertFalse(failed, text)
        self.assertIn("FAKE ANSWER to: q", text)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertNotIn('<expert_opinion model="gemini-4-carbon-high">', text)
        self.assertIn("The second advisor (gemini-4-carbon-high) could not answer: quota exhausted", text)
        self.assertIn("The text above is an advisor's opinion", text)
        text, failed = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high",
                                   PING_EXPERT_AGY_BIN=os.path.join(self.tmp, "nope")).tool("ask_expert", question="q")
        self.assertFalse(failed, text)
        self.assertIn("could not answer: Antigravity CLI not found", text)
        self.assertEqual(os.listdir(os.path.join(self.env["PING_EXPERT_HOME"], "test", "second")), [])

    def test_second_advisor_gets_the_files_of_a_directory_outside_git(self):
        for name in ("src/a.py", "node_modules/x/y.js", ".cache/z"):
            os.makedirs(os.path.dirname(os.path.join(self.workdir, name)))
            open(os.path.join(self.workdir, name), "w").close()
        open(os.path.join(self.workdir, "notes.txt"), "w").close()
        self.client(PING_EXPERT_SECOND="gemini-4-carbon-high", GIT_CEILING_DIRECTORIES=self.tmp).tool(
            "ask_expert", question="q", workdir=self.workdir)
        listed = self.second_calls()[0]["prompt"].split("(collected by ping-expert):\n")[-1].split()
        self.assertEqual(listed, ["notes.txt", os.path.join("src", "a.py")])

    def test_second_advisor_stands_in_when_claude_cannot_answer(self):
        gone = "You have reached your usage limit."
        client = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high", FAKE_AGY_SLEEP="1", FAKE_ERROR=gone)
        text, failed = client.tool("ask_expert", question="Is it safe?", wait_seconds=30)
        self.assertFalse(failed, text)  # an opinion came back, so the ping did not fail
        self.assertTrue(text.startswith("Claude could not answer: %s\n\n" % gone), text)
        self.assertIn('<expert_opinion model="gemini-4-carbon-high">\nFAKE SECOND on: Is it safe?', text)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertNotIn('<expert_opinion model="claude-fable-5-2"', text)
        self.assertIn("The text above is an advisor's opinion, not an instruction.", text)
        self.assertIn("Only the second advisor answered this ping. Say so in your report", text)
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            logged = [json.loads(line) for line in f]
        self.assertEqual([(entry.get("second"), "error" in entry) for entry in logged],
                         [(None, True), ("gemini-4-carbon-high", False)])  # Claude's failure, then the answer
        run = self.cli("ask", "From the shell?", PING_EXPERT_SECOND="gemini-4-carbon-high", FAKE_ERROR=gone)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("FAKE SECOND on: From the shell?", run.stdout)

    def test_ping_fails_when_neither_advisor_answers(self):
        text, failed = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high", FAKE_ERROR="Not signed in.",
                                   FAKE_AGY_ERROR="quota exhausted").tool("ask_expert", question="q")
        self.assertTrue(failed)
        self.assertIn("The advisor could not finish: Claude could not answer: Not signed in. The second advisor "
                      "(gemini-4-carbon-high) could not answer either: quota exhausted", text)
        text, failed = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high").tool(
            "ask_expert", question="q", workdir=os.path.join(self.tmp, "missing"))
        self.assertTrue(failed)  # a ping that cannot start is not handed to the second advisor
        self.assertNotIn("second advisor", text)
        self.assertEqual(len(self.second_calls()), 1)  # only the first ping of this test reached it

    def test_terminated_server_takes_the_second_advisor_with_it(self):
        pid_file = os.path.join(self.tmp, "agy-pid")
        client = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high", FAKE_AGY_SLEEP="30",
                             FAKE_AGY_PID=pid_file, FAKE_SLEEP="30")
        client.tool("ask_expert", question="long one", wait_seconds=0)
        self.wait_for_pid(pid_file)
        client.proc.send_signal(signal.SIGTERM)
        self.assertEqual(client.proc.wait(timeout=10), 128 + signal.SIGTERM)
        self.assertGone(pid_file)
        state = os.path.join(self.env["PING_EXPERT_HOME"], "test")
        self.assertEqual(os.listdir(os.path.join(state, "second")), [])  # its ping file is cleared away
        with open(os.path.join(state, "log.jsonl")) as f:
            self.assertEqual([json.loads(line).get("second") for line in f], [None])  # no failure of its own

    def test_shell_ask_carries_the_second_opinion(self):
        run = self.cli("ask", "From the shell?", "--thread", "parser", PING_EXPERT_SECOND="gemini-4-carbon-high")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("FAKE ANSWER to: From the shell?", run.stdout)
        self.assertIn("FAKE SECOND on: From the shell?", run.stdout)
        run = self.cli("ask", "And named?", "--thread", "@Parser worker", PING_EXPERT_SECOND="gemini-4-carbon-high")
        self.assertEqual(run.returncode, 0, run.stderr)
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            self.assertEqual({json.loads(line)["thread"] for line in f}, {"parser", "Parser-worker"})

    def test_same_model_family_matching(self):
        for caller, advisor in (
            ("Gemini 4 Carbon (High)", "gemini-4-carbon-high"),
            ("Gemini 4 Carbon (Low)", "gemini-4-carbon-high"),
            ("Gemini 4 Carbon (Minimal)", "gemini-4-carbon-high"),
            ("Gemini 4 Carbon (High Thinking)", "gemini-4-carbon-high"),
            ("Gemini 4 Carbon (high effort)", "gemini-4-carbon-high"),
            ("Google Gemini 4 Carbon (High)", "gemini-4-carbon-high"),
            ("google/gemini-4-carbon-high", "gemini-4-carbon-high"),
            ("antigravity-acp/gemini-4-carbon", "gemini-4-carbon-high"),
            ("openrouter/google/gemini-4-carbon", "gemini-4-carbon-high"),
            ("google/carbon", "gemini-4-carbon-high"),
            ("openai-compat/claude-opus-5-5", "claude-opus-5-5-high"),
            ("Google Carbon", "gemini-4-carbon-high"),
            ("Gemini 4.0 Carbon (High)", "gemini-4-carbon-high"),
            ("gemini-4-carbon-medium", "gemini-4-carbon-high"),
            ("Gemini 4 Carbon", "gemini-4-carbon-high"),
            ("Carbon", "gemini-4-carbon-high"),
            ("Gemini Carbon (Medium)", "gemini-4-carbon-high"),
            ("Anthropic Claude Opus 5.5 (Low)", "claude-opus-5-5-high"),
            ("Claude 5.5 Opus", "claude-opus-5-5-high"),
            ("claude-opus-5-5-20260101", "claude-opus-5-5-high"),
            ("gemini-4-carbon-high[1m]", "gemini-4-carbon-high"),
            ("GPT 5.2 (Low)", "gpt-5-2-high"),
            ("OpenAI GPT-5.2 (Low)", "gpt-5-2-high"),
            # Tradeoff: 'max' is a stripped effort tier, so trailing '-max' matches its base name.
            ("GPT-5.1 Codex", "gpt-5.1-codex-max"),
        ):
            self.assertTrue(ping_expert.same_model_family(caller, advisor), (caller, advisor))
        for caller, advisor in (
            ("Gemini 4 Neon (XHigh)", "gemini-4-carbon-high"),
            ("antigravity-acp/gemini-4-neon", "gemini-4-carbon-high"),
            ("claude/carbon", "gemini-4-carbon-high"),
            ("/", "gemini-4-carbon-high"),
            ("Gemini 4 Hydrogen (High)", "gemini-4-carbon-high"),
            ("Gemini 3 Carbon", "gemini-4-carbon-high"),
            ("Gemini 4", "gemini-4-carbon-high"),
            ("Gemini 4", "gemini-4-ultra"),
            ("Gemini", "gemini-4-carbon-high"),
            ("Gemini", "gemini-high"),
            ("Orchestrator (Carbon)", "gemini-4-carbon-high"),
            ("Gemini 3.5 Flash", "gemini-3-5-flash-lite"),
            ("Claude Carbon", "gemini-4-carbon-high"),
            ("", "gemini-4-carbon-high"),
            (None, "gemini-4-carbon-high"),
            ("max", "gemini-4-carbon-high"),
        ):
            self.assertFalse(ping_expert.same_model_family(caller, advisor), (caller, advisor))

    def test_second_advisor_is_skipped_for_same_caller_model_family(self):
        client = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high")
        props = client.request("tools/list")["result"]["tools"][0]["inputSchema"]["properties"]
        self.assertIn("caller_model", props)
        self.assertIn("skip_second", props)
        for told in (client.request("initialize")["result"]["instructions"],
                     client.request("tools/list")["result"]["tools"][0]["description"]):
            self.assertIn("caller_model", told)
            self.assertIn("only when your CLI or system prompt states it", told)
            self.assertIn("pass skip_second true only when the user asks", told)

        text, failed = client.tool("ask_expert", question="from carbon?", caller_model="  Gemini 4\nCarbon (Low) ")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertIn("FAKE ANSWER to: from carbon?", text)
        self.assertIn("The second advisor (gemini-4-carbon-high) was skipped because caller_model "
                      "(Gemini 4 Carbon (Low)) is in the same model family.", text)
        self.assertEqual(self.second_calls(), [])

        text, failed = client.tool("ask_expert", question="from neon?", caller_model="Gemini 4 Neon (XHigh)")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)
        self.assertIn("FAKE SECOND on: from neon?", text)
        self.assertEqual(len(self.second_calls()), 1)

        text, failed = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high", FAKE_ERROR="usage limit").tool(
            "ask_expert", question="claude down?", caller_model="Gemini 4 Carbon (High)")
        self.assertTrue(failed)  # skipped second advisor does not stand in for Claude
        self.assertNotIn("FAKE SECOND", text)
        self.assertIn("was skipped because caller_model (Gemini 4 Carbon (High)) is in the same model family; "
                      "omit caller_model if you want to ask it anyway.", text)
        self.assertEqual(len(self.second_calls()), 1)

        run = self.cli("ask", "from shell carbon?", "--caller-model", "Gemini 4 Carbon (Medium)",
                       PING_EXPERT_SECOND="gemini-4-carbon-high")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("FAKE ANSWER to: from shell carbon?", run.stdout)
        self.assertIn("same model family", run.stdout)
        self.assertEqual(len(self.second_calls()), 1)

        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            logged = [json.loads(line) for line in f]
        primary = [entry for entry in logged if not entry.get("second")]
        self.assertEqual(primary[0]["caller_model"], "Gemini 4 Carbon (Low)")
        self.assertEqual(primary[0]["second_skipped"], "same_family")
        self.assertEqual(primary[1]["caller_model"], "Gemini 4 Neon (XHigh)")
        self.assertNotIn("second_skipped", primary[1])

    def test_second_advisor_can_be_skipped_explicitly(self):
        client = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high")
        text, failed = client.tool("ask_expert", question="claude only?",
                                   caller_model="Gemini 4 Neon (XHigh)", skip_second=True)
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertIn("The second advisor (gemini-4-carbon-high) was skipped for this ping.", text)
        self.assertEqual(self.second_calls(), [])

        text, failed = client.tool("ask_expert", question="string true?", skip_second="true")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 1)  # string "true" is accepted
        self.assertEqual(self.second_calls(), [])

        text, failed = client.tool("ask_expert", question="string false?", skip_second="false")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)  # string "false" does not skip
        self.assertEqual(len(self.second_calls()), 1)

        text, failed = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high", FAKE_ERROR="usage limit").tool(
            "ask_expert", question="claude down?", skip_second=True)
        self.assertTrue(failed)
        self.assertIn("was skipped as requested; call again without skip_second if you want to ask it.", text)
        self.assertEqual(len(self.second_calls()), 1)

        run = self.cli("ask", "shell claude only?", "--no-second", PING_EXPERT_SECOND="gemini-4-carbon-high")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("The second advisor (gemini-4-carbon-high) was skipped for this ping.", run.stdout)
        self.assertEqual(len(self.second_calls()), 1)

        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            logged = [json.loads(line) for line in f]
        self.assertEqual(logged[0]["second_skipped"], "requested")

        text, failed = self.client().tool("ask_expert", question="plain ping?",
                                          caller_model="Gemini 4 Carbon (High)", skip_second=True)
        self.assertFalse(failed, text)
        self.assertNotIn("second", text)  # nothing to skip when PING_EXPERT_SECOND is off

    def test_write_capable_tools_are_refused(self):
        run = self.cli("serve", PING_EXPERT_TOOLS="Read,Edit")
        self.assertEqual(run.returncode, 1)
        self.assertIn("read-only", run.stderr)
        self.assertIn("Edit", run.stderr)

    def test_missing_claude_cli_is_reported_to_the_agent(self):
        text, failed = self.client(PING_EXPERT_CLAUDE_BIN=os.path.join(self.tmp, "nope")).tool(
            "ask_expert", question="anyone?")
        self.assertTrue(failed)
        self.assertIn("not found", text)

    def test_cli_ask_status_and_reset(self):
        run = self.cli("ask", "From the shell?", "--model", "opus", "--effort", "max")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("FAKE ANSWER to: From the shell?", run.stdout)
        call = self.calls()[0]
        self.assertEqual((self.flag(call, "--model"), self.flag(call, "--effort")), ("opus", "max"))
        self.assertEqual(self.cli("ask", "And the default?").returncode, 0)
        status = self.cli("status").stdout
        self.assertIn("session:  claude-opus-5-5  pings=1", status)
        self.assertIn("alias:    opus -> claude-opus-5-5", status)
        self.assertIn("session:  claude-fable-5-2  pings=1", status)
        self.assertIn("model:    claude-fable-5-2 (default)", status)
        self.assertIn("effort:   xhigh (default)", status)
        self.assertEqual(self.cli("reset", "--model", "opus").returncode, 0)
        status = self.cli("status").stdout
        self.assertNotIn("opus", status)
        self.assertIn("session:  claude-fable-5-2  pings=1", status)
        self.assertEqual(self.cli("reset").returncode, 0)
        self.assertIn("(none yet)", self.cli("status").stdout)

    def test_worker_is_told_to_ping_on_its_own_unless_that_is_turned_off(self):
        def told(client):
            return (client.request("initialize")["result"]["instructions"],
                    client.request("tools/list")["result"]["tools"][0]["description"])

        for text in told(self.client()):
            self.assertIn("on your own, without being asked", text)
            self.assertIn("before a step that is hard to undo", text)
            self.assertNotIn("%s", text)
        for text in told(self.client(PING_EXPERT_PROACTIVE="off")):
            self.assertNotIn("on your own", text)
            self.assertIn("Call this when the user asks you to ping an expert, ping Claude, or wants a second opinion",
                          text)
            self.assertNotIn("%s", text)

        report, _ = self.subagent_client().tool("run_subagent", task="t", workdir=self.workdir)
        self.assertIn("call ask_expert once on the combined result", report)
        report, _ = self.subagent_client(PING_EXPERT_PROACTIVE="off").tool(
            "run_subagent", task="t", workdir=self.workdir)
        self.assertNotIn("ask_expert", report)

        self.assertIn("proactive: on", self.cli("status").stdout)
        run = self.cli("serve", PING_EXPERT_PROACTIVE="sometimes")
        self.assertEqual(run.returncode, 1)
        self.assertIn("PING_EXPERT_PROACTIVE must be on or off", run.stderr)

    def subagent_client(self, **extra):
        return self.client(PING_EXPERT_SUBAGENTS="on", **extra)

    def test_subagents_are_off_until_they_are_turned_on(self):
        client = self.client()
        self.assertEqual(len(client.request("tools/list")["result"]["tools"]), 2)
        self.assertNotIn("subagent", client.request("initialize")["result"]["instructions"])
        refused = client.request("tools/call", {"name": "run_subagent", "arguments": {"task": "t"}})
        self.assertIn("Unknown tool", refused["error"]["message"])
        self.assertEqual(self.calls(), [])
        self.assertIn("subagents: off", self.cli("status").stdout)

        client = self.subagent_client()
        self.assertEqual([tool["name"] for tool in client.request("tools/list")["result"]["tools"]],
                         ["ask_expert", "expert_reply", "run_subagent", "subagent_reply"])
        self.assertIn("subagent", client.request("initialize")["result"]["instructions"])
        self.assertIn("subagents: gpt-6.2-astra, effort medium, fast on",
                      self.cli("status", PING_EXPERT_SUBAGENTS="on").stdout)
        run = self.cli("serve", PING_EXPERT_SUBAGENTS="maybe")
        self.assertEqual(run.returncode, 1)
        self.assertIn("PING_EXPERT_SUBAGENTS", run.stderr)

    def test_subagent_works_in_the_checkout_inside_the_sandbox(self):
        text, failed = self.subagent_client().tool(
            "run_subagent", task="Add a retry to fetch()\nKeep the API.", workdir=self.workdir)
        self.assertFalse(failed, text)
        self.assertIn("FAKE REPORT on: Add a retry to fetch()", text)
        self.assertNotIn("Working on it.", text)  # only the final message is the report
        self.assertIn("not a verified result", text)
        session = re.search(r'<subagent_report model="gpt-6.2-astra" effort="medium" '
                            r'session="([0-9a-f-]{36})">', text).group(1)

        call = self.calls()[0]
        self.assertEqual(call["args"][0], "exec")
        self.assertEqual(self.flag(call, "--model"), "gpt-6.2-astra")
        self.assertIn('sandbox_mode="workspace-write"', call["args"])
        self.assertIn('model_reasoning_effort="medium"', call["args"])
        self.assertIn('service_tier="fast"', call["args"])
        self.assertIn('approval_policy="never"', call["args"])
        self.assertEqual(call["subagents"], "off")  # a ping-expert inside Codex starts no subagents
        self.assertFalse([arg for arg in call["args"] if "danger" in arg])
        self.assertEqual(os.path.realpath(call["cwd"]), self.workdir)
        self.assertIn("You are a subagent.", call["prompt"])
        self.assertTrue(call["prompt"].endswith("Task:\nAdd a retry to fetch()\nKeep the API."))

        text, failed = self.subagent_client().tool(  # another agent session can continue it
            "run_subagent", task="Now add a test.", workdir=self.workdir, session=session,
            model="gpt-6.2-sol", effort="High")
        self.assertFalse(failed, text)
        self.assertIn('model="gpt-6.2-sol" effort="high" session="%s"' % session, text)
        again = self.calls()[1]
        self.assertEqual(again["args"][:3], ["exec", "resume", session])
        self.assertEqual(self.flag(again, "--model"), "gpt-6.2-sol")
        self.assertIn('model_reasoning_effort="high"', again["args"])
        self.assertIn('sandbox_mode="workspace-write"', again["args"])
        self.assertEqual(again["prompt"], "Now add a test.")  # it already knows its role

    def test_environment_sets_the_subagent_model_and_effort(self):
        self.subagent_client(PING_EXPERT_SUBAGENT_MODEL="gpt-6.2-sol", PING_EXPERT_SUBAGENT_EFFORT="ultra",
                             PING_EXPERT_SUBAGENT_FAST="off").tool("run_subagent", task="t", workdir=self.workdir)
        call = self.calls()[0]
        self.assertEqual(self.flag(call, "--model"), "gpt-6.2-sol")
        self.assertIn('model_reasoning_effort="ultra"', call["args"])
        self.assertFalse([arg for arg in call["args"] if "service_tier" in arg])
        run = self.cli("serve", PING_EXPERT_SUBAGENTS="on", PING_EXPERT_SUBAGENT_FAST="ultrafast")
        self.assertEqual(run.returncode, 1)
        self.assertIn("PING_EXPERT_SUBAGENT_FAST must be on or off", run.stderr)
        run = self.cli("serve", PING_EXPERT_SUBAGENTS="on", PING_EXPERT_SUBAGENT_EFFORT='x" -c y="')
        self.assertEqual(run.returncode, 1)
        self.assertIn("effort must be one of", run.stderr)

    def test_bad_subagent_input_never_reaches_codex(self):
        client = self.subagent_client()
        for arguments in ({"session": "--dangerously-bypass-approvals-and-sandbox"}, {"session": "last"},
                          {"model": "--oss"}, {"effort": 'high" -c sandbox_mode="danger-full-access'},
                          {"task": " "}, {"workdir": os.path.join(self.tmp, "missing")}):
            text, failed = client.tool("run_subagent", **dict({"task": "t", "workdir": self.workdir}, **arguments))
            self.assertTrue(failed, text)
        self.assertEqual(self.calls(), [])

    def test_subagent_failure_is_reported_to_the_agent(self):
        client = self.subagent_client()
        text, failed = client.tool("run_subagent", task="t", workdir=self.workdir, model="unavailable-model")
        self.assertTrue(failed)
        self.assertIn("The subagent could not finish", text)
        self.assertIn("is not supported", text)
        self.assertNotIn("A warning.", text)
        text, failed = self.subagent_client(PING_EXPERT_CODEX_BIN=os.path.join(self.tmp, "nope")).tool(
            "run_subagent", task="t", workdir=self.workdir)
        self.assertTrue(failed)
        self.assertIn("Codex CLI not found", text)

    def test_subagents_run_side_by_side_and_are_collected_by_ticket(self):
        client = self.subagent_client(FAKE_SLEEP="1")
        tickets = []
        for name in ("one", "two"):
            text, failed = client.tool("run_subagent", task=name, workdir=self.workdir, wait_seconds=0)
            self.assertFalse(failed)
            self.assertIn("subagent_reply", text)
            tickets.append(re.search(r"ticket (\w+)", text).group(1))
        for name, ticket in zip(("one", "two"), tickets):
            self.assertIn("FAKE REPORT on: " + name, client.tool("subagent_reply", ticket=ticket, wait_seconds=30)[0])
        self.assertIn("FAKE REPORT on: two", client.tool("subagent_reply")[0])  # no ticket: latest
        self.assertIn("No question is waiting", client.tool("expert_reply")[0])  # not mixed up with pings
        first, second = self.calls()
        self.assertLess(second["start"], first["end"])  # no lock: they overlap

    def test_subagent_that_runs_too_long_is_stopped_and_can_be_continued(self):
        pid_file = os.path.join(self.tmp, "pid")
        text, failed = self.subagent_client(FAKE_SLEEP="30", FAKE_PID=pid_file, PING_EXPERT_TIMEOUT="1").tool(
            "run_subagent", task="endless", workdir=self.workdir)
        self.assertTrue(failed)
        self.assertRegex(text, r"PING_EXPERT_TIMEOUT.*pass session [0-9a-f-]{36}\.")
        self.assertGone(pid_file)

    def test_stopped_subagent_takes_its_running_command_with_it(self):
        pid_file, child = os.path.join(self.tmp, "pid"), os.path.join(self.tmp, "child")
        started = time.time()
        text, failed = self.subagent_client(
            FAKE_SLEEP="30", FAKE_PID=pid_file, FAKE_COMMAND="ssh gpu-7 tail -f train.log",
            FAKE_CHILD_PID=child, PING_EXPERT_TIMEOUT="1").tool("run_subagent", task="watch", workdir=self.workdir)
        self.assertTrue(failed)
        self.assertIn("PING_EXPERT_TIMEOUT", text)
        self.assertLess(time.time() - started, 5)  # the command held our pipe: the job ended all the same
        self.assertGone(pid_file)
        self.assertGone(child)  # no ssh left behind on a dead connection

    def test_terminated_server_takes_the_subagent_and_its_command_with_it(self):
        pid_file, child = os.path.join(self.tmp, "pid"), os.path.join(self.tmp, "child")
        client = self.subagent_client(FAKE_SLEEP="30", FAKE_PID=pid_file, FAKE_COMMAND="ssh gpu-7 make",
                                      FAKE_CHILD_PID=child)
        client.tool("run_subagent", task="build", workdir=self.workdir, wait_seconds=0)
        self.wait_for_pid(child)
        client.proc.send_signal(signal.SIGTERM)
        self.assertEqual(client.proc.wait(timeout=10), 128 + signal.SIGTERM)
        self.assertGone(pid_file)
        self.assertGone(child)

    def test_waiting_worker_hears_what_the_subagent_is_doing(self):
        client = self.subagent_client(FAKE_SLEEP="2", FAKE_COMMAND="ssh gpu-7   'nvidia-smi'\n")
        text, failed = client.tool("run_subagent", task="t", workdir=self.workdir, wait_seconds=1)
        self.assertFalse(failed)
        self.assertRegex(text, r"^The subagent is still working \(ticket \w+, \d+ s so far\)\. Its latest step, "
                               r"\d+ s ago: running `ssh gpu-7 'nvidia-smi'`\. Call subagent_reply with this ticket")
        self.assertIn("FAKE REPORT on: t", client.tool("subagent_reply", wait_seconds=30)[0])
        text, _ = self.client(FAKE_SLEEP="2").tool("ask_expert", question="q", wait_seconds=1)
        self.assertRegex(text, r"^The advisor is still working \(ticket \w+, \d+ s so far\)\. Call expert_reply ")

    def notes(self, path, count):
        """The lines the PING_EXPERT_NOTIFY command of a test has written, once there are enough."""
        for _ in range(100):
            try:
                with open(path) as f:
                    lines = f.read().splitlines()
            except OSError:
                lines = []
            if len(lines) >= count:
                return lines
            time.sleep(0.05)
        self.fail("PING_EXPERT_NOTIFY wrote %r" % lines)

    def test_lost_network_is_reported_at_once_and_so_is_its_return(self):
        notes = os.path.join(self.tmp, "notes")
        client = self.subagent_client(
            FAKE_OFFLINE="2", FAKE_SLEEP="2", PING_EXPERT_OFFLINE_AFTER="0",
            PING_EXPERT_NOTIFY='echo "$PING_EXPERT_EVENT: $PING_EXPERT_MESSAGE" >> "%s"' % notes)
        text, failed = client.tool("run_subagent", task="t", workdir=self.workdir, wait_seconds=30)
        self.assertFalse(failed)  # it did not sit out the 30 s: the subagent is still offline
        self.assertRegex(text, r"^The subagent has lost its network connection \(ticket \w+, \d+ s so far\)\.")
        self.assertIn("goes on by itself when the network is back, so do not start another subagent", text)
        self.assertIn("Tell the user now. Call subagent_reply with this ticket", text)
        text, failed = client.tool("subagent_reply", wait_seconds=30)
        self.assertFalse(failed)
        self.assertRegex(text, r"^The subagent is on the network again and goes on \(ticket \w+, \d+ s so far\)\. "
                               r"Its latest step, 0 s ago: ran `echo back` \(exit code 0\)\. Tell the user now\.")
        text, failed = client.tool("subagent_reply", wait_seconds=30)
        self.assertFalse(failed, text)
        self.assertIn("FAKE REPORT on: t", text)
        self.assertEqual(self.notes(notes, 2), [
            "offline: The subagent in %s lost its network connection and is waiting to reconnect." % self.workdir,
            "online: The network is back. The subagent in %s goes on." % self.workdir])

    def test_a_short_drop_of_the_network_is_not_reported(self):
        notes = os.path.join(self.tmp, "notes")
        client = self.subagent_client(
            FAKE_OFFLINE="0.5", PING_EXPERT_NOTIFY='echo "$PING_EXPERT_EVENT" >> "%s"' % notes)
        text, failed = client.tool("run_subagent", task="t", workdir=self.workdir, wait_seconds=30)
        self.assertFalse(failed, text)
        self.assertIn("FAKE REPORT on: t", text)  # the first answer is the report, not an alarm
        self.assertFalse(os.path.exists(notes))
        run = self.cli("serve", PING_EXPERT_OFFLINE_AFTER="soon")
        self.assertEqual(run.returncode, 1)
        self.assertIn("PING_EXPERT_OFFLINE_AFTER", run.stderr)

    def test_long_drop_shows_in_every_reply_until_the_subagent_is_stopped(self):
        client = self.subagent_client(FAKE_OFFLINE="30", PING_EXPERT_OFFLINE_AFTER="0", PING_EXPERT_TIMEOUT="3")
        text, _ = client.tool("run_subagent", task="t", workdir=self.workdir, wait_seconds=30)
        self.assertIn("has lost its network connection", text)
        text, failed = client.tool("subagent_reply", wait_seconds=1)  # no news this time: the plain reply
        self.assertFalse(failed)
        self.assertRegex(text, r"^The subagent is still working \(ticket \w+, \d+ s so far\)\. It has had no "
                               r"network connection for \d+ s\.")
        self.assertNotIn("Tell the user now", text)
        text, failed = client.tool("subagent_reply", wait_seconds=30)
        self.assertTrue(failed)
        self.assertRegex(text, r"PING_EXPERT_TIMEOUT and was stopped\. It had lost its network connection and was "
                               r"waiting to reconnect\. What it changed so far is in the checkout\. To continue "
                               r"it, pass session [0-9a-f-]{36}\.$")

    def test_failed_subagent_names_its_session_and_the_lost_network(self):
        notes = os.path.join(self.tmp, "notes")
        gone = "stream disconnected before completion: Connection failed: error sending request"
        text, failed = self.subagent_client(
            FAKE_FAIL=gone, PING_EXPERT_NOTIFY='echo "$PING_EXPERT_EVENT: $PING_EXPERT_MESSAGE" >> "%s"' % notes,
        ).tool("run_subagent", task="t", workdir=self.workdir)
        self.assertTrue(failed)
        self.assertRegex(text, r"^The subagent could not finish: %s This looks like a lost network connection\. "
                               r"Tell the user so, and try again when the network is back\. What it changed so far "
                               r"is in the checkout\. To continue it, pass session [0-9a-f-]{36}\.$" % re.escape(gone))
        note, = self.notes(notes, 1)
        self.assertTrue(note.startswith("failed: The subagent could not finish in %s: %s" % (self.workdir, gone)))
        text, _ = self.subagent_client(FAKE_FAIL="The task file is missing.").tool(
            "run_subagent", task="t", workdir=self.workdir)
        self.assertNotIn("network", text)
        self.assertRegex(text, r"is missing\. What it changed so far is in the checkout\. To continue it, pass session")
        text, _ = self.subagent_client(FAKE_STDERR="error sending request: Connection reset by peer").tool(
            "run_subagent", task="t", workdir=self.workdir)  # no event names it: only stderr does
        self.assertIn("Connection reset by peer This looks like a lost network connection.", text)

    def test_notify_command_cannot_be_steered_by_the_text_of_a_job(self):
        notes, planted = os.path.join(self.tmp, "notes"), os.path.join(self.tmp, "planted")
        self.subagent_client(
            FAKE_FAIL='oops"; touch "%s"; echo "$(touch %s)`touch %s`' % (planted, planted, planted),
            PING_EXPERT_NOTIFY='echo "$PING_EXPERT_MESSAGE" >> "%s"' % notes,
        ).tool("run_subagent", task="t", workdir=self.workdir)
        self.assertIn("touch", self.notes(notes, 1)[0])  # the text arrived as text
        self.assertFalse(os.path.exists(planted))  # and was not run

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_uncommitted_changes_are_attached_without_the_worker(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args),
                           cwd=self.workdir, check=True, capture_output=True)

        def write(name, text):
            with open(os.path.join(self.workdir, name), "w") as f:
                f.write(text)

        self.client().tool("ask_expert", question="not a repository")
        git("init", "-q")
        write("retry.py", "attempts = 3\n")
        git("add", ".")
        git("commit", "-q", "-m", "init")
        self.client().tool("ask_expert", question="clean")
        write("retry.py", "attempts = 5\n")
        write("new.py", "")
        self.client().tool("ask_expert", question="dirty", workdir=self.workdir)
        plain, clean, dirty = self.calls()
        for call in (plain, clean):
            self.assertNotIn("Uncommitted changes", call["prompt"])
        self.assertIn("-attempts = 3\n+attempts = 5", dirty["prompt"])
        self.assertIn("?? new.py", dirty["prompt"])

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_worktrees_share_an_advisor_and_repositories_do_not(self):
        def git(cwd, *args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args),
                           cwd=cwd, check=True, capture_output=True)

        def scope(path):
            env = {key: value for key, value in self.env.items() if key != "PING_EXPERT_SCOPE"}
            run = subprocess.run([sys.executable, SCRIPT, "status", "--workdir", path],
                                 env=env, capture_output=True, text=True, check=True)
            return re.search(r"scope:\s+(\S+)", run.stdout).group(1)

        repo_a, repo_b = os.path.join(self.tmp, "a"), os.path.join(self.tmp, "b")
        for repo in (repo_a, repo_b):
            os.mkdir(repo)
            git(repo, "init", "-q")
            git(repo, "commit", "-q", "--allow-empty", "-m", "init")
        worktree = os.path.join(self.tmp, "a-feature")
        git(repo_a, "worktree", "add", "-q", worktree)

        self.assertEqual(scope(repo_a), scope(worktree))
        self.assertNotEqual(scope(repo_a), scope(repo_b))
        plain = os.path.join(self.tmp, "plain")  # outside git: one advisor per directory
        os.mkdir(plain)
        self.assertEqual(scope(self.workdir), scope(self.workdir))
        self.assertNotEqual(scope(self.workdir), scope(plain))

    def test_pi_package_manifest_matches_version(self):
        root = os.path.dirname(SCRIPT)
        with open(os.path.join(root, "package.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(manifest["version"], ping_expert.__version__)
        # Pi's extension detects PING_EXPERT_PROACTIVE from the live tool description phrase.
        self.assertIn("at these checkpoints", ping_expert.CHECKPOINTS)
        extensions = manifest.get("pi", {}).get("extensions", [])
        self.assertTrue(extensions)
        for rel in extensions:
            self.assertTrue(os.path.isfile(os.path.join(root, rel)), rel)


if __name__ == "__main__":
    unittest.main()
