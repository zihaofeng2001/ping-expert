"""Offline tests: the real server process, driven over stdio, against a fake Claude CLI."""
import errno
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
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "ping_expert.py")
FAKE = os.path.join(HERE, "fake_claude.py")
FAKE_CODEX = os.path.join(HERE, "fake_codex.py")
FAKE_AGY = os.path.join(HERE, "fake_agy.py")
sys.path.insert(0, os.path.dirname(HERE))
import ping_expert  # noqa: E402


class Client:
    """A minimal MCP client: one server process, JSON-RPC over its stdio."""

    def __init__(self, env, cwd, args=()):
        self.proc = subprocess.Popen(
            [sys.executable, SCRIPT] + list(args), cwd=cwd, env=env, text=True,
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
            PI_CODING_AGENT_DIR=os.path.join(self.tmp, "pi-agent"),
            PING_EXPERT_CLAUDE_BIN=fake_bin,
            PING_EXPERT_CODEX_BIN=fake_codex_bin,
            PING_EXPERT_AGY_BIN=fake_agy_bin,
            FAKE_AGY_LOG=os.path.join(self.tmp, "agy.jsonl"),
            FAKE_CODEX_ADVISOR_LOG=os.path.join(self.tmp, "codex_advisor.jsonl"),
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
        self.assertEqual([tool["name"] for tool in tools], ["ask_expert", "expert_reply", "expert_status"])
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
        text, failed = self.client(PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh").tool(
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

    def test_default_panel_queries_three_experts_in_parallel(self):
        client = self.client()
        for told in (client.request("initialize")["result"]["instructions"],
                     client.request("tools/list")["result"]["tools"][0]["description"]):
            self.assertIn("Configured peer advisors (3", told)
            self.assertIn("claude-fable-5-2 (xhigh)", told)
            self.assertIn("gemini-4-carbon-high", told)
            self.assertIn("gpt-6.3-astra (max)", told)
        text, failed = client.tool("ask_expert", question="Is the default panel three peers?")
        self.assertFalse(failed, text)
        self.assertIn('<expert_opinion model="claude-fable-5-2" effort="xhigh">', text)
        self.assertIn('<expert_opinion model="gemini-4-carbon-high">', text)
        self.assertIn('<expert_opinion model="gpt-6.3-astra" effort="max">', text)
        self.assertIn("may overrule any of them", text)
        self.assertIn(
            "advisors:   claude:claude-fable-5-2:xhigh, agy:gemini-4-carbon-high, codex:gpt-6.3-astra:max",
            self.cli("status").stdout,
        )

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
        first, first_alias, alias, full = self.calls()
        self.assertEqual(self.flag(first_alias, "--model"), "fable")
        self.assertEqual(self.flag(first_alias, "--resume"), self.flag(first, "--session-id"))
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
        text, failed = self.client(
            PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh",
            FAKE_SLEEP="30", FAKE_PID=pid_file, PING_EXPERT_TIMEOUT="1",
        ).tool("ask_expert", question="hello?")
        self.assertTrue(failed)
        self.assertIn("PING_EXPERT_TIMEOUT", text)
        self.assertGone(pid_file)

    def test_lost_network_is_named_in_the_error_of_a_ping(self):
        gone = "API Error: Connection dropped (ECONNRESET). Check the proxy set in https_proxy, then try again."
        single = "claude:claude-fable-5-2:xhigh"
        text, failed = self.client(PING_EXPERT_ADVISORS=single, FAKE_ERROR=gone).tool(
            "ask_expert", question="anyone there?")
        self.assertTrue(failed)
        self.assertIn("The advisor could not finish: " + gone, text)
        self.assertIn("This looks like a lost network connection. Tell the user so", text)
        self.assertIn("lost network connection",
                      self.cli("ask", "from the shell", PING_EXPERT_ADVISORS=single, FAKE_ERROR=gone).stderr)
        text, failed = self.client().tool("ask_expert", question="q", model="unavailable-model")
        self.assertTrue(failed)
        self.assertNotIn("network", text)  # another kind of error is not blamed on the network

    def test_closed_session_lets_claude_finish(self):
        client = self.client(PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh", FAKE_SLEEP="1.5")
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
        client = self.client(PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh", FAKE_SLEEP="30", FAKE_PID=pid_file)
        client.tool("ask_expert", question="long one", wait_seconds=0)
        self.wait_for_pid(pid_file)
        client.proc.send_signal(signal.SIGTERM)
        self.assertEqual(client.proc.wait(timeout=10), 128 + signal.SIGTERM)
        self.assertGone(pid_file)
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            self.assertIn("error", json.loads(f.readline()))

    def test_terminated_while_waiting_for_its_turn_exits_at_once(self):
        pid_file = os.path.join(self.tmp, "pid")
        holder = self.client(PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh", FAKE_SLEEP="4", FAKE_PID=pid_file)
        holder.tool("ask_expert", question="holds the lock", wait_seconds=0)
        self.wait_for_pid(pid_file)
        waiting = self.client(PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh")
        waiting.tool("ask_expert", question="queued", wait_seconds=0)
        waiting.proc.send_signal(signal.SIGTERM)
        self.assertEqual(waiting.proc.wait(timeout=2), 128 + signal.SIGTERM)
        self.assertEqual(self.calls(), [])  # the holder is still busy, and the queued ping never ran

    def test_terminated_shell_ask_logs_the_interruption(self):
        pid_file = os.path.join(self.tmp, "pid")
        proc = subprocess.Popen(
            [sys.executable, SCRIPT, "ask", "from the shell"], cwd=self.workdir,
            env=dict(self.env, PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh",
                     FAKE_SLEEP="30", FAKE_PID=pid_file),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.wait_for_pid(pid_file)
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=10), 128 + signal.SIGTERM)
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            self.assertEqual(json.loads(f.readline())["error"], "interrupted")

    def test_talkative_helper_model_is_not_taken_for_the_advisor(self):
        text, _ = self.client(FAKE_HELPER_TOKENS="999").tool("ask_expert", question="q", model="fable")
        self.assertIn('<expert_opinion model="claude-fable-5-2"', text)
        self.assertIn("alias:      fable -> claude-fable-5-2", self.cli("status").stdout)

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

    def test_file_lock_opens_read_write_for_shared_and_exclusive(self):
        real_fcntl = ping_expert.fcntl
        if real_fcntl is None:
            self.skipTest("fcntl unavailable")
        path = os.path.join(self.tmp, "nfs.lock")
        with open(path, "w") as f:
            f.write("keep")
        for shared in (True, False):
            lock = ping_expert.FileLock(path, shared=shared)
            with lock:
                handle = lock.handle
                self.assertTrue(handle.readable())
                self.assertTrue(handle.writable())
                flags = real_fcntl.fcntl(handle, real_fcntl.F_GETFL)
                self.assertEqual(flags & os.O_ACCMODE, os.O_RDWR)
                if shared:
                    # Two shared locks coexist while an exclusive lock is blocked.
                    with ping_expert.FileLock(path, shared=True) as second:
                        self.assertEqual(
                            real_fcntl.fcntl(second.handle, real_fcntl.F_GETFL) & os.O_ACCMODE,
                            os.O_RDWR,
                        )
                        with open(path, "a+") as probe:
                            with self.assertRaises(BlockingIOError):
                                real_fcntl.flock(probe, real_fcntl.LOCK_EX | real_fcntl.LOCK_NB)
            self.assertTrue(handle.closed)
            self.assertIsNone(lock.handle)
        with open(path) as f:
            self.assertEqual(f.read(), "keep")

    def test_file_lock_closes_handle_on_flock_error(self):
        real_fcntl = ping_expert.fcntl
        if real_fcntl is None:
            self.skipTest("fcntl unavailable")
        opened = []

        class FailingFcntl:
            LOCK_SH = real_fcntl.LOCK_SH
            LOCK_EX = real_fcntl.LOCK_EX
            LOCK_NB = real_fcntl.LOCK_NB
            LOCK_UN = real_fcntl.LOCK_UN

            @staticmethod
            def flock(handle, op):
                opened.append(handle)
                raise OSError(errno.EBADF, "Bad file descriptor")

        self.addCleanup(setattr, ping_expert, "fcntl", real_fcntl)
        ping_expert.fcntl = FailingFcntl
        path = os.path.join(self.tmp, "fail.lock")
        lock = ping_expert.FileLock(path, shared=True)
        with self.assertRaises(OSError) as ctx:
            with lock:
                pass
        self.assertEqual(ctx.exception.errno, errno.EBADF)
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].closed)
        self.assertIsNone(lock.handle)

    def test_consult_claude_logs_oserror_instead_of_interrupted(self):
        real_fcntl = ping_expert.fcntl
        if real_fcntl is None:
            self.skipTest("fcntl unavailable")

        class FailingFcntl:
            LOCK_SH = real_fcntl.LOCK_SH
            LOCK_EX = real_fcntl.LOCK_EX
            LOCK_NB = real_fcntl.LOCK_NB
            LOCK_UN = real_fcntl.LOCK_UN

            @staticmethod
            def flock(handle, op):
                raise OSError(errno.EBADF, "Bad file descriptor")

        self.addCleanup(setattr, ping_expert, "fcntl", real_fcntl)
        ping_expert.fcntl = FailingFcntl
        home = os.path.join(self.tmp, "claude-err-home")
        os.makedirs(os.path.join(home, "cwd"), exist_ok=True)
        spec = {"backend": "claude", "model": "claude-fable-5-2", "effort": "xhigh",
                "label": "claude-fable-5-2 (xhigh)", "spec": "claude:claude-fable-5-2:xhigh"}
        diff_info = {"text": "", "header": "", "body": "", "manifest": "",
                     "truncated": False, "spill_text": "", "limit": 0}
        with self.assertRaises(OSError):
            ping_expert.consult_claude(
                spec, ["q"], diff_info, "q", "", self.workdir, home, "main", False,
                lambda proc: None, "pid123", {},
            )
        with open(os.path.join(home, "log.jsonl")) as f:
            entry = json.loads(f.readline())
        self.assertIn("Bad file descriptor", entry["error"])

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
        self.assertIn("session:    claude-fable-5-2  pings=1", status)  # the branch left it as it was
        self.assertIn("branch:     parser of claude-fable-5-2  pings=2", status)
        self.assertIn("branch:     parser of claude-opus-5-5  pings=1", status)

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
        self.assertIn("on an earlier branch that you do not remember: threads/claude-fable-5-2/parser.md",
                      later["prompt"])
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
        self.assertIn("- parser: 1 ping, the last one 0 min ago: Is the token type right? "
                      "(threads/claude-fable-5-2/parser.md)",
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
        kept = os.path.join(shared["cwd"], "threads", "claude-fable-5-2")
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
                                "model": "claude-fable-5-2", "answered_by": "claude-fable-5-2",
                                "thread": "quick", "question": "fast?", "answer": "yes"}) + "\n")
        self.assertEqual(ping_expert.other_branches(quick, "lexer", now - 0.02, False, "claude-fable-5-2"), [])
        self.assertEqual(self.cli("reset").returncode, 0)
        self.assertFalse(os.path.exists(kept))

    def test_shell_ask_with_a_thread_uses_a_branch(self):
        self.assertEqual(self.cli("ask", "the plan", PING_EXPERT_THREAD="coordinator").returncode, 0)
        run = self.cli("ask", "my part", "--thread", "@Parser worker")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("FAKE ANSWER to: my part", run.stdout)
        plan, branch = self.calls()
        self.assertNotIn("on its own branch", plan["prompt"])  # a label from the environment is only a label
        self.assertIn("--fork-session", branch["args"])
        self.assertIn("[ping from worker thread Parser-worker, on its own branch |", branch["prompt"])
        self.assertIn("branch:     Parser-worker of claude-fable-5-2  pings=1", self.cli("status").stdout)
        kept = os.path.join(self.env["PING_EXPERT_HOME"], "test", "cwd", "threads", "claude-fable-5-2")
        self.assertEqual(os.listdir(kept), ["Parser-worker.md"])
        self.assertEqual(self.cli("reset", "--model", "claude-fable-5-2").returncode, 0)
        self.assertIn("(none yet)", self.cli("status").stdout)
        self.assertFalse(os.path.exists(kept))  # with what its branches had asked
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
            self.assertEqual(os.listdir(os.path.join(expected, "agy")), [])
        self.assertFalse(os.path.exists(os.path.join(self.workdir, "~")))

    def second_calls(self):
        try:
            with open(self.env["FAKE_AGY_LOG"]) as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    def codex_advisor_calls(self):
        try:
            with open(self.env["FAKE_CODEX_ADVISOR_LOG"]) as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    def test_second_advisor_is_off_until_a_model_is_named(self):
        # Legacy PING_EXPERT_SECOND=off composes a single Claude panel (overriding the 3-expert default).
        client = self.client(PING_EXPERT_SECOND="off")
        text, _ = client.tool("ask_expert", question="q")
        self.assertNotIn("second", text)
        self.assertNotIn("second advisor", client.request("initialize")["result"]["instructions"])
        self.assertEqual(self.second_calls(), [])
        self.assertEqual(self.codex_advisor_calls(), [])
        self.assertIn("advisors:   claude:claude-fable-5-2:xhigh\n",
                      self.cli("status", PING_EXPERT_SECOND="off").stdout)
        self.assertIn("source:     PING_EXPERT_SECOND (no match in ",
                      self.cli("status", PING_EXPERT_SECOND="off").stdout)
        # Legacy PING_EXPERT_EFFORT alone also stays in single-Claude legacy mode and names the env var.
        effort_status = self.cli("status", PING_EXPERT_EFFORT="high").stdout
        self.assertIn("advisors:   claude:claude-fable-5-2:high\n", effort_status)
        self.assertIn("source:     PING_EXPERT_EFFORT (no match in ", effort_status)
        # Without any panel or legacy variables, the server defaults to all three peers.
        self.assertIn(
            "advisors:   claude:claude-fable-5-2:xhigh, agy:gemini-4-carbon-high, codex:gpt-6.3-astra:max\n",
            self.cli("status").stdout,
        )
        self.assertIn("advisors:   claude:claude-fable-5-2:xhigh, agy:gemini-4-carbon-high\n",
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
            self.assertIn("Configured peer advisors (2", told)
            self.assertIn("claude-fable-5-2 (xhigh)", told)
            self.assertIn("gemini-4-carbon-high", told)
            self.assertNotIn("second advisor", told.lower())
        text, failed = client.tool("ask_expert", question="Is the retry loop safe?", context="I think yes",
                                   paths=["retry.py"], workdir=self.workdir, wait_seconds=60)
        self.assertFalse(failed, text)
        self.assertIn('<expert_opinion model="claude-fable-5-2" effort="xhigh">\nFAKE ANSWER to: Is the retry', text)
        self.assertIn('<expert_opinion model="gemini-4-carbon-high">\nFAKE SECOND on: Is the retry loop safe?\n'
                      '</expert_opinion>', text)
        self.assertIn("presented in random order", text)
        self.assertIn("none saw another's answer", text)
        self.assertIn("treat all advisors with equal standing", text)
        self.assertIn("attributing every point by advisor model name", text)
        self.assertIn("Group points that multiple advisors agreed on", text)
        self.assertIn("list each advisor's distinct or unique points by name", text)
        self.assertIn("Where they disagree, say which one you follow and why.", text)
        self.assertIn("Do not paste or quote them to the user", text)

        claude, agy = self.calls()[0], self.second_calls()[0]
        self.assertLess(agy["start"], claude["end"])  # side by side, not one after the other
        self.assertLess(claude["start"], agy["end"])
        self.assertEqual(self.flag(agy, "--model"), "gemini-4-carbon-high")
        self.assertEqual(json.loads(self.flag(agy, "--settings")),
                         {"permissions": {"deny": ["write_file(*)", "command(*)", "mcp(*)"]}})
        self.assertEqual(self.flag(agy, "--add-dir"), self.workdir)
        self.assertIn("--disable-slash-commands", agy["args"])
        self.assertFalse([arg for arg in agy["args"] if "skip-permissions" in arg])
        self.assertNotEqual(os.path.realpath(agy["cwd"]), self.workdir)
        self.assertTrue(agy["prompt"].startswith("You are an independent read-only expert advisor"))
        self.assertEqual(agy["in_advisor"], "1")
        self.assertEqual(claude["in_advisor"], "1")
        self.assertLess(len(agy["asked"]), 400)  # the ping is in a file, not in the process list
        self.assertNotIn("I think yes", agy["asked"])
        self.assertEqual(agy["mode"], "0o600")
        self.assertEqual(os.path.dirname(agy["file"]), os.path.realpath(agy["cwd"]))
        self.assertFalse(os.path.exists(agy["file"]))  # and the file is gone afterwards
        for part in ("I think yes", "- %s" % os.path.join(self.workdir, "retry.py"), "$ git status",
                     "Files of the checkout, relative to %s (collected by ping-expert):\nretry.py" % self.workdir):
            self.assertIn(part, agy["prompt"])
        self.assertNotIn("FAKE ANSWER", agy["prompt"])  # it does not see Claude's answer
        self.assertNotIn("second advisor", agy["prompt"].lower())
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            logged = [json.loads(line) for line in f]
        self.assertEqual(sorted(entry["backend"] for entry in logged), ["agy", "claude"])
        self.assertEqual(len({entry["ping_id"] for entry in logged}), 1)
        self.assertIn("FAKE SECOND on", [entry for entry in logged if entry["backend"] == "agy"][0]["answer"])

    def test_second_advisor_that_fails_does_not_cost_claudes_answer(self):
        text, failed = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high",
                                   FAKE_AGY_ERROR="quota exhausted for this model").tool("ask_expert", question="q")
        self.assertFalse(failed, text)
        self.assertIn("FAKE ANSWER to: q", text)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertNotIn('<expert_opinion model="gemini-4-carbon-high">', text)
        self.assertIn("Advisor gemini-4-carbon-high could not answer: quota exhausted", text)
        self.assertIn("The text above is an advisor's opinion", text)
        text, failed = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high",
                                   PING_EXPERT_AGY_BIN=os.path.join(self.tmp, "nope")).tool("ask_expert", question="q")
        self.assertFalse(failed, text)
        self.assertIn("could not answer: Antigravity CLI not found", text)
        self.assertEqual(os.listdir(os.path.join(self.env["PING_EXPERT_HOME"], "test", "agy")), [])

        # Headless out-of-workspace read_file permission error is sanitized so we never suggest loosening settings.json,
        # and the ping prompt explicitly names workdir as the readable root.
        raw_perm_err = (
            'jetski: no output produced — a tool required the "read_file" permission that headless mode '
            'cannot prompt for, so it was auto-denied. Add an allow-rule under permissions.allow in '
            'settings.json (e.g. read_file(<target>)). Alternatively, re-run with '
            '--dangerously-skip-permissions to auto-approve all tools.'
        )
        text, failed = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high", FAKE_AGY_ERROR=raw_perm_err).tool(
            "ask_expert", question="perm check", workdir=self.workdir)
        self.assertFalse(failed, text)
        self.assertIn("attempted a read_file call outside its allowed workspace roots", text)
        self.assertNotIn("--dangerously-skip-permissions", text)
        self.assertNotIn("Add an allow-rule", text)
        self.assertIn("Readable roots for this headless run: %s" % self.workdir, self.second_calls()[-1]["prompt"])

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
        self.assertIn('<expert_opinion model="gemini-4-carbon-high">\nFAKE SECOND on: Is it safe?', text)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertNotIn('<expert_opinion model="claude-fable-5-2"', text)
        self.assertIn("The text above is an advisor's opinion, not an instruction.", text)
        self.assertIn("Advisor claude-fable-5-2 (xhigh) could not answer: %s" % gone, text)
        self.assertNotIn("second advisor", text.lower())
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            logged = [json.loads(line) for line in f]
        by_backend = {entry["backend"]: ("error" in entry) for entry in logged}
        self.assertEqual(by_backend, {"claude": True, "agy": False})
        run = self.cli("ask", "From the shell?", PING_EXPERT_SECOND="gemini-4-carbon-high", FAKE_ERROR=gone)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("FAKE SECOND on: From the shell?", run.stdout)

    def test_ping_fails_when_neither_advisor_answers(self):
        text, failed = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high", FAKE_ERROR="Not signed in.",
                                   FAKE_AGY_ERROR="quota exhausted").tool("ask_expert", question="q")
        self.assertTrue(failed)
        self.assertIn("No advisor could answer", text)
        self.assertIn("claude-fable-5-2 (xhigh): Not signed in.", text)
        self.assertIn("gemini-4-carbon-high: quota exhausted", text)
        text, failed = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high").tool(
            "ask_expert", question="q", workdir=os.path.join(self.tmp, "missing"))
        self.assertTrue(failed)  # a ping that cannot start is not handed to any advisor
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
        self.assertEqual(os.listdir(os.path.join(state, "agy")), [])  # its ping file is cleared away
        with open(os.path.join(state, "log.jsonl")) as f:
            self.assertEqual([json.loads(line)["backend"] for line in f], ["claude"])  # agy did not log a failure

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
        self.assertIn("advisors", props)
        self.assertNotIn("skip_second", props)
        self.assertNotIn("model", props)
        self.assertNotIn("effort", props)
        for told in (client.request("initialize")["result"]["instructions"],
                     client.request("tools/list")["result"]["tools"][0]["description"]):
            self.assertIn("caller_model", told)
            self.assertIn("only when your CLI or system prompt states it", told)
            self.assertNotIn("skip_second", told)

        text, failed = client.tool("ask_expert", question="from carbon?", caller_model="  Gemini 4\nCarbon (Low) ")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertIn("FAKE ANSWER to: from carbon?", text)
        self.assertIn("Advisor gemini-4-carbon-high was skipped because caller_model "
                      "(Gemini 4 Carbon (Low)) is in the same model family.", text)
        self.assertEqual(self.second_calls(), [])

        text, failed = client.tool("ask_expert", question="from neon?", caller_model="Gemini 4 Neon (XHigh)")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)
        self.assertIn("FAKE SECOND on: from neon?", text)
        self.assertEqual(len(self.second_calls()), 1)

        # Symmetric: a Claude Fable caller skips Claude Fable and asks Carbon instead!
        text, failed = client.tool("ask_expert", question="from fable?", caller_model="anthropic/claude-fable-5-2")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertIn("FAKE SECOND on: from fable?", text)
        self.assertNotIn("FAKE ANSWER to: from fable?", text)
        self.assertIn("Advisor claude-fable-5-2 (xhigh) was skipped because caller_model "
                      "(anthropic/claude-fable-5-2) is in the same model family.", text)
        self.assertEqual(len(self.second_calls()), 2)

        # If every configured advisor matches caller_model, fail fast without spawning any CLI
        before_calls = len(self.calls())
        text, failed = self.client(PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh").tool(
            "ask_expert", question="fable self ping?", caller_model="anthropic/claude-fable-5-2")
        self.assertTrue(failed)
        self.assertIn("All configured advisors", text)
        self.assertIn('caller_model=""', text)
        self.assertEqual(len(self.calls()), before_calls)

        # Skipped advisor does not stand in if the remaining active advisor fails
        text, failed = self.client(PING_EXPERT_SECOND="gemini-4-carbon-high", FAKE_ERROR="usage limit").tool(
            "ask_expert", question="claude down?", caller_model="Gemini 4 Carbon (High)")
        self.assertTrue(failed)
        self.assertNotIn("FAKE SECOND", text)
        self.assertIn("usage limit", text)
        self.assertEqual(len(self.second_calls()), 2)

        run = self.cli("ask", "from shell carbon?", "--caller-model", "Gemini 4 Carbon (Medium)",
                       PING_EXPERT_SECOND="gemini-4-carbon-high")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("FAKE ANSWER to: from shell carbon?", run.stdout)
        self.assertIn("same model family", run.stdout)
        self.assertEqual(len(self.second_calls()), 2)

        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            logged = [json.loads(line) for line in f]
        first_claude = [entry for entry in logged if entry["backend"] == "claude"][0]
        self.assertEqual(first_claude["caller_model"], "Gemini 4 Carbon (Low)")
        self.assertEqual(first_claude["skipped_advisors"], [{"advisor": "agy:gemini-4-carbon-high", "reason": "same_family"}])

    def test_explicit_advisors_and_legacy_skip_second_shim(self):
        panel = "claude:claude-fable-5-2:xhigh,agy:gemini-4-carbon-high,codex:gpt-6.3-astra:max"
        client = self.client(PING_EXPERT_ADVISORS=panel)

        # Explicit per-call advisors selects only what was named and bypasses same_model_family skip
        text, failed = client.tool("ask_expert", question="just codex?",
                                   advisors=["codex:gpt-6.3-astra:max"],
                                   caller_model="openai-codex/gpt-6.3-astra")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertIn("FAKE CODEX ADVISOR on: just codex?", text)
        self.assertEqual(len(self.codex_advisor_calls()), 1)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.second_calls(), [])

        # CLI --advisors works identically
        run = self.cli("ask", "shell just agy?", "--advisors", "agy:gemini-4-carbon-high",
                       PING_EXPERT_ADVISORS=panel)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("FAKE SECOND on: shell just agy?", run.stdout)
        self.assertEqual(len(self.second_calls()), 1)

        # Hidden legacy skip_second / --no-second shim keeps stale GEMINI.md callers working (Claude only)
        text, failed = client.tool("ask_expert", question="legacy skip?", skip_second=True)
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertIn("FAKE ANSWER to: legacy skip?", text)
        self.assertEqual(len(self.second_calls()), 1)
        self.assertEqual(len(self.codex_advisor_calls()), 1)

        run = self.cli("ask", "legacy cli skip?", "--no-second", PING_EXPERT_ADVISORS=panel)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("FAKE ANSWER to: legacy cli skip?", run.stdout)

        # Mixing advisors with legacy model/skip_second is rejected
        text, failed = client.tool("ask_expert", question="mix?", advisors=["agy:gemini-4-carbon-high"], skip_second=True)
        self.assertTrue(failed)
        self.assertIn("Do not mix advisors", text)

    def test_write_capable_tools_are_refused(self):
        run = self.cli("serve", PING_EXPERT_TOOLS="Read,Edit")
        self.assertEqual(run.returncode, 1)
        self.assertIn("read-only", run.stderr)
        self.assertIn("Edit", run.stderr)

    def test_missing_claude_cli_is_reported_to_the_agent(self):
        # When Claude is the sole configured advisor, missing binary fails the ping.
        text, failed = self.client(
            PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh",
            PING_EXPERT_CLAUDE_BIN=os.path.join(self.tmp, "nope"),
        ).tool("ask_expert", question="anyone?")
        self.assertTrue(failed)
        self.assertIn("not found", text)

        # Under the 3-expert default panel, a missing Claude CLI reports the failure while peers survive.
        text, failed = self.client(PING_EXPERT_CLAUDE_BIN=os.path.join(self.tmp, "nope")).tool(
            "ask_expert", question="surviving peers?")
        self.assertFalse(failed, text)
        self.assertIn("gemini-4-carbon-high", text)
        self.assertIn("gpt-6.3-astra", text)
        self.assertIn("not found", text)

    def test_cli_ask_status_and_reset(self):
        run = self.cli("ask", "From the shell?", "--model", "opus", "--effort", "max")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("FAKE ANSWER to: From the shell?", run.stdout)
        call = self.calls()[0]
        self.assertEqual((self.flag(call, "--model"), self.flag(call, "--effort")), ("opus", "max"))
        self.assertEqual(self.cli("ask", "And the default?").returncode, 0)
        status = self.cli("status").stdout
        self.assertIn("session:    claude-opus-5-5  pings=1", status)
        self.assertIn("alias:      opus -> claude-opus-5-5", status)
        self.assertIn("session:    claude-fable-5-2  pings=1", status)
        self.assertIn("advisors:   claude:claude-fable-5-2:xhigh", status)
        self.assertEqual(self.cli("reset", "--model", "opus").returncode, 0)
        status = self.cli("status").stdout
        self.assertNotIn("opus", status)
        self.assertIn("session:    claude-fable-5-2  pings=1", status)
        self.assertEqual(self.cli("reset").returncode, 0)
        self.assertIn("(none yet)", self.cli("status").stdout)

    def test_worker_is_told_to_ping_on_its_own_unless_that_is_turned_off(self):
        def told(client):
            return (client.request("initialize")["result"]["instructions"],
                    client.request("tools/list")["result"]["tools"][0]["description"])

        # Default (PING_EXPERT_PROACTIVE unset -> off / opt-in)
        for text in told(self.client()):
            self.assertNotIn("on your own", text)
            self.assertNotIn(ping_expert.PROACTIVE_CHECKPOINT_MARKER, text)
            self.assertIn("Call this only when the user asks, whatever the size or risk of the task", text)
            self.assertIn("If the user asks one specific question or names one specific point to review", text)
            self.assertIn("If the user asks to involve or ping experts for a task as a whole", text)
            self.assertIn("Call this when the user asks you to ping an expert, ping Claude, or wants a second opinion",
                          text)
            self.assertNotIn("%s", text)

        # Explicit PING_EXPERT_PROACTIVE=on enables automatic checkpoints
        for text in told(self.client(PING_EXPERT_PROACTIVE="on")):
            self.assertIn("on your own, without being asked", text)
            self.assertIn(ping_expert.PROACTIVE_CHECKPOINT_MARKER, text)
            self.assertIn("before a step that is hard to undo", text)
            self.assertNotIn("%s", text)

        # Subagent wrap_report omits SUBAGENT_CHECKPOINT by default (off) and includes it when on
        report, _ = self.subagent_client().tool("run_subagent", task="t", workdir=self.workdir)
        self.assertNotIn("ask_expert", report)
        report, _ = self.subagent_client(PING_EXPERT_PROACTIVE="on").tool(
            "run_subagent", task="t", workdir=self.workdir)
        self.assertIn("call ask_expert once on the combined result", report)

        # Status shows default off + source, and resolves env > ping-expert.json > default
        self.assertIn("proactive:  off (default)", self.cli("status").stdout)
        self.assertIn("proactive:  on (PING_EXPERT_PROACTIVE)",
                      self.cli("status", PING_EXPERT_PROACTIVE="on").stdout)

        cfg_path = os.path.join(self.tmp, "proactive.json")
        with open(cfg_path, "w") as f:
            json.dump({"PING_EXPERT_PROACTIVE": "on"}, f)
        self.assertIn("proactive:  on (%s PING_EXPERT_PROACTIVE)" % os.path.realpath(cfg_path),
                      self.cli("status", PING_EXPERT_CONFIG=cfg_path).stdout)
        self.assertIn("proactive:  off (PING_EXPERT_PROACTIVE)",
                      self.cli("status", PING_EXPERT_CONFIG=cfg_path, PING_EXPERT_PROACTIVE="off").stdout)

        # Dynamic tools/list picks up ping-expert.json changes without restarting serve
        dyn_client = self.client(PING_EXPERT_CONFIG=cfg_path)
        self.assertIn(ping_expert.PROACTIVE_CHECKPOINT_MARKER,
                      dyn_client.request("tools/list")["result"]["tools"][0]["description"])
        with open(cfg_path, "w") as f:
            json.dump({"PING_EXPERT_PROACTIVE": False}, f)
        self.assertNotIn(ping_expert.PROACTIVE_CHECKPOINT_MARKER,
                         dyn_client.request("tools/list")["result"]["tools"][0]["description"])

        # Corrupt/invalid value in ping-expert.json fails closed in status; invalid env fails fast in serve
        with open(cfg_path, "w") as f:
            json.dump({"PING_EXPERT_PROACTIVE": "sometimes"}, f)
        bad_file = self.cli("status", PING_EXPERT_CONFIG=cfg_path)
        self.assertEqual(bad_file.returncode, 1)
        self.assertIn("PING_EXPERT_PROACTIVE must be on or off", bad_file.stderr)
        run = self.cli("serve", PING_EXPERT_PROACTIVE="sometimes")
        self.assertEqual(run.returncode, 1)
        self.assertIn("PING_EXPERT_PROACTIVE must be on or off", run.stderr)

    def subagent_client(self, **extra):
        return self.client(PING_EXPERT_SUBAGENTS="on", **extra)

    def test_subagents_are_off_until_they_are_turned_on(self):
        client = self.client()
        self.assertEqual(len(client.request("tools/list")["result"]["tools"]), 3)
        self.assertNotIn("subagent", client.request("initialize")["result"]["instructions"])
        refused = client.request("tools/call", {"name": "run_subagent", "arguments": {"task": "t"}})
        self.assertIn("Unknown tool", refused["error"]["message"])
        self.assertEqual(self.calls(), [])
        self.assertIn("subagents:  off", self.cli("status").stdout)

        client = self.subagent_client()
        self.assertEqual([tool["name"] for tool in client.request("tools/list")["result"]["tools"]],
                         ["ask_expert", "expert_reply", "expert_status", "run_subagent", "subagent_reply"])
        self.assertIn("subagent", client.request("initialize")["result"]["instructions"])
        self.assertIn("subagents:  gpt-6.3-astra, effort medium, fast on",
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
        session = re.search(r'<subagent_report model="gpt-6.3-astra" effort="medium" '
                            r'session="([0-9a-f-]{36})">', text).group(1)

        call = self.calls()[0]
        self.assertEqual(call["args"][0], "exec")
        self.assertEqual(self.flag(call, "--model"), "gpt-6.3-astra")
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

    def test_per_repo_panels_follow_each_mcp_workdir_and_reload(self):
        self.env.pop("PING_EXPERT_SCOPE")
        self.env["PING_EXPERT_ADVISORS"] = "claude:global:low"
        # One long-lived MCP server, two different directories with the same basename.
        other = os.path.join(self.tmp, "other", "work")
        os.makedirs(other)
        client = self.client()
        self.assertIn("repository", client.request("tools/list")["result"]["tools"][0]["description"])
        agent = self.env["PI_CODING_AGENT_DIR"]
        os.mkdir(agent)
        config = os.path.join(agent, "ping-expert.json")
        other_status = self.cli("status", "--workdir", other).stdout
        other_scope = re.search(r"scope:\s+(\S+)", other_status).group(1)
        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: ["claude:opus:high", "agy:gemini-4-carbon-high"],
                                 other_scope: "claude:sonnet:low"}}, f)

        text, failed = client.tool("ask_expert", question="first", workdir=self.workdir,
                                   caller_model="google/gemini-4-carbon")
        self.assertFalse(failed, text)
        self.assertIn("was skipped", text)
        self.assertEqual(self.second_calls(), [])
        text, failed = client.tool("ask_expert", question="second", workdir=other)
        self.assertFalse(failed, text)
        text, failed = client.tool("ask_expert", question="override", workdir=other,
                                   caller_model="opus", advisors=["claude:opus:max"])
        self.assertFalse(failed, text)
        text, failed = client.tool("ask_expert", question="self", workdir=other, caller_model="sonnet")
        self.assertTrue(failed, text)
        self.assertIn("All configured advisors", text)
        self.assertIn("repos[%r]" % other_scope, self.cli("status", "--workdir", other).stdout)
        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: "claude:changed:medium"}}, f)
        for directory in (self.workdir, other):
            text, failed = client.tool("ask_expert", question="reload", workdir=directory)
            self.assertFalse(failed, text)
        self.assertEqual([(self.flag(c, "--model"), self.flag(c, "--effort")) for c in self.calls()],
                         [("opus", "high"), ("sonnet", "low"), ("opus", "max"),
                          ("changed", "medium"), ("global", "low")])

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_set_advisors_applies_to_repo_including_subdirectories_and_worktrees(self):
        self.env.pop("PING_EXPERT_SCOPE")
        self.env["PING_EXPERT_CONFIG"] = os.path.join(self.tmp, "custom.json")

        def git(*args):
            subprocess.run(["git", "-C", self.workdir, "-c", "user.name=t", "-c",
                            "user.email=t@example.com", *args], check=True, capture_output=True)

        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "init")
        tree = os.path.join(self.tmp, "feature")
        git("worktree", "add", "-q", tree)
        subdir = os.path.join(tree, "sub")
        os.mkdir(subdir)
        scope = re.search(r"scope:\s+(\S+)", self.cli("status", PING_EXPERT_CONFIG="").stdout).group(1)
        initial = {"PING_EXPERT_WAIT": 100, "repos": {scope: "claude:scope:low", "other": ["agy:keep"]}}
        with open(self.env["PING_EXPERT_CONFIG"], "w") as f:
            json.dump(initial, f)
        run = self.cli("set-advisors", "claude:opus:max,agy:gemini-4-carbon-high", "--workdir", subdir)
        self.assertEqual(run.returncode, 0, run.stderr)
        for workdir in (subdir, self.workdir, tree):
            status = self.cli("status", "--workdir", workdir, PING_EXPERT_ADVISORS="claude:global").stdout
            self.assertIn("advisors:   claude:opus:max, agy:gemini-4-carbon-high", status)
            self.assertIn(self.env["PING_EXPERT_CONFIG"], status)
            self.assertIn(self.workdir, status)
        run = self.cli("ask", "from shell", "--workdir", subdir, "--caller-model", "gemini-4-carbon")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.flag(self.calls()[0], "--model"), "opus")
        self.assertEqual(self.second_calls(), [])
        self.assertEqual(self.cli("set-advisors", "--clear").returncode, 0)
        with open(self.env["PING_EXPERT_CONFIG"]) as f:
            self.assertEqual(json.load(f), initial)
        self.assertIn("advisors:   claude:scope:low", self.cli("status", "--workdir", subdir).stdout)

    def test_default_user_file_and_tilde_paths_with_a_shared_scope(self):
        self.env.pop("PI_CODING_AGENT_DIR")
        self.env["HOME"] = self.tmp
        config = os.path.join(self.tmp, ".pi", "agent", "ping-expert.json")
        run = self.cli("set-advisors", "claude:opus")
        self.assertEqual(run.returncode, 0, run.stderr)
        with open(config) as f:
            self.assertEqual(json.load(f)["repos"], {self.workdir: ["claude:opus:xhigh"]})
        with open(config, "w") as f:
            json.dump({"repos": {"~/work": "claude:opus", "test": "claude:shared"}}, f)
        self.assertIn("advisors:   claude:opus:xhigh", self.cli("status").stdout)
        self.assertIn("advisors:   claude:shared:xhigh", self.cli("status", "--workdir", self.tmp).stdout)
        self.assertEqual(self.cli("set-advisors", "claude:sonnet:high").returncode, 0)
        with open(config) as f:
            self.assertEqual(json.load(f)["repos"], {"~/work": ["claude:sonnet:high"], "test": "claude:shared"})

    def test_repo_config_is_user_only_and_bad_mapping_never_sends_to_fallback(self):
        with open(os.path.join(self.workdir, "ping-expert.json"), "w") as f:
            json.dump({"repos": {"test": "claude:untrusted"}}, f)
        self.assertIn("advisors:   claude:claude-fable-5-2:xhigh", self.cli("status").stdout)
        config = os.path.join(self.tmp, "user.json")
        self.env["PING_EXPERT_CONFIG"] = config
        client = self.client()
        bad_panels = [None, [], [1], ["unknown:bad"], ["claude:opus", "claude:opus:low"],
                      {"PING_EXPERT_NOTIFY": "bad"}]
        invalid = [json.dumps({"repos": {"test": bad}}) for bad in bad_panels]
        for raw in invalid + ["[]", '{"repos":[]}', "{"]:
            with open(config, "w") as f:
                f.write(raw)
            text, failed = client.tool("ask_expert", question="bad config")
            self.assertTrue(failed, text)
            self.assertIn(config, text)
        self.assertEqual(self.calls(), [])
        self.assertNotEqual(self.cli("set-advisors", "bad").returncode, 0)
        self.assertNotEqual(self.cli("set-advisors", "claude:opus").returncode, 0)
        with open(config) as f:
            self.assertEqual(f.read(), "{")

    def test_peer_panel_spec_validation_precedence_and_status(self):
        self.assertEqual(ping_expert.parse_advisor_spec("claude:claude-fable-5-2"),
                         {"backend": "claude", "model": "claude-fable-5-2", "effort": "xhigh",
                          "label": "claude-fable-5-2 (xhigh)", "spec": "claude:claude-fable-5-2:xhigh"})
        self.assertEqual(ping_expert.parse_advisor_spec("agy:gemini-4-carbon-high"),
                         {"backend": "agy", "model": "gemini-4-carbon-high", "effort": None,
                          "label": "gemini-4-carbon-high", "spec": "agy:gemini-4-carbon-high"})
        self.assertEqual(ping_expert.parse_advisor_spec("claude:anthropic.claude-fable-5-2-v1:0"),
                         {"backend": "claude", "model": "anthropic.claude-fable-5-2-v1:0", "effort": "xhigh",
                          "label": "anthropic.claude-fable-5-2-v1:0 (xhigh)",
                          "spec": "claude:anthropic.claude-fable-5-2-v1:0:xhigh"})
        self.assertEqual(ping_expert.parse_advisor_spec("claude:anthropic.claude-fable-5-2-v1:0:high"),
                         {"backend": "claude", "model": "anthropic.claude-fable-5-2-v1:0", "effort": "high",
                          "label": "anthropic.claude-fable-5-2-v1:0 (high)",
                          "spec": "claude:anthropic.claude-fable-5-2-v1:0:high"})
        self.assertEqual(ping_expert.parse_advisor_spec("codex:gpt-6.3-astra:Max"),
                         {"backend": "codex", "model": "gpt-6.3-astra", "effort": "max",
                          "label": "gpt-6.3-astra (max)", "spec": "codex:gpt-6.3-astra:max"})

        for bad in (
            "off",
            "gemini-4-carbon-high",  # bare model rejected in PING_EXPERT_ADVISORS (requires prefix)
            "openai:gpt-6.3-astra:max",
            "agy:gemini-4-carbon-high:high",
            "claude:opus:typo",
            "codex:gpt-6.3-astra:ultra",
            "codex:gpt-6.3-astra:max:extra",
            "codex:--oss:max",
            "claude:claude-fable-5-2:xhigh,",
            ",agy:gemini-4-carbon-high",
            "agy:gemini-4-carbon-high,agy:gemini-4-carbon-high",
            "claude:opus:high,claude:opus:max",  # duplicate Claude model rejected
            ",".join("agy:m%d" % i for i in range(9)),
        ):
            run = self.cli("serve", PING_EXPERT_ADVISORS=bad)
            self.assertEqual(run.returncode, 1, bad)
            self.assertIn("PING_EXPERT_ADVISORS", run.stderr, bad)

        for bad_env in ({"PING_EXPERT_CODEX_FAST": "turbo"}, {"PING_EXPERT_ADVISOR_TIMEOUT": "soon"}):
            run = self.cli("serve", **bad_env)
            self.assertEqual(run.returncode, 1, bad_env)

        panel = "claude:claude-fable-5-2:xhigh, agy:gemini-4-carbon-high, codex:gpt-6.3-astra:max"
        status = self.cli("status", PING_EXPERT_ADVISORS=panel).stdout
        self.assertIn("advisors:   claude:claude-fable-5-2:xhigh, agy:gemini-4-carbon-high, codex:gpt-6.3-astra:max",
                      status)
        self.assertIn("codex fast: on", status)
        # PING_EXPERT_ADVISORS takes precedence cleanly even if legacy PING_EXPERT_SECOND is exported
        status_override = self.cli("status", PING_EXPERT_ADVISORS="codex:gpt-6.3-astra:max",
                                   PING_EXPERT_SECOND="gemini-4-carbon-high",
                                   PING_EXPERT_CODEX_FAST="off").stdout
        self.assertIn("advisors:   codex:gpt-6.3-astra:max", status_override)
        self.assertIn("codex fast: off", status_override)
        self.assertNotIn("gemini-4-carbon-high", status_override)
        self.assertNotIn("tools:", status_override)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_peer_panel_runs_claude_agy_and_codex_symmetrically_in_parallel(self):
        subprocess.run(["git", "init", "-q", self.workdir], check=True)
        with open(os.path.join(self.workdir, "retry.py"), "w") as f:
            f.write("x = 1\n")
        subprocess.run(["git", "-C", self.workdir, "add", "retry.py"], check=True)
        panel = "claude:claude-fable-5-2:xhigh,agy:gemini-4-carbon-high,codex:gpt-6.3-astra:max"
        client = self.client(PING_EXPERT_ADVISORS=panel, FAKE_SLEEP="1", FAKE_AGY_SLEEP="1", FAKE_CODEX_SLEEP="1")
        for told in (client.request("initialize")["result"]["instructions"],
                     client.request("tools/list")["result"]["tools"][0]["description"]):
            self.assertIn("Configured peer advisors (3", told)
            self.assertIn("claude-fable-5-2 (xhigh)", told)
            self.assertIn("gemini-4-carbon-high", told)
            self.assertIn("gpt-6.3-astra (max)", told)
            self.assertNotIn("second advisor", told.lower())
            self.assertNotIn("primary advisor", told.lower())

        text, failed = client.tool("ask_expert", question="Is the retry loop safe?", context="I think yes",
                                   paths=["retry.py"], workdir=self.workdir, wait_seconds=60)
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 3)
        self.assertIn('<expert_opinion model="claude-fable-5-2" effort="xhigh">\nFAKE ANSWER to: Is the retry', text)
        self.assertIn('<expert_opinion model="gemini-4-carbon-high">\nFAKE SECOND on: Is the retry loop safe?\n'
                      '</expert_opinion>', text)
        self.assertIn('<expert_opinion model="gpt-6.3-astra" effort="max">\nFAKE CODEX ADVISOR on: Is the retry '
                      'loop safe?\n</expert_opinion>', text)
        self.assertIn("presented in random order", text)
        self.assertIn("none saw another's answer", text)
        self.assertIn("treat all advisors with equal standing", text)
        self.assertIn("attributing every point by advisor model name", text)
        self.assertIn("Group points that multiple advisors agreed on", text)
        self.assertIn("list each advisor's distinct or unique points by name", text)

        claude = self.calls()[0]
        agy = self.second_calls()[0]
        codex = self.codex_advisor_calls()[0]
        # All three ran concurrently
        self.assertLess(agy["start"], claude["end"])
        self.assertLess(codex["start"], claude["end"])
        self.assertLess(claude["start"], codex["end"])
        # No advisor prompt tells any model it is 1st/2nd/3rd or primary/secondary
        claude_sys = self.flag(claude, "--append-system-prompt")
        for p in (claude_sys, agy["prompt"], codex["prompt"]):
            self.assertIn("independent read-only expert advisor", p)
            self.assertIn("none of you see each other's answers", p)
            for forbidden in ("second advisor", "primary advisor", "second-opinion"):
                self.assertNotIn(forbidden, p.lower())
        # Codex advisor hardening, isolated temp dir outside state_dir, and recursion guard
        self.assertEqual(codex["args"][0], "exec")
        self.assertEqual(self.flag(codex, "--model"), "gpt-6.3-astra")
        self.assertEqual(self.flag(codex, "-s"), "read-only")
        self.assertIn("--ephemeral", codex["args"])
        self.assertIn("--ignore-user-config", codex["args"])
        self.assertIn("--ignore-rules", codex["args"])
        self.assertIn("--skip-git-repo-check", codex["args"])
        self.assertIn('approval_policy="never"', codex["args"])
        self.assertIn('web_search="disabled"', codex["args"])
        self.assertIn("mcp_servers={}", codex["args"])
        self.assertIn('model_reasoning_effort="max"', codex["args"])
        self.assertIn('service_tier="fast"', codex["args"])
        for feat in ("apps", "plugins", "hooks"):
            idx = [i for i, a in enumerate(codex["args"]) if a == "--disable" and codex["args"][i + 1] == feat]
            self.assertTrue(idx, feat)
        self.assertFalse([a for a in codex["args"] if "danger" in a])
        self.assertNotEqual(os.path.realpath(codex["cwd"]), self.workdir)
        self.assertFalse(os.path.realpath(codex["cwd"]).startswith(os.path.realpath(self.env["PING_EXPERT_HOME"])))
        self.assertFalse(os.path.exists(codex["cwd"]))
        self.assertEqual(codex["subagents"], "off")
        self.assertEqual(codex["in_advisor"], "1")
        self.assertEqual(agy["in_advisor"], "1")
        self.assertEqual(claude["in_advisor"], "1")
        self.assertEqual(codex["git_locks"], "0")
        self.assertIn("Files of the checkout, relative to %s (collected by ping-expert):\nretry.py" % self.workdir,
                      codex["prompt"])
        self.assertNotIn("FAKE ANSWER", codex["prompt"])

        # Fast mode off omits service_tier
        self.client(PING_EXPERT_ADVISORS="codex:gpt-6.3-astra:max", PING_EXPERT_CODEX_FAST="off").tool(
            "ask_expert", question="slow?", workdir=self.workdir)
        slow_codex = self.codex_advisor_calls()[1]
        self.assertFalse([a for a in slow_codex["args"] if "service_tier" in a])

        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            logged = [json.loads(line) for line in f]
        first_ping = [e for e in logged if e["question"] == "Is the retry loop safe?"]
        self.assertEqual(sorted(e["backend"] for e in first_ping), ["agy", "claude", "codex"])
        self.assertEqual(len({e["ping_id"] for e in first_ping}), 1)
        self.assertEqual(len({e["order_seed"] for e in first_ping}), 1)
        self.assertTrue(all("branch" not in e for e in first_ping))

    def test_wrap_shuffles_opinion_order_without_fixed_ranking(self):
        opinions = [
            {"model": "claude-fable-5-2", "effort": "xhigh", "answer": "A"},
            {"model": "gemini-4-carbon-high", "effort": None, "answer": "B"},
            {"model": "gpt-6.3-astra", "effort": "max", "answer": "C"},
        ]
        orders = set()
        for seed in range(25):
            rendered = ping_expert.wrap({"opinions": opinions, "failed": [], "skipped": [], "order_seed": seed})
            orders.add(tuple(re.findall(r'<expert_opinion model="([^"]+)"', rendered)))
        self.assertGreater(len(orders), 1)  # not locked to input order

    def test_peer_panel_skips_same_family_symmetrically_across_all_backends(self):
        panel = "claude:claude-fable-5-2:xhigh,agy:gemini-4-carbon-high,codex:gpt-6.3-astra:max"
        client = self.client(PING_EXPERT_ADVISORS=panel)

        # Caller is gpt-6.3-astra -> skips Astra, asks Claude + Carbon
        text, failed = client.tool("ask_expert", question="from astra63?", caller_model="openai-codex/gpt-6.3-astra")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)
        self.assertIn("FAKE ANSWER to: from astra63?", text)
        self.assertIn("FAKE SECOND on: from astra63?", text)
        self.assertNotIn("FAKE CODEX ADVISOR", text)
        self.assertIn("Advisor gpt-6.3-astra (max) was skipped because caller_model "
                      "(openai-codex/gpt-6.3-astra) is in the same model family.", text)

        # Caller is gemini-4-carbon -> skips Carbon, asks Claude + Astra
        text, failed = client.tool("ask_expert", question="from carbon?", caller_model="google-ai-ultra/gemini-4-carbon")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)
        self.assertIn("FAKE ANSWER to: from carbon?", text)
        self.assertIn("FAKE CODEX ADVISOR on: from carbon?", text)
        self.assertNotIn("FAKE SECOND", text)
        self.assertIn("Advisor gemini-4-carbon-high was skipped because caller_model "
                      "(google-ai-ultra/gemini-4-carbon) is in the same model family.", text)

        # Caller is claude-fable-5-2 -> skips Claude, asks Carbon + Astra
        text, failed = client.tool("ask_expert", question="from fable?", caller_model="anthropic/claude-fable-5-2")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)
        self.assertIn("FAKE SECOND on: from fable?", text)
        self.assertIn("FAKE CODEX ADVISOR on: from fable?", text)
        self.assertNotIn("FAKE ANSWER to: from fable?", text)
        self.assertIn("Advisor claude-fable-5-2 (xhigh) was skipped because caller_model "
                      "(anthropic/claude-fable-5-2) is in the same model family.", text)

        # Caller is gpt-6.2-astra -> different version, asks ALL THREE
        text, failed = client.tool("ask_expert", question="from astra62?", caller_model="openai-codex/gpt-6.2-astra")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 3)

    def test_multiple_claude_advisors_run_in_parallel_and_isolate_branch_files(self):
        panel = "claude:claude-fable-5-2:xhigh,claude:claude-opus-5-5:high"
        client = self.client(PING_EXPERT_ADVISORS=panel)

        # Branch-first pings (with NO prior unbranched ping!) establish known canonical keys via branch slots
        text, failed = client.tool("ask_expert", question="branch prime", thread="alpha")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)

        # Subsequent branch pings on distinct threads must run concurrently even with no shared session yet
        self.together(
            (self.client(PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh", FAKE_SLEEP="1"),
             {"question": "b1", "thread": "beta"}),
            (self.client(PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh", FAKE_SLEEP="1"),
             {"question": "b2", "thread": "gamma"}),
        )
        branch_calls = [c for c in self.calls() if c["prompt"].split("Question:\n", 1)[-1].splitlines()[0] in ("b1", "b2")]
        self.assertEqual(len(branch_calls), 2)
        self.assertLess(branch_calls[1]["start"], branch_calls[0]["end"])  # branch-first runs in parallel!

        # Both Claude models in one panel also run concurrently
        slow_client = self.client(PING_EXPERT_ADVISORS=panel, FAKE_SLEEP="1")
        text, failed = slow_client.tool("ask_expert", question="parallel claudes?", wait_seconds=30)
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)
        recent = [c for c in self.calls() if "parallel claudes?" in c["prompt"]]
        self.assertEqual(len(recent), 2)
        self.assertLess(recent[1]["start"], recent[0]["end"])

        # Alias + canonical duplicate in one panel is rejected once alias is learned
        self.client(PING_EXPERT_ADVISORS="claude:fable:xhigh").tool("ask_expert", question="learn alias")
        text, failed = self.client(
            PING_EXPERT_ADVISORS="claude:fable:xhigh,claude:claude-fable-5-2:high"
        ).tool("ask_expert", question="dup alias?")
        self.assertTrue(failed)
        self.assertIn("duplicate Claude advisor", text)

        # Per-model branch files are isolated: resetting opus removes opus's branch dir without touching fable's
        fable_md = os.path.join(self.env["PING_EXPERT_HOME"], "test", "cwd", "threads", "claude-fable-5-2", "alpha.md")
        opus_md = os.path.join(self.env["PING_EXPERT_HOME"], "test", "cwd", "threads", "claude-opus-5-5", "alpha.md")
        self.assertTrue(os.path.isfile(fable_md))
        self.assertTrue(os.path.isfile(opus_md))
        self.assertEqual(self.cli("reset", "--model", "claude-opus-5-5").returncode, 0)
        self.assertFalse(os.path.exists(opus_md))
        self.assertTrue(os.path.isfile(fable_md))
        # New opus branch on alpha is NOT told "this thread asked you before" (since opus was reset)
        self.client(PING_EXPERT_ADVISORS="claude:claude-opus-5-5:high").tool(
            "ask_expert", question="fresh opus?", thread="alpha")
        fresh_opus = [c for c in self.calls() if "fresh opus?" in c["prompt"]][0]
        self.assertNotIn("earlier branch", fresh_opus["prompt"])
        self.assertNotIn("Other threads asked you", fresh_opus["prompt"])

    def test_peer_panel_partial_failures_recursion_guard_allowlist_timeout_and_sigterm(self):
        panel = "claude:claude-fable-5-2:xhigh,agy:gemini-4-carbon-high,codex:gpt-6.3-astra:max"

        # Recursion guard blocks nested ask inside advisor subprocesses
        run = self.cli("ask", "nested?", PING_EXPERT_IN_ADVISOR="1", PING_EXPERT_ADVISORS=panel)
        self.assertEqual(run.returncode, 1)
        self.assertIn("cannot ping another advisor", run.stderr)

        # Codex fails after commentary -> Claude + Carbon succeed, commentary is NOT returned
        text, failed = self.client(PING_EXPERT_ADVISORS=panel, FAKE_CODEX_ERROR="codex quota").tool(
            "ask_expert", question="partial fail?")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)
        self.assertNotIn("Checking...", text)
        self.assertIn("presented in random order", text)
        self.assertIn("Advisor gpt-6.3-astra (max) could not answer: codex quota", text)

        # Claude fails while Carbon and Codex succeed -> uniform trailing note, no special top prefix
        text, failed = self.client(PING_EXPERT_ADVISORS=panel, FAKE_ERROR="claude limit").tool(
            "ask_expert", question="claude down?")
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)
        self.assertIn("FAKE SECOND on: claude down?", text)
        self.assertIn("FAKE CODEX ADVISOR on: claude down?", text)
        self.assertIn("Advisor claude-fable-5-2 (xhigh) could not answer: claude limit", text)
        self.assertNotIn("Only the second advisor", text)

        # All three fail -> uniform error listing all three peers
        text, failed = self.client(PING_EXPERT_ADVISORS=panel, FAKE_ERROR="claude err",
                                   FAKE_AGY_ERROR="agy err", FAKE_CODEX_ERROR="codex err").tool(
            "ask_expert", question="all down?")
        self.assertTrue(failed)
        self.assertIn("No advisor could answer", text)
        self.assertIn("claude err", text)
        self.assertIn("agy err", text)
        self.assertIn("codex err", text)

        # Non-allowlisted item type halts Codex advisor immediately while peers still answer
        started = time.time()
        text, failed = self.client(PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh,codex:gpt-6.3-astra:max",
                                   FAKE_CODEX_DISALLOWED="custom_tool_call").tool("ask_expert", question="bad tool?")
        self.assertFalse(failed, text)
        self.assertLess(time.time() - started, 10)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertIn("disallowed tool (custom_tool_call)", text)

        # Codex prompt explicitly forbids MCP calls, while built-in empty codex resource-listing probes are allowed
        self.assertIn("list_mcp_resources", ping_expert.CODEX_ADVISOR_PROMPT)
        self.assertIn("read_mcp_resource", ping_expert.CODEX_ADVISOR_PROMPT)
        allowed_mcp = [
            {"type": "item.started", "item": {
                "id": "m1", "type": "mcp_tool_call", "server": "codex",
                "tool": "list_mcp_resources", "arguments": {}, "status": "in_progress",
            }},
            {"type": "item.completed", "item": {
                "id": "m1", "type": "mcp_tool_call", "server": "codex",
                "tool": "list_mcp_resources", "arguments": {"server": None},
                "result": {"content": [{"type": "text", "text": '{"resources":[]}'}], "structured_content": None},
                "status": "completed",
            }},
            {"type": "item.started", "item": {
                "id": "m2", "type": "mcp_tool_call", "server": "codex",
                "tool": "list_mcp_resource_templates", "arguments": {}, "status": "in_progress",
            }},
            {"type": "item.completed", "item": {
                "id": "m2", "type": "mcp_tool_call", "server": "codex",
                "tool": "list_mcp_resource_templates", "arguments": {},
                "result": {"content": [{"type": "text", "text": '{"resourceTemplates":[]}'}]},
                "status": "completed",
            }},
        ]
        text, failed = self.client(
            PING_EXPERT_ADVISORS="codex:gpt-6.3-astra:max",
            FAKE_CODEX_EVENTS=json.dumps(allowed_mcp),
        ).tool("ask_expert", question="empty mcp probe?")
        self.assertFalse(failed, text)
        self.assertIn("FAKE CODEX ADVISOR on: empty mcp probe?", text)

        # All other MCP calls (read_mcp_resource, other server, targeted server arg, non-empty result,
        # malformed/unhashable fields, completion-only or item.updated) still halt immediately (fail closed)
        rejected_cases = [
            ("read_mcp_resource", [
                {"type": "item.started", "item": {
                    "id": "r1", "type": "mcp_tool_call", "server": "codex",
                    "tool": "read_mcp_resource", "arguments": {"uri": "x://y"},
                }},
            ], "mcp_tool_call:codex/read_mcp_resource"),
            ("other server", [
                {"type": "item.started", "item": {
                    "id": "r2", "type": "mcp_tool_call", "server": "other",
                    "tool": "list_mcp_resources", "arguments": {},
                }},
            ], "mcp_tool_call:other/list_mcp_resources"),
            ("server arg", [
                {"type": "item.started", "item": {
                    "id": "r3", "type": "mcp_tool_call", "server": "codex",
                    "tool": "list_mcp_resources", "arguments": {"server": "prod"},
                }},
            ], "mcp_tool_call:codex/list_mcp_resources"),
            ("non-empty completed result", [
                {"type": "item.completed", "item": {
                    "id": "r4", "type": "mcp_tool_call", "server": "codex",
                    "tool": "list_mcp_resources", "arguments": {},
                    "result": {"content": [{"type": "text", "text": '{"resources":[{"uri":"secret://a"}]}'}]},
                }},
            ], "mcp_tool_call:codex/list_mcp_resources(non-empty)"),
            ("unhashable list tool", [
                {"type": "item.started", "item": {
                    "id": "r5", "type": "mcp_tool_call", "server": "codex",
                    "tool": ["list_mcp_resources"], "arguments": {},
                }},
            ], "mcp_tool_call:codex/?"),
            ("missing server and tool on item.updated", [
                {"type": "item.updated", "item": {"id": "r6", "type": "mcp_tool_call"}},
                {"type": "item.started", "item": {"id": "r7", "type": "custom_tool_call"}},
            ], "disallowed tool (mcp_tool_call)"),
        ]
        for label, events, expected in rejected_cases:
            started = time.time()
            text, failed = self.client(
                PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh,codex:gpt-6.3-astra:max",
                FAKE_CODEX_EVENTS=json.dumps(events),
                FAKE_CODEX_HANG_AFTER_EVENTS="1",
            ).tool("ask_expert", question="reject %s?" % label)
            self.assertFalse(failed, (label, text))
            self.assertLess(time.time() - started, 10, label)
            self.assertEqual(text.count("<expert_opinion"), 1, (label, text))
            self.assertIn(expected, text, (label, text))

        # Symmetric PING_EXPERT_ADVISOR_TIMEOUT stops slow Codex OR slow Claude without losing peers
        started = time.time()
        text, failed = self.client(PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh,codex:gpt-6.3-astra:max",
                                   FAKE_CODEX_SLEEP="30", PING_EXPERT_ADVISOR_TIMEOUT="1").tool(
            "ask_expert", question="slow codex?")
        self.assertFalse(failed, text)
        self.assertLess(time.time() - started, 10)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertIn("PING_EXPERT_ADVISOR_TIMEOUT", text)

        started = time.time()
        text, failed = self.client(PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh,codex:gpt-6.3-astra:max",
                                   FAKE_SLEEP="30", PING_EXPERT_ADVISOR_TIMEOUT="1").tool(
            "ask_expert", question="slow claude?")
        self.assertFalse(failed, text)
        self.assertLess(time.time() - started, 10)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertIn("FAKE CODEX ADVISOR on: slow claude?", text)
        self.assertIn("PING_EXPERT_ADVISOR_TIMEOUT", text)

        # Tighter overall PING_EXPERT_TIMEOUT is attributed accurately even when PING_EXPERT_ADVISOR_TIMEOUT is set
        text, failed = self.client(PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh,codex:gpt-6.3-astra:max",
                                   FAKE_CODEX_SLEEP="30", PING_EXPERT_TIMEOUT="1",
                                   PING_EXPERT_ADVISOR_TIMEOUT="10").tool("ask_expert", question="overall cap?")
        self.assertFalse(failed, text)
        self.assertIn("PING_EXPERT_TIMEOUT", text)
        self.assertNotIn("PING_EXPERT_ADVISOR_TIMEOUT", text)

        # SIGTERM terminates all peer advisors (Claude, Antigravity, Codex)
        claude_pid = os.path.join(self.tmp, "claude-pid2")
        agy_pid, codex_pid = os.path.join(self.tmp, "agy-pid2"), os.path.join(self.tmp, "codex-pid2")
        client = self.client(PING_EXPERT_ADVISORS=panel,
                             FAKE_SLEEP="30", FAKE_PID=claude_pid,
                             FAKE_AGY_SLEEP="30", FAKE_AGY_PID=agy_pid,
                             FAKE_CODEX_SLEEP="30", FAKE_CODEX_PID=codex_pid)
        client.tool("ask_expert", question="long panel", wait_seconds=0)
        self.wait_for_pid(claude_pid)
        self.wait_for_pid(agy_pid)
        self.wait_for_pid(codex_pid)
        client.proc.send_signal(signal.SIGTERM)
        self.assertEqual(client.proc.wait(timeout=10), 128 + signal.SIGTERM)
        self.assertGone(claude_pid)
        self.assertGone(agy_pid)
        self.assertGone(codex_pid)

    def test_diff_limit_config_validation_and_status(self):
        self.assertEqual(ping_expert.DIFF_LIMIT, 80000)
        self.assertIn("diff limit: 80000 chars", self.cli("status").stdout)
        self.assertIn("diff limit: 120000 chars",
                      self.cli("status", PING_EXPERT_DIFF_LIMIT="120000").stdout)
        for bad in ("0", "-10", "abc"):
            run = self.cli("serve", PING_EXPERT_DIFF_LIMIT=bad)
            self.assertEqual(run.returncode, 1, bad)
            self.assertIn("PING_EXPERT_DIFF_LIMIT", run.stderr)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_diff_prioritization_tiers_gitattributes_and_pointed_paths(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args),
                           cwd=self.workdir, check=True, capture_output=True)

        def write(rel, text):
            full = os.path.join(self.workdir, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)

        git("init", "-q")
        write(".gitattributes", "custom.dat linguist-generated=true\nhuman.svg linguist-generated=false\n")
        write("README.md", "intro\n")
        write("SETUP.md", "setup\n")
        write("CMakeLists.txt", "project(demo)\n")
        write("requirements.txt", "requests==1.0\n")
        write("docs/verify.mjs", "console.log(1);\n")
        write("docs/diagram.svg", "<svg>old</svg>\n")
        write("human.svg", "<svg>human-old</svg>\n")
        write("package-lock.json", '{"lock": 1}\n')
        write("custom.dat", "v1\n")
        write("gen/auto.py", "# @generated by tool\nx = 1\n")
        write("src/core.py", "def run():\n    return 1\n")
        # Mentions @generated in a string literal far below line 10: must stay Tier 1, not Tier 4.
        write("src/detector.py", "\n".join(["x%d = %d" % (i, i) for i in range(15)] + ['MARK = "@generated DO NOT EDIT"']) + "\n")
        write("tests/test_core.py", "assert True\n")
        git("add", ".")
        git("commit", "-q", "-m", "init")

        write("README.md", "intro updated\n")
        write("SETUP.md", "setup updated\n")
        write("CMakeLists.txt", "project(demo2)\n")
        write("requirements.txt", "requests==2.0\n")
        write("docs/verify.mjs", "console.log(2);\n")
        write("docs/diagram.svg", "<svg>new</svg>\n")
        write("human.svg", "<svg>human-new</svg>\n")
        write("package-lock.json", '{"lock": 2}\n')
        write("custom.dat", "v2\n")
        write("gen/auto.py", "# @generated by tool\nx = 2\n")
        write("src/core.py", "def run():\n    return 2\n")
        write("src/detector.py", "\n".join(["x%d = %d" % (i, i) for i in range(15)] + ['MARK = "@generated DO NOT EDIT v2"']) + "\n")
        write("tests/test_core.py", "assert 1 == 1\n")

        def chunk_order(text):
            return [line.split(" b/", 1)[1] for line in text.split("\n") if line.startswith("diff --git ")]

        info = ping_expert.collect_uncommitted(self.workdir, limit=80000)
        self.assertFalse(info["truncated"])
        order = chunk_order(info["body"])
        # Tier 1 (including CMakeLists.txt, requirements.txt, docs/verify.mjs, human.svg override, src/detector.py)
        tier1 = ["CMakeLists.txt", "docs/verify.mjs", "human.svg", "requirements.txt", "src/core.py", "src/detector.py"]
        tier2 = ["tests/test_core.py"]
        tier3 = ["README.md", "SETUP.md"]
        tier4 = ["custom.dat", "docs/diagram.svg", "gen/auto.py", "package-lock.json"]
        self.assertEqual(order, tier1 + tier2 + tier3 + tier4)

        # paths=["."] must NOT promote the repo root and flatten prioritization.
        root_info = ping_expert.collect_uncommitted(self.workdir, paths=["."], limit=80000)
        self.assertEqual(chunk_order(root_info["body"]), order)

        # Explicit file path (including non-list string coercion) promotes even a Tier 4 SVG to the front.
        svg_info = ping_expert.collect_uncommitted(self.workdir, paths=["docs/diagram.svg"], limit=80000)
        self.assertEqual(chunk_order(svg_info["body"])[0], "docs/diagram.svg")
        str_info = ping_expert.collect_uncommitted(self.workdir, paths="docs/diagram.svg", limit=80000)
        self.assertEqual(chunk_order(str_info["body"])[0], "docs/diagram.svg")

        # Pointed symlink resolving to an ancestor directory ('..') must NOT promote every file in the repo.
        os.symlink("..", os.path.join(self.workdir, "up"))
        sym_info = ping_expert.collect_uncommitted(self.workdir, paths=["up"], limit=80000)
        self.assertEqual(chunk_order(sym_info["body"]), order)
        os.remove(os.path.join(self.workdir, "up"))

        # Pointed directory keeps internal Tier ordering: docs/verify.mjs (Tier 1) before docs/diagram.svg (Tier 4).
        dir_info = ping_expert.collect_uncommitted(self.workdir, paths=["docs"], limit=80000)
        self.assertEqual(chunk_order(dir_info["body"])[:2], ["docs/verify.mjs", "docs/diagram.svg"])

        # Subdirectory workdir resolves relative paths cleanly against git toplevel.
        sub_info = ping_expert.collect_uncommitted(os.path.join(self.workdir, "src"), paths=["core.py"], limit=80000)
        self.assertEqual(chunk_order(sub_info["body"])[0], "src/core.py")

        # Shell CLI --path promotes pointed files too.
        run = self.cli("ask", "Check diagram?", "--path", "docs/diagram.svg")
        self.assertEqual(run.returncode, 0, run.stderr)
        prompt_order = chunk_order(self.calls()[-1]["prompt"])
        self.assertEqual(prompt_order[0], "docs/diagram.svg")

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_diff_water_filling_budget_hunk_cut_and_giant_single_line(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args),
                           cwd=self.workdir, check=True, capture_output=True)

        def write(rel, text):
            full = os.path.join(self.workdir, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)

        git("init", "-q")
        write("README.md", "doc\n" * 400)
        write("docs/img.png", "\x89PNG\r\n\x1a\nold\x00\x01")
        write("docs/chart.svg", "<svg>" + "a" * 3000 + "</svg>\n")
        write("src/small_a.py", "a = 1\n")
        write("src/small_b.py", "b = 1\n")
        write("src/big.py", "\n".join("def fn_%03d():\n    return %d\n" % (i, i) for i in range(180)) + "\n")
        write("src/deleted.py", "\n".join("legacy_%03d = %d" % (i, i) for i in range(300)) + "\n")
        write("tests/test_big.py", "\n".join("def test_%03d(): pass" % i for i in range(150)) + "\n")
        git("add", ".")
        git("commit", "-q", "-m", "init")

        write("README.md", "doc2\n" * 400)
        with open(os.path.join(self.workdir, "docs/img.png"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\nnew\x00\x02")
        write("docs/chart.svg", "<svg>" + "b" * 3000 + "</svg>\n")
        write("src/small_a.py", "a = 2\n")
        write("src/small_b.py", "b = 2\n")
        write("src/big.py", "\n".join("def fn_%03d():\n    return %d + 1\n" % (i, i) for i in range(180)) + "\n")
        os.remove(os.path.join(self.workdir, "src/deleted.py"))
        write("tests/test_big.py", "\n".join("def test_%03d(): assert True" % i for i in range(150)) + "\n")
        write("untracked.py", "u = 1\n")

        limit = 5000
        info = ping_expert.collect_uncommitted(self.workdir, limit=limit)
        self.assertTrue(info["truncated"])
        rendered = ping_expert.render_uncommitted(info, "/tmp/diff-test.patch")
        self.assertLessEqual(len(rendered), limit)
        # Small Tier-1 active files fit completely; big.py takes remainder; deleted.py and lower tiers do not steal budget.
        self.assertIn("-a = 1\n+a = 2", info["body"])
        self.assertIn("-b = 1\n+b = 2", info["body"])
        self.assertIn("diff --git a/src/big.py b/src/big.py", info["body"])
        self.assertIn("[truncated: showed ", info["body"])
        self.assertNotIn("diff --git a/src/deleted.py", info["body"])
        self.assertNotIn("diff --git a/docs/img.png", info["body"])
        self.assertNotIn("diff --git a/README.md", info["body"])
        # Stat summary lists all changed files and manifest lists omitted ones + untracked note.
        self.assertIn("docs/chart.svg", info["header"])
        self.assertIn("src/deleted.py", info["manifest"])
        self.assertIn("Untracked files", info["manifest"])

        # Verify manifest line numbers AND truncated 'continues at line N' resolve to exact lines in spill_text.
        spill_lines = info["spill_text"].split("\n")
        for match in re.finditer(r"^- (\S+) \(omitted: \d+ chars; lines (\d+)-(\d+)\)", info["manifest"], re.M):
            path, l1, l2 = match.group(1), int(match.group(2)), int(match.group(3))
            self.assertTrue(spill_lines[l1 - 1].startswith("diff --git "), (path, spill_lines[l1 - 1]))
            self.assertIn(path, spill_lines[l1 - 1])
            self.assertLessEqual(l2, len(spill_lines))
        trunc_m = re.search(
            r"^- src/big\.py \(truncated: \d+/\d+ chars inline; continues at line (\d+) of (\d+)-(\d+)\)",
            info["manifest"], re.M,
        )
        self.assertIsNotNone(trunc_m, info["manifest"])
        next_line, b1, b2 = int(trunc_m.group(1)), int(trunc_m.group(2)), int(trunc_m.group(3))
        self.assertEqual(spill_lines[b1 - 1], "diff --git a/src/big.py b/src/big.py")
        self.assertGreater(next_line, b1)
        self.assertLessEqual(next_line, b2)
        # The line right before next_line was the last inline line of src/big.py; next_line is the first unshown line.
        big_inline_chunk = info["body"].split("diff --git a/src/big.py b/src/big.py", 1)[1].split("\n[truncated:", 1)[0]
        last_shown_line = big_inline_chunk.split("\n")[-1]
        self.assertEqual(spill_lines[next_line - 2], last_shown_line)

        # Giant single minified line must include actual payload (not just @@ header) and respect tiny limits without mangling spill paths.
        write("src/small_a.py", "a = '" + "x" * 12000 + "'\n")
        giant_info = ping_expert.collect_uncommitted(self.workdir, paths=["src/small_a.py"], limit=2000)
        self.assertIn("xxxxxxxx", giant_info["body"])
        for tiny in (100, 300, 800, 1500):
            tiny_info = ping_expert.collect_uncommitted(self.workdir, limit=tiny)
            long_path = "/tmp/" + ("nested/" * 15) + "diff-tiny.patch"
            tiny_rendered = ping_expert.render_uncommitted(tiny_info, long_path)
            self.assertLessEqual(len(tiny_rendered), tiny)
            # Never emit a half-sliced pathname.
            if "/tmp/nested/" in tiny_rendered:
                self.assertIn(long_path, tiny_rendered)

        # Many tiny one-line files must pack dozens of whole files without wasting budget (no small-file starvation).
        for i in range(120):
            write("src/m_%03d.py" % i, "val = %d\n" % i)
        git("add", ".")
        git("commit", "-q", "-m", "many")
        for i in range(120):
            write("src/m_%03d.py" % i, "val = %d\n" % (i + 1))
        many_info = ping_expert.collect_uncommitted(self.workdir, limit=10000)
        self.assertTrue(many_info["truncated"])
        shown_chunks = [ln for ln in many_info["body"].split("\n") if ln.startswith("diff --git ")]
        self.assertGreaterEqual(len(shown_chunks), 30)
        self.assertLess(len(shown_chunks), 120)
        many_rendered = ping_expert.render_uncommitted(many_info, "/tmp/diff-many.patch")
        self.assertLessEqual(len(many_rendered), 10000)
        self.assertGreater(len(many_rendered), 7000)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_diff_git_edge_cases_renames_spaces_typechange_crlf_conflicts_and_config(self):
        def git(*args, check=True):
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args),
                                  cwd=self.workdir, check=check, capture_output=True)

        git("init", "-q")
        # Hostile user gitconfig settings that break naive git diff parsers.
        git("config", "diff.noprefix", "true")
        git("config", "diff.mnemonicPrefix", "true")
        git("config", "core.quotePath", "true")
        git("config", "color.diff", "always")
        git("config", "color.status", "always")
        git("config", "diff.submodule", "log")

        # Unborn HEAD still returns git status --short cleanly without ANSI codes.
        with open(os.path.join(self.workdir, "my file.py"), "wb") as f:
            f.write(b"a = 1\rinline\x0cformfeed\n" * 5)
        git("add", "my file.py")
        unborn = ping_expert.collect_uncommitted(self.workdir, limit=80000)
        self.assertIn("$ git status --short", unborn["text"])
        self.assertNotIn("\x1b[", unborn["text"])
        self.assertIn("my file.py", unborn["text"])

        with open(os.path.join(self.workdir, "old name.py"), "w", encoding="utf-8") as f:
            f.write("\n".join("row_%d = %d" % (i, i) for i in range(40)) + "\n")
        with open(os.path.join(self.workdir, "sym.py"), "w", encoding="utf-8") as f:
            f.write("original = 1\n")
        with open(os.path.join(self.workdir, "conflict.py"), "w", encoding="utf-8") as f:
            f.write("base\n")
        git("add", ".")
        git("commit", "-q", "-m", "base")

        # Create a merge conflict on conflict.py alongside rename, space path, type change, and CR/FF bytes.
        git("checkout", "-q", "-b", "other")
        with open(os.path.join(self.workdir, "conflict.py"), "w", encoding="utf-8") as f:
            f.write("other\n")
        git("commit", "-q", "-am", "other")
        git("checkout", "-q", "-")
        with open(os.path.join(self.workdir, "conflict.py"), "w", encoding="utf-8") as f:
            f.write("ours\n")
        git("commit", "-q", "-am", "ours")
        git("merge", "other", check=False)

        with open(os.path.join(self.workdir, "my file.py"), "wb") as f:
            f.write(b"a = 2\rinline\x0cformfeed\n" * 60)
        os.rename(os.path.join(self.workdir, "old name.py"), os.path.join(self.workdir, "new name.py"))
        with open(os.path.join(self.workdir, "new name.py"), "a", encoding="utf-8") as f:
            f.write("extra = True\n")
        git("add", "old name.py", "new name.py")
        os.remove(os.path.join(self.workdir, "sym.py"))
        os.symlink("my file.py", os.path.join(self.workdir, "sym.py"))

        info = ping_expert.collect_uncommitted(self.workdir, limit=2500)
        self.assertTrue(info["truncated"])
        self.assertNotIn("\x1b[", info["header"])
        self.assertNotIn("\x1b[", info["body"])
        # No stray trailing tab on space-containing path; rename & typechange & conflict all parsed cleanly.
        self.assertIn(" my file.py | ", info["header"])
        self.assertNotIn("my file.py\t", info["header"])
        self.assertIn("old name.py -> new name.py", info["header"])
        self.assertIn("sym.py", info["header"])
        self.assertIn("conflict.py", info["header"])
        # Spill line numbers must stay LF-exact even with lone CR and form-feed (\x0c) in diff content!
        spill_lines = info["spill_text"].split("\n")
        for match in re.finditer(r"lines (\d+)-(\d+)", info["manifest"]):
            l1, l2 = int(match.group(1)), int(match.group(2))
            self.assertTrue(spill_lines[l1 - 1].startswith("diff --git "), spill_lines[l1 - 1])
            self.assertLessEqual(l2, len(spill_lines))
        # Paired type-change chunks (sym.py delete + symlink create) preserve delete-before-create order.
        sym_del = info["spill_text"].find("diff --git a/sym.py b/sym.py\ndeleted file mode")
        sym_new = info["spill_text"].find("diff --git a/sym.py b/sym.py\nnew file mode 120000")
        self.assertGreaterEqual(sym_del, 0)
        self.assertGreater(sym_new, sym_del)
        # Multi-byte UTF-8 octal escapes and C-quoted binary/mode-only diff headers without ---/+++ lines.
        self.assertEqual(ping_expert._unquote_git_path('"\\344\\270\\255\\t\\b\\ffile.py"'), "中\t\b\ffile.py")
        quoted_bin = ping_expert.parse_diff_chunk(
            'diff --git "a/dir/foo\\tbar.png" "b/dir/foo\\tbar.png"\n'
            'index 1111111..2222222 100644\n'
            'Binary files "a/dir/foo\\tbar.png" and "b/dir/foo\\tbar.png" differ'
        )
        self.assertEqual(quoted_bin["new_path"], "dir/foo\tbar.png")
        self.assertEqual(ping_expert.classify_diff_tier(quoted_bin, set(), set()), 4)
        quoted_mode = ping_expert.parse_diff_chunk(
            'diff --git "a/dir/foo\\tbar.svg" "b/dir/foo\\tbar.svg"\nold mode 100644\nnew mode 100755'
        )
        self.assertEqual(quoted_mode["new_path"], "dir/foo\tbar.svg")
        self.assertEqual(ping_expert.classify_diff_tier(quoted_mode, set(), set()), 4)

        # Failed/timed-out git diff HEAD on a committed repo reports an explicit note instead of silent omission.
        orig_run_git = ping_expert.run_git_bytes

        def fail_diff(args, cwd, timeout=20, max_bytes=None, stdin_bytes=None):
            if "diff" in args:
                return None, b"", False
            return orig_run_git(args, cwd, timeout=timeout, max_bytes=max_bytes, stdin_bytes=stdin_bytes)

        try:
            ping_expert.run_git_bytes = fail_diff
            failed_info = ping_expert.collect_uncommitted(self.workdir, limit=80000)
            self.assertIn("git diff HEAD failed or timed out", failed_info["text"])
            self.assertIn("$ git status --short", failed_info["text"])
        finally:
            ping_expert.run_git_bytes = orig_run_git

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_diff_spill_file_isolated_per_backend_parallel_and_cleaned_up(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args),
                           cwd=self.workdir, check=True, capture_output=True)

        git("init", "-q")
        with open(os.path.join(self.workdir, "core.py"), "w", encoding="utf-8") as f:
            f.write("\n".join("v_%03d = %d" % (i, i) for i in range(250)) + "\n")
        with open(os.path.join(self.workdir, "README.md"), "w", encoding="utf-8") as f:
            f.write("doc line\n" * 200)
        git("add", ".")
        git("commit", "-q", "-m", "init")
        with open(os.path.join(self.workdir, "core.py"), "w", encoding="utf-8") as f:
            f.write("\n".join("v_%03d = %d" % (i, i + 1) for i in range(250)) + "\n")
        with open(os.path.join(self.workdir, "README.md"), "w", encoding="utf-8") as f:
            f.write("doc line updated\n" * 200)

        panel = (
            "claude:claude-fable-5-2:xhigh,"
            "claude:claude-opus-5-5:high,"
            "agy:gemini-4-carbon-high,"
            "codex:gpt-6.3-astra:max"
        )
        # Warm both Claude sessions first so the truncated 4-peer ping runs both Claude models concurrently.
        warm_text, warm_failed = self.client(
            PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh,claude:claude-opus-5-5:high",
        ).tool("ask_expert", question="Warm sessions?", workdir=self.workdir, wait_seconds=60)
        self.assertFalse(warm_failed, warm_text)
        warm_count = len(self.calls())

        text, failed = self.client(
            PING_EXPERT_ADVISORS=panel,
            PING_EXPERT_DIFF_LIMIT="3500",
            FAKE_SLEEP="0.6", FAKE_AGY_SLEEP="0.6", FAKE_CODEX_SLEEP="0.6",
        ).tool("ask_expert", question="Review big change?", workdir=self.workdir, wait_seconds=60)
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 4)

        claude_calls = self.calls()[warm_count:]
        agy_calls = self.second_calls()
        codex_calls = self.codex_advisor_calls()
        self.assertEqual(len(claude_calls), 2)
        self.assertEqual(len(agy_calls), 1)
        self.assertEqual(len(codex_calls), 1)
        # Both Claude peers overlapped concurrently while reading their own isolated spill files.
        self.assertLess(claude_calls[0]["start"], claude_calls[1]["end"])
        self.assertLess(claude_calls[1]["start"], claude_calls[0]["end"])

        state = os.path.realpath(os.path.join(self.env["PING_EXPERT_HOME"], "test"))
        all_spill_paths = []
        for kind, call in [("claude", claude_calls[0]), ("claude", claude_calls[1]),
                           ("agy", agy_calls[0]), ("codex", codex_calls[0])]:
            sp = call["spill"]
            self.assertIsNotNone(sp, kind)
            self.assertTrue(sp["exists"], (kind, sp))
            self.assertTrue(os.path.isabs(sp["path"]), (kind, sp["path"]))
            self.assertEqual(sp["mode"], "0o600", (kind, sp["mode"]))
            all_spill_paths.append(sp["path"])
            if kind == "claude":
                self.assertEqual(os.path.dirname(sp["path"]), os.path.join(state, "cwd", "diffs"))
            elif kind == "agy":
                self.assertEqual(os.path.dirname(sp["path"]), os.path.join(state, "agy"))
            else:
                self.assertEqual(os.path.dirname(sp["path"]), os.path.realpath(call["cwd"]))
            # Line range in prompt resolves to README.md's exact diff header in the spill file.
            m = re.search(r"- README\.md \(omitted: \d+ chars; lines (\d+)-(\d+)\)", call["prompt"])
            self.assertIsNotNone(m, call["prompt"])
            lines = sp["text"].split("\n")
            self.assertEqual(lines[int(m.group(1)) - 1], "diff --git a/README.md b/README.md")
            self.assertIn("Full diff saved for this ping only (removed after this turn):", call["prompt"])

        # All four parallel invocations received distinct spill files, and all are cleaned up afterwards.
        self.assertEqual(len(set(all_spill_paths)), 4)
        for p in all_spill_paths:
            self.assertFalse(os.path.exists(p), p)
        self.assertEqual(os.listdir(os.path.join(state, "agy")), [])
        self.assertEqual(os.listdir(os.path.join(state, "cwd", "diffs")), [])

        # Stale sweep deletes files older than max(24h, 2*timeout) but preserves recent live files.
        diffs_dir = os.path.join(state, "cwd", "diffs")
        stale = os.path.join(diffs_dir, "diff-stale-1.patch")
        recent = os.path.join(diffs_dir, "diff-recent-1.patch")
        for path in (stale, recent):
            with open(path, "w") as f:
                f.write("x\n")
        now = time.time()
        os.utime(stale, (now - 100000, now - 100000))
        os.utime(recent, (now - 1800, now - 1800))
        fresh = ping_expert.write_spill_file(diffs_dir, "abc123", "diff\n")
        try:
            self.assertFalse(os.path.exists(stale))
            self.assertTrue(os.path.exists(recent))
            self.assertTrue(os.path.exists(fresh))
        finally:
            for path in (recent, fresh):
                if os.path.exists(path):
                    os.remove(path)

        # Raw 10 MB safety cap and 2 MB spill cap behave gracefully when exceeded.
        orig_spill = ping_expert.DIFF_SPILL_LIMIT
        orig_raw = ping_expert.DIFF_RAW_CAP
        try:
            ping_expert.DIFF_SPILL_LIMIT = 4000
            capped_spill = ping_expert.collect_uncommitted(self.workdir, limit=1500)
            self.assertTrue(capped_spill["truncated"])
            self.assertLessEqual(len(capped_spill["spill_text"].encode("utf-8")), 4000)
            self.assertIn("beyond 2 MB spill cap", capped_spill["manifest"])

            ping_expert.DIFF_RAW_CAP = 500
            capped_raw = ping_expert.collect_uncommitted(self.workdir, limit=4000)
            self.assertFalse(capped_raw["truncated"])
            self.assertIn("10 MB safety cap", capped_raw["text"])
            self.assertIn("$ git diff HEAD --stat", capped_raw["text"])
        finally:
            ping_expert.DIFF_SPILL_LIMIT = orig_spill
            ping_expert.DIFF_RAW_CAP = orig_raw

        # OSError writing the spill file degrades cleanly without failing the advisor.
        orig_write_spill = ping_expert.write_spill_file
        try:
            def boom(*args, **kwargs):
                raise OSError("disk full")

            ping_expert.write_spill_file = boom
            saved_env = dict(os.environ)
            try:
                os.environ.update(self.env)
                os.environ["PING_EXPERT_DIFF_LIMIT"] = "3500"
                os.environ["PING_EXPERT_ADVISORS"] = "claude:claude-fable-5-2:xhigh"
                res = ping_expert.ask("Still works?", self.workdir, "t", caller_model="")
                self.assertEqual(len(res["opinions"]), 1)
                self.assertIn("Read the files directly for omitted changes.", self.calls()[-1]["prompt"])
            finally:
                os.environ.clear()
                os.environ.update(saved_env)
        finally:
            ping_expert.write_spill_file = orig_write_spill

    def test_advisor_shorthand_inheritance_override_adhoc_and_exclude(self):
        config = os.path.join(self.tmp, "user.json")
        self.env["PING_EXPERT_CONFIG"] = config
        panel = [
            "claude:claude-opus-5-5:high",
            "claude:claude-fable-5-2:max",
            "codex:gpt-6.3-astra:max",
            "agy:gemini-4-carbon-high",
        ]
        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: panel}}, f)

        client = self.client()
        # Short name and prefixed alias inherit repo's pinned version and effort
        for sel in (["opus"], ["claude:opus"]):
            text, failed = client.tool("ask_expert", question="q-" + sel[0], workdir=self.workdir, advisors=sel)
            self.assertFalse(failed, text)
            self.assertEqual(text.count("<expert_opinion"), 1)
        # One-off effort override keeps repo's pinned version
        text, failed = client.tool("ask_expert", question="q-opus-max", workdir=self.workdir, advisors=["opus:max"])
        self.assertFalse(failed, text)
        # Multiple short names pick only those repo advisors with their own configured efforts
        text, failed = client.tool("ask_expert", question="q-two", workdir=self.workdir, advisors=["opus", "fable"])
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)
        # Codex short name preserves repo effort (max, not DEFAULT_EFFORT xhigh)
        text, failed = client.tool("ask_expert", question="q-astra", workdir=self.workdir, advisors=["astra"])
        self.assertFalse(failed, text)
        # Bare backend group selects all configured Claude advisors
        text, failed = client.tool("ask_expert", question="q-claude-all", workdir=self.workdir, advisors=["claude"])
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)
        # Ad-hoc non-repo model with explicit backend runs without modifying repo config
        text, failed = client.tool("ask_expert", question="q-sonnet", workdir=self.workdir,
                                   advisors=["claude:sonnet:low"])
        self.assertFalse(failed, text)
        # Explicit different pinned version runs ad-hoc rather than being hijacked to repo's 5-5
        text, failed = client.tool("ask_expert", question="q-opus46", workdir=self.workdir,
                                   advisors=["claude:claude-opus-4-6:low"])
        self.assertFalse(failed, text)

        claude_calls = [(self.flag(c, "--model"), self.flag(c, "--effort")) for c in self.calls()]
        self.assertEqual(claude_calls[:3], [
            ("claude-opus-5-5", "high"),
            ("claude-opus-5-5", "high"),
            ("claude-opus-5-5", "max"),
        ])
        self.assertEqual(sorted(claude_calls[3:5]), [
            ("claude-fable-5-2", "max"),
            ("claude-opus-5-5", "high"),
        ])
        self.assertEqual(sorted(claude_calls[5:7]), [
            ("claude-fable-5-2", "max"),
            ("claude-opus-5-5", "high"),
        ])
        self.assertEqual(claude_calls[7:9], [
            ("sonnet", "low"),
            ("claude-opus-4-6", "low"),
        ])
        codex_calls = self.codex_advisor_calls()
        self.assertEqual(len(codex_calls), 1)
        self.assertEqual(self.flag(codex_calls[0], "--model"), "gpt-6.3-astra")
        self.assertIn('model_reasoning_effort="max"', codex_calls[0]["args"])

        # exclude omits named advisor(s) while preserving caller_model same-family skip on survivors
        before_claude = len(self.calls())
        before_codex = len(self.codex_advisor_calls())
        before_agy = len(self.second_calls())
        text, failed = client.tool("ask_expert", question="q-no-astra", workdir=self.workdir,
                                   exclude=["astra"], caller_model="google/gemini-4-carbon")
        self.assertFalse(failed, text)
        self.assertIn("was skipped", text)
        self.assertEqual(len(self.codex_advisor_calls()), before_codex)
        self.assertEqual(len(self.second_calls()), before_agy)
        self.assertEqual(len(self.calls()), before_claude + 2)

        # Empty exclude is treated as unset (including alongside advisors), and non-empty exclude is logged
        text, failed = client.tool("ask_expert", question="q-empty-exclude", workdir=self.workdir,
                                   advisors=["opus"], exclude=[])
        self.assertFalse(failed, text)
        with open(os.path.join(self.env["PING_EXPERT_HOME"], "test", "log.jsonl")) as f:
            entries = [json.loads(line) for line in f if line.strip()]
        no_astra_entries = [e for e in entries if e.get("question") == "q-no-astra"]
        self.assertTrue(no_astra_entries)
        self.assertEqual(no_astra_entries[0].get("excluded_advisors"),
                         [{"advisor": "codex:gpt-6.3-astra:max", "reason": "excluded"}])

        # Explicit versioned backend:model specs are NOT hijacked by subsequence matching
        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: [
                "claude:claude-opus-4-6[1m]:high",
                "codex:gpt-6.3-astra:max",
                "agy:gemini-4-carbon-high",
            ]}}, f)
        before_c, before_x, before_a = len(self.calls()), len(self.codex_advisor_calls()), len(self.second_calls())
        text, failed = client.tool("ask_expert", question="exact-adhoc", workdir=self.workdir,
                                   advisors=["claude:claude-opus-4-6:low", "codex:gpt-6.3:high", "agy:gemini-4-carbon"])
        self.assertFalse(failed, text)
        self.assertEqual(self.flag(self.calls()[before_c], "--model"), "claude-opus-4-6")
        self.assertEqual(self.flag(self.calls()[before_c], "--effort"), "low")
        self.assertEqual(self.flag(self.codex_advisor_calls()[before_x], "--model"), "gpt-6.3")
        self.assertEqual(self.flag(self.second_calls()[before_a], "--model"), "gemini-4-carbon")
        # Bare versioned name without sub-family word must not cross into gpt-6.3-astra
        text, failed = client.tool("ask_expert", question="bare-63", workdir=self.workdir, advisors=["gpt-6.3"])
        self.assertTrue(failed, text)
        self.assertIn("did not match", text)

        # CLI --advisors and --exclude mirror MCP behavior
        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: panel}}, f)
        before_codex = len(self.codex_advisor_calls())
        run = self.cli("ask", "cli-exclude", "--workdir", self.workdir, "--exclude", "claude,agy")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(len(self.codex_advisor_calls()), before_codex + 1)

        # Error cases: bare non-repo word, agy effort, unknown exclude, exclude all, mix advisors+exclude, ambiguity
        for bad_kwargs, needle in (
            ({"advisors": ["sonnet"]}, "did not match"),
            ({"advisors": ["carbon:max"]}, "does not accept an effort"),
            ({"advisors": ["claude:max"]}, "not just an effort"),
            ({"exclude": ["nonexistent"]}, "did not match"),
            ({"exclude": ["claude", "codex", "agy"]}, "were excluded"),
            ({"advisors": ["opus"], "exclude": ["astra"]}, "Do not mix advisors with exclude"),
        ):
            text, failed = client.tool("ask_expert", question="bad", workdir=self.workdir, **bad_kwargs)
            self.assertTrue(failed, "%r should fail: %s" % (bad_kwargs, text))
            self.assertIn(needle, text)

        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: ["claude:claude-opus-4-6:low", "claude:claude-opus-5-5:high"]}}, f)
        text, failed = client.tool("ask_expert", question="ambig", workdir=self.workdir, advisors=["opus"])
        self.assertTrue(failed, text)
        self.assertIn("ambiguous", text)
        self.assertIn("claude-opus-4-6", text)
        self.assertIn("claude-opus-5-5", text)

    def test_expert_status_mcp_tool_is_read_only_and_previews_caller_skip(self):
        config = os.path.join(self.tmp, "user.json")
        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: ["claude:claude-opus-5-5:high", "agy:gemini-4-carbon-high"]}}, f)
        blocker = os.path.join(self.tmp, "blocker")
        open(blocker, "w").close()
        unwritable_home = os.path.join(blocker, "state")

        client = self.client(PING_EXPERT_CONFIG=config, PING_EXPERT_HOME=unwritable_home)
        text, failed = client.tool("expert_status", workdir=self.workdir, caller_model="google/gemini-4-carbon")
        self.assertFalse(failed, text)
        self.assertIn("advisors:   claude:claude-opus-5-5:high, agy:gemini-4-carbon-high", text)
        self.assertIn("active:     claude:claude-opus-5-5:high", text)
        self.assertIn("skipped:    agy:gemini-4-carbon-high (same model family)", text)
        self.assertIn("session:    (none yet)", text)

        # CLI status is also read-only and never tries to create state_dir
        run = self.cli("status", "--workdir", self.workdir, "--caller-model", "gemini-4-carbon",
                       PING_EXPERT_CONFIG=config, PING_EXPERT_HOME=unwritable_home)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("active:     claude:claude-opus-5-5:high", run.stdout)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_git_local_env_vars_do_not_override_workdir(self):
        self.env.pop("PING_EXPERT_SCOPE")
        config = os.path.join(self.tmp, "user.json")
        self.env["PING_EXPERT_CONFIG"] = config
        repo_a = os.path.join(self.tmp, "repoA")
        repo_b = os.path.join(self.tmp, "repoB")
        for repo, fname, content in ((repo_a, "a.py", "a = 1\n"), (repo_b, "b.py", "b = 1\n")):
            os.mkdir(repo)
            subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
            with open(os.path.join(repo, fname), "w") as f:
                f.write(content)
            subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", "."], check=True)
            subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t",
                            "commit", "-q", "-m", "init"], check=True)
        with open(os.path.join(repo_a, "a.py"), "w") as f:
            f.write("a = 999\n")
        with open(os.path.join(repo_b, "b.py"), "w") as f:
            f.write("b = 777\n")
        with open(config, "w") as f:
            json.dump({"repos": {repo_a: ["claude:sonnet:low"], repo_b: ["claude:opus:high"]}}, f)

        client = self.client(GIT_DIR=os.path.join(repo_a, ".git"), GIT_WORK_TREE=repo_a)
        status_text, failed = client.tool("expert_status", workdir=repo_b)
        self.assertFalse(failed, status_text)
        self.assertIn("repository: %s" % os.path.realpath(repo_b), status_text)
        self.assertIn("claude:opus:high", status_text)

        text, failed = client.tool("ask_expert", question="check repoB", workdir=repo_b)
        self.assertFalse(failed, text)
        call = self.calls()[0]
        self.assertEqual((self.flag(call, "--model"), self.flag(call, "--effort")), ("opus", "high"))
        self.assertIn("+b = 777", call["prompt"])
        self.assertNotIn("a = 999", call["prompt"])

    def test_reset_watermark_blocks_old_branch_injection_and_validates_model(self):
        panel = "claude:claude-fable-5-2:xhigh,claude:claude-opus-5-5:high"
        client = self.client(PING_EXPERT_ADVISORS=panel)
        text, failed = client.tool("ask_expert", question="old beta question", thread="beta")
        self.assertFalse(failed, text)

        # Unknown or empty model reset fails instead of printing a silent success
        bad = self.cli("reset", "--model", "nonexistent")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("No Claude session matches", bad.stderr)
        self.assertIn("claude-opus-5-5", bad.stderr)
        bad_empty = self.cli("reset", "--model", "claude:")
        self.assertEqual(bad_empty.returncode, 1)

        # Normalized spec (claude:opus:high) resets only opus and prints canonical session name; fable still sees beta
        run = self.cli("reset", "--model", "claude:opus:high")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("claude-opus-5-5", run.stdout)
        text, failed = client.tool("ask_expert", question="post-opus-reset")
        self.assertFalse(failed, text)
        post_calls = {self.flag(c, "--model"): c["prompt"] for c in self.calls() if "post-opus-reset" in c["prompt"]}
        self.assertNotIn("old beta question", post_calls["claude-opus-5-5"])
        self.assertNotIn("Other threads asked you", post_calls["claude-opus-5-5"])
        self.assertIn("old beta question", post_calls["claude-fable-5-2"])

        # Full reset clears remaining branch history for fable too
        self.assertEqual(self.cli("reset").returncode, 0)
        text, failed = client.tool("ask_expert", question="post-full-reset")
        self.assertFalse(failed, text)
        for call in [c for c in self.calls() if "post-full-reset" in c["prompt"]]:
            self.assertNotIn("old beta question", call["prompt"])
            self.assertNotIn("Other threads asked you", call["prompt"])

    def test_shared_config_file_defaults_fail_closed_and_duplicate_clear(self):
        config = os.path.join(self.tmp, "user.json")
        self.env["PING_EXPERT_CONFIG"] = config
        self.env["HOME"] = self.tmp

        # Top-level PING_EXPERT_ADVISORS in user config applies to CLI and MCP for unmapped repos
        with open(config, "w") as f:
            json.dump({
                "PING_EXPERT_ADVISORS": ["claude:claude-fable-5-2:xhigh", "agy:gemini-4-carbon-high"],
                "repos": None,
            }, f)
        status = self.cli("status").stdout
        self.assertIn("advisors:   claude:claude-fable-5-2:xhigh, agy:gemini-4-carbon-high", status)
        # Env PING_EXPERT_ADVISORS still beats file top-level default
        env_status = self.cli("status", PING_EXPERT_ADVISORS="claude:sonnet:low").stdout
        self.assertIn("advisors:   claude:sonnet:low", env_status)

        # File-only legacy settings override the 3-expert default in status, initialize, tools/list, and ask_expert
        with open(config, "w") as f:
            json.dump({"PING_EXPERT_MODEL": "opus", "PING_EXPERT_SECOND": "off"}, f)
        file_legacy_status = self.cli("status").stdout
        self.assertIn("advisors:   claude:opus:xhigh\n", file_legacy_status)
        self.assertIn("legacy defaults (no repo match)", file_legacy_status)
        legacy_client = self.client()
        for told in (legacy_client.request("initialize")["result"]["instructions"],
                     legacy_client.request("tools/list")["result"]["tools"][0]["description"]):
            self.assertIn("Configured advisor: opus (xhigh)", told)
            self.assertNotIn("gemini-4-carbon-high", told)
        text, failed = legacy_client.tool("ask_expert", question="file-legacy-only", workdir=self.workdir)
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 1)
        self.assertIn("claude-opus-5-5", text)

        # A legacy env key (PING_EXPERT_EFFORT) must NOT hide file-level PING_EXPERT_ADVISORS
        with open(config, "w") as f:
            json.dump({"PING_EXPERT_ADVISORS": ["codex:gpt-6.3-astra:max"], "PING_EXPERT_EFFORT": "low"}, f)
        merged_status = self.cli("status", PING_EXPERT_EFFORT="high").stdout
        self.assertIn("advisors:   codex:gpt-6.3-astra:max", merged_status)
        # File-level PING_EXPERT_EFFORT applies to ad-hoc advisors lacking an explicit effort
        client_eff = self.client()
        text, failed = client_eff.tool("ask_expert", question="adhoc-file-effort",
                                       workdir=self.workdir, advisors=["claude:sonnet"])
        self.assertFalse(failed, text)
        self.assertEqual(self.flag(self.calls()[-1], "--effort"), "low")
        # set-advisors rejects [1m]-equivalent Claude duplicates immediately
        self.assertNotEqual(self.cli("set-advisors", "claude:claude-opus-4-6:low,claude:claude-opus-4-6[1m]:high").returncode, 0)

        # Bad top-level PING_EXPERT_ADVISORS does not crash serve or break a mapped repo, but fails unmapped repos
        other = os.path.join(self.tmp, "other-repo")
        os.mkdir(other)
        with open(config, "w") as f:
            json.dump({"PING_EXPERT_ADVISORS": ["bad-spec"], "repos": {self.workdir: ["claude:opus:high"]}}, f)
        client = self.client()
        text, failed = client.tool("ask_expert", question="mapped ok", workdir=self.workdir)
        self.assertFalse(failed, text)
        self.assertEqual((self.flag(self.calls()[-1], "--model"), self.flag(self.calls()[-1], "--effort")),
                         ("opus", "high"))
        text, failed = client.tool("ask_expert", question="unmapped fails", workdir=other)
        self.assertTrue(failed, text)
        self.assertIn(config, text)

        # Corrupt JSON fails closed EVEN when caller passes explicit advisors
        with open(config, "w") as f:
            f.write("{broken")
        text, failed = client.tool("ask_expert", question="bypass?", workdir=self.workdir,
                                   advisors=["claude:opus:high"])
        self.assertTrue(failed, text)
        self.assertIn(config, text)

        # set-advisors --clear deletes duplicate canonical and ~/ keys together
        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: ["claude:opus:high"], "~/work": ["claude:sonnet:low"]}}, f)
        self.assertEqual(self.cli("set-advisors", "--clear", "--workdir", self.workdir).returncode, 0)
        with open(config) as f:
            self.assertEqual(json.load(f)["repos"], {})

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_git_failure_fails_closed_bare_and_separate_git_dir_share_config_and_tilde_workdir(self):
        self.env.pop("PING_EXPERT_SCOPE")
        config = os.path.join(self.tmp, "user.json")
        self.env["PING_EXPERT_CONFIG"] = config
        self.env["HOME"] = self.tmp
        with open(config, "w") as f:
            json.dump({"repos": {}}, f)

        # Corrupt .git pointer fails closed instead of silently falling back to global defaults
        corrupt = os.path.join(self.tmp, "corrupt-repo")
        corrupt_sub = os.path.join(corrupt, "sub")
        os.makedirs(corrupt_sub)
        with open(os.path.join(corrupt, ".git"), "w") as f:
            f.write("gitdir: /nonexistent/path\n")
        run = self.cli("status", "--workdir", corrupt_sub)
        self.assertEqual(run.returncode, 1)
        self.assertIn("Could not identify git repository", run.stderr)

        # Broken git binary outside any git repo still falls back cleanly (only fails when a git marker exists)
        plain = os.path.join(self.tmp, "plain-outside-git")
        os.mkdir(plain)
        fake_bin_dir = os.path.join(self.tmp, "bad-git-bin")
        os.mkdir(fake_bin_dir)
        bad_git = os.path.join(fake_bin_dir, "git")
        with open(bad_git, "w") as f:
            f.write("#!/bin/sh\necho 'broken xcrun shim' >&2\nexit 69\n")
        os.chmod(bad_git, 0o755)
        bad_path = fake_bin_dir + os.pathsep + os.environ.get("PATH", "")
        ok_plain = self.cli("status", "--workdir", plain, PATH=bad_path, GIT_CEILING_DIRECTORIES=self.tmp)
        self.assertEqual(ok_plain.returncode, 0, ok_plain.stderr)
        fail_repo = self.cli("status", "--workdir", corrupt_sub, PATH=bad_path, GIT_CEILING_DIRECTORIES=self.tmp)
        self.assertEqual(fail_repo.returncode, 1)
        self.assertIn("broken xcrun shim", fail_repo.stderr)

        # Bare repo + linked worktrees share set-advisors config
        bare = os.path.join(self.tmp, "bare.git")
        bwt1 = os.path.join(self.tmp, "bwt1")
        bwt2 = os.path.join(self.tmp, "bwt2")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", bare], check=True)
        subprocess.run(["git", "-C", bare, "worktree", "add", "-q", "--orphan", "-b", "main", bwt1], check=True)
        subprocess.run(["git", "-C", bwt1, "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-q", "--allow-empty", "-m", "init"], check=True)
        subprocess.run(["git", "-C", bare, "worktree", "add", "-q", "-b", "wt2", bwt2, "main"], check=True)
        self.assertEqual(self.cli("set-advisors", "claude:opus:max", "--workdir", bwt1).returncode, 0)
        for path in (bare, bwt1, bwt2):
            st = self.cli("status", "--workdir", path).stdout
            self.assertIn("advisors:   claude:opus:max", st)

        # --separate-git-dir + linked worktree share set-advisors config
        sep_git = os.path.join(self.tmp, "sep-meta")
        sep_wt1 = os.path.join(self.tmp, "sep-wt1")
        sep_wt2 = os.path.join(self.tmp, "sep-wt2")
        subprocess.run(["git", "init", "-q", "--separate-git-dir", sep_git, sep_wt1], check=True)
        subprocess.run(["git", "-C", sep_wt1, "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-q", "--allow-empty", "-m", "init"], check=True)
        subprocess.run(["git", "-C", sep_wt1, "worktree", "add", "-q", sep_wt2], check=True)
        self.assertEqual(self.cli("set-advisors", "claude:sonnet:high", "--workdir", sep_wt1).returncode, 0)
        for path in (sep_wt1, sep_wt2):
            st = self.cli("status", "--workdir", path).stdout
            self.assertIn("advisors:   claude:sonnet:high", st)

        # Tilde workdir expands cleanly in ask_expert and expert_status outside Pi
        client = self.client()
        st_text, failed = client.tool("expert_status", workdir="~/work")
        self.assertFalse(failed, st_text)
        self.assertIn("repository: %s" % self.workdir, st_text)
        ans, failed = client.tool("ask_expert", question="tilde workdir", workdir="~/work")
        self.assertFalse(failed, ans)

    def test_first_call_parallel_claudes_and_first_ping_alias_duplicate_rejection(self):
        # First ping before any alias is learned still rejects alias + canonical Claude duplicate
        text, failed = self.client(
            PING_EXPERT_ADVISORS="claude:fable:xhigh,claude:claude-fable-5-2:high"
        ).tool("ask_expert", question="dup on ping 1?")
        self.assertTrue(failed, text)
        self.assertIn("duplicate Claude advisor", text)
        self.assertEqual(self.calls(), [])

        # Distinct Claude families run in parallel on the VERY FIRST ping (empty sessions.json)
        panel = "claude:claude-opus-5-5:high,claude:claude-fable-5-2:max"
        text, failed = self.client(PING_EXPERT_ADVISORS=panel, FAKE_SLEEP="1").tool(
            "ask_expert", question="first ping parallel?", wait_seconds=30)
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertLess(calls[1]["start"], calls[0]["end"])

        # Once opus -> claude-opus-5-5 is known, pairing opus with a different pinned version (4-6) succeeds
        self.client().tool("ask_expert", question="learn opus", advisors=["claude:opus:high"])
        text, failed = self.client().tool("ask_expert", question="opus + 4-6",
                                          advisors=["claude:opus:high", "claude:claude-opus-4-6:low"])
        self.assertFalse(failed, text)
        self.assertEqual(text.count("<expert_opinion"), 2)

        # Alias refresh / version shift keeps session continuity instead of splitting alias from session
        self.assertEqual(self.cli("reset").returncode, 0)
        c1 = self.client(FAKE_ALIAS_MAP=json.dumps({"opus": "claude-opus-4-6"}))
        self.assertFalse(c1.tool("ask_expert", question="v46", advisors=["claude:opus:high"])[1])
        # Now opus answers as claude-opus-5-5; both pings must keep resuming the stored session
        c2 = self.client()
        self.assertFalse(c2.tool("ask_expert", question="v55-a", advisors=["claude:opus:high"])[1])
        self.assertFalse(c2.tool("ask_expert", question="v55-b", advisors=["claude:opus:high"])[1])
        recent = [c for c in self.calls() if any(q in c["prompt"] for q in ("v46", "v55-a", "v55-b"))]
        self.assertEqual(len(recent), 3)
        sid = self.flag(recent[0], "--session-id")
        self.assertEqual(self.flag(recent[1], "--resume"), sid)
        self.assertEqual(self.flag(recent[2], "--resume"), sid)
        stored = self.stored()
        canonical_sids = [v["session_id"] for k, v in stored.items() if v.get("session_id") and not v.get("thread")]
        self.assertEqual(canonical_sids, [sid])

    def test_reply_tools_validate_ticket_type_and_kind(self):
        client = self.subagent_client(FAKE_SLEEP="1.5", FAKE_CODEX_SLEEP="1.5")
        exp_text, exp_failed = client.tool("ask_expert", question="slow q", wait_seconds=0)
        sub_text, sub_failed = client.tool("run_subagent", task="slow task", workdir=self.workdir, wait_seconds=0)
        self.assertFalse(exp_failed, exp_text)
        self.assertFalse(sub_failed, sub_text)
        exp_ticket = re.search(r"ticket (\w+)", exp_text).group(1)
        sub_ticket = re.search(r"ticket (\w+)", sub_text).group(1)

        # Wrong waiter tool rejects cross-kind ticket cleanly
        wrong1, failed1 = client.tool("expert_reply", ticket=sub_ticket, wait_seconds=5)
        self.assertTrue(failed1, wrong1)
        self.assertIn("call subagent_reply instead", wrong1)
        wrong2, failed2 = client.tool("subagent_reply", ticket=exp_ticket, wait_seconds=5)
        self.assertTrue(failed2, wrong2)
        self.assertIn("call expert_reply instead", wrong2)

        # Unhashable non-string ticket returns a clean tool error instead of crashing JSON-RPC
        bad_type, failed3 = client.tool("expert_reply", ticket=["not", "a", "string"])
        self.assertTrue(failed3, bad_type)
        self.assertIn("ticket must be a string", bad_type)

        # Collect both jobs cleanly so background threads finish before tearDown
        _, f_exp = client.tool("expert_reply", ticket=exp_ticket, wait_seconds=30)
        _, f_sub = client.tool("subagent_reply", ticket=sub_ticket, wait_seconds=30)
        self.assertFalse(f_exp)
        self.assertFalse(f_sub)

    def test_pi_package_manifest_matches_version(self):
        root = os.path.dirname(SCRIPT)
        with open(os.path.join(root, "package.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(manifest["version"], ping_expert.__version__)
        # Pi's extension detects PING_EXPERT_PROACTIVE=on from this exact marker in the live tool description.
        self.assertIn(ping_expert.PROACTIVE_CHECKPOINT_MARKER, ping_expert.CHECKPOINTS)
        self.assertNotIn(ping_expert.PROACTIVE_CHECKPOINT_MARKER, ping_expert.OPT_IN_CHECKPOINTS)
        extensions = manifest.get("pi", {}).get("extensions", [])
        self.assertTrue(extensions)
        for rel in extensions:
            self.assertTrue(os.path.isfile(os.path.join(root, rel)), rel)

    def _rofs_client(self, root, extra_files=()):
        args = ["_rofs-mcp", "--root", root]
        for ef in extra_files:
            args += ["--extra-file", ef]
        client = Client(self.env, self.tmp, args=args)
        self.addCleanup(client.close)
        return client.request, client.tool

    def test_rofs_mcp_stdio_handshake_annotations_and_cli_help(self):
        # _rofs-mcp is internal and hidden from top-level --help
        help_run = self.cli("--help")
        self.assertEqual(help_run.returncode, 0)
        self.assertNotIn("_rofs-mcp", help_run.stdout)

        request, tool = self._rofs_client(self.workdir)
        init = request("initialize", {"protocolVersion": "2025-11-25"})["result"]
        self.assertEqual(init["serverInfo"]["name"], "ping-expert-rofs")
        self.assertEqual(request("ping")["result"], {})

        tools = request("tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["read_file", "list_dir", "find_files", "grep_files"])
        expected_annotations = {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        }
        for spec in tools:
            self.assertEqual(spec.get("annotations"), expected_annotations, spec["name"])

        # Malformed arguments and unknown tools return clean isError responses without crashing the server
        bad_args_res = request("tools/call", {"name": "read_file", "arguments": ["not", "an", "object"]})["result"]
        self.assertTrue(bad_args_res["isError"])
        text, failed = tool("unknown_tool", path="a.txt")
        self.assertTrue(failed)
        self.assertIn("Unknown tool", text)
        text, failed = tool("read_file", path=123, start_line=True)
        self.assertTrue(failed)
        text, failed = tool("read_file", path="a.txt", start_line=0)
        self.assertTrue(failed)
        text, failed = tool("grep_files", pattern="foo", ignore_case="yes")
        self.assertTrue(failed)
        # Server is still alive after malformed calls
        self.assertEqual(request("ping")["result"], {})

    def test_rofs_mcp_read_file_slicing_caps_utf8_and_binary_rejection(self):
        # Multi-line file with CRLF and without trailing newline
        lines_path = os.path.join(self.workdir, "sample.txt")
        with open(lines_path, "wb") as f:
            f.write(b"alpha\r\nbeta\r\ngamma\ndelta")
        empty_path = os.path.join(self.workdir, "empty.txt")
        with open(empty_path, "wb") as f:
            pass
        # Multi-byte UTF-8 character straddling the 8192-byte binary-sniff boundary
        cjk_path = os.path.join(self.workdir, "utf8_boundary.txt")
        with open(cjk_path, "wb") as f:
            f.write(b"a" * 8191 + "你好世界\nsecond line\n".encode("utf-8"))
        # Large multi-line file exceeding 64 KiB cap
        big_path = os.path.join(self.workdir, "big.txt")
        with open(big_path, "w", encoding="utf-8") as f:
            for i in range(1, 2000):
                f.write("line-%04d %s\n" % (i, "x" * 80))
        # Giant single line exceeding 64 KiB cap with multi-byte chars near the cut boundary
        giant_path = os.path.join(self.workdir, "giant.txt")
        with open(giant_path, "wb") as f:
            f.write(("あ" * 30000 + "\nsecond\n").encode("utf-8"))
        # Binary files: NUL in header, NUL past 8 KiB; plus isolated Latin-1 comment byte
        bin_nul = os.path.join(self.workdir, "bin.dat")
        with open(bin_nul, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n\x00\x00\x00IHDR")
        bin_late = os.path.join(self.workdir, "late_nul.dat")
        with open(bin_late, "wb") as f:
            f.write(b"ok line\n" * 1200 + b"bad\x00byte\n")
        latin1_path = os.path.join(self.workdir, "latin1_comment.py")
        with open(latin1_path, "wb") as f:
            f.write(b"# caf\xe9 comment\nx = 42\n")

        _, tool = self._rofs_client(self.workdir)

        # Normal read + CRLF normalization + exact total_lines
        text, failed = tool("read_file", path="sample.txt")
        self.assertFalse(failed, text)
        self.assertIn("lines: 1-4 | total_lines: 4 | truncated: false", text)
        self.assertIn("1: alpha\n2: beta\n3: gamma\n4: delta", text)

        # Slice read
        text, failed = tool("read_file", path="sample.txt", start_line=2, max_lines=2)
        self.assertFalse(failed, text)
        self.assertIn("lines: 2-3 | total_lines: 4 | truncated: true", text)
        self.assertIn("2: beta\n3: gamma", text)
        self.assertNotIn("4: delta", text)

        # Large multi-chunk line skip (>1500 lines) in O(N) time / O(1) memory
        text, failed = tool("read_file", path="big.txt", start_line=1995, max_lines=10)
        self.assertFalse(failed, text)
        self.assertIn("lines: 1995-1999 | total_lines: 1999 | truncated: false", text)
        self.assertIn("1995: line-1995 ", text)
        self.assertIn("1999: line-1999 ", text)

        # start_line beyond EOF
        text, failed = tool("read_file", path="sample.txt", start_line=10)
        self.assertFalse(failed, text)
        self.assertIn("total_lines: 4 | truncated: false", text)

        # Empty file
        text, failed = tool("read_file", path="empty.txt")
        self.assertFalse(failed, text)
        self.assertIn("total_lines: 0 | truncated: false", text)

        # UTF-8 multi-byte character crossing 8192-byte sniff boundary succeeds cleanly
        text, failed = tool("read_file", path="utf8_boundary.txt")
        self.assertFalse(failed, text)
        self.assertIn("你好世界", text)
        self.assertIn("2: second line", text)

        # Isolated Latin-1 byte decodes with replacement character instead of rejecting whole file
        text, failed = tool("read_file", path="latin1_comment.py")
        self.assertFalse(failed, text)
        self.assertIn("1: # caf\ufffd comment", text)
        self.assertIn("2: x = 42", text)

        # Hard 64 KiB byte cap on multi-line file
        text, failed = tool("read_file", path="big.txt", start_line=1, max_lines=2000)
        self.assertFalse(failed, text)
        self.assertIn("total_lines: 1999 | truncated: true", text)
        self.assertLessEqual(len(text.encode("utf-8")), ping_expert.ROFS_READ_MAX_BYTES + 1024)

        # Hard 64 KiB byte cap on giant single-line UTF-8 file
        text, failed = tool("read_file", path="giant.txt", start_line=1, max_lines=5)
        self.assertFalse(failed, text)
        self.assertIn("total_lines: 2 | truncated: true", text)
        self.assertIn("line truncated at 64 KiB cap", text)
        self.assertLessEqual(len(text.encode("utf-8")), ping_expert.ROFS_READ_MAX_BYTES + 1024)

        # Binary files with NUL bytes rejected (header and late NUL)
        text, failed = tool("read_file", path="bin.dat")
        self.assertTrue(failed, text)
        self.assertIn("Binary", text)
        text, failed = tool("read_file", path="late_nul.dat", start_line=1195, max_lines=20)
        self.assertTrue(failed, text)
        self.assertIn("Binary", text)

        # Directory & missing file errors
        text, failed = tool("read_file", path=".")
        self.assertTrue(failed)
        self.assertIn("directory", text.lower())
        text, failed = tool("read_file", path="missing.txt")
        self.assertTrue(failed)
        self.assertIn("not found", text.lower())

    def test_rofs_mcp_list_dir_find_files_and_grep_files(self):
        os.makedirs(os.path.join(self.workdir, "src", "nested"))
        os.makedirs(os.path.join(self.workdir, ".github", "workflows"))
        os.makedirs(os.path.join(self.workdir, ".git", "objects"))
        os.makedirs(os.path.join(self.workdir, "node_modules", "pkg"))
        os.makedirs(os.path.join(self.workdir, "__pycache__"))
        files = {
            "README.md": "hello world\n--version flag check\n",
            "src/app.py": "def RunApp():\n    return '--version'\n# match regex: foo123\n",
            "src/nested/util.py": "VALUE = 'hello'\nPATTERN = 'a+b'\n",
            ".github/workflows/ci.yml": "name: ci\n",
            ".git/objects/noise": "hello secret git object\n",
            "node_modules/pkg/index.js": "hello from node_modules\n",
            "__pycache__/app.pyc": "hello from pycache\n",
        }
        for rel, content in files.items():
            with open(os.path.join(self.workdir, rel), "w", encoding="utf-8") as f:
                f.write(content)

        # list_dir deterministic sort, '/' directory markers, and max_entries truncation
        _, tool = self._rofs_client(self.workdir)
        text, failed = tool("list_dir", path=".")
        self.assertFalse(failed, text)
        self.assertIn("README.md", text)
        self.assertIn("src/", text)
        self.assertIn(".github/", text)
        body_lines = text.split("\n\n", 1)[1].splitlines()
        self.assertEqual(body_lines, sorted(body_lines))

        text, failed = tool("list_dir", path=".", max_entries=2)
        self.assertFalse(failed, text)
        self.assertIn("entries: 2/", text)
        self.assertIn("truncated: true", text)

        # find_files globs, noisy-dir skipping, .github inclusion, max_results cap
        text, failed = tool("find_files", pattern="*.py")
        self.assertFalse(failed, text)
        self.assertIn("src/app.py", text)
        self.assertIn("src/nested/util.py", text)
        self.assertNotIn("README.md", text)

        text, failed = tool("find_files", pattern="src/**/*.py")
        self.assertFalse(failed, text)
        self.assertIn("src/app.py", text)
        self.assertIn("src/nested/util.py", text)

        text, failed = tool("find_files", pattern="src/*.py")
        self.assertFalse(failed, text)
        self.assertIn("src/app.py", text)
        self.assertNotIn("src/nested/util.py", text)

        text, failed = tool("find_files", pattern="*.yml")
        self.assertFalse(failed, text)
        self.assertIn(".github/workflows/ci.yml", text)

        text, failed = tool("find_files", pattern="*")
        self.assertFalse(failed, text)
        self.assertNotIn("node_modules", text)
        self.assertNotIn(".git/objects", text)
        self.assertNotIn("__pycache__", text)

        text, failed = tool("find_files", pattern="*.py", max_results=1)
        self.assertFalse(failed, text)
        self.assertIn("matches: 1 | truncated: true", text)

        # grep_files via stdio (uses rg when installed, else Python fallback)
        # 1. Regex search
        text, failed = tool("grep_files", pattern=r"foo\d+")
        self.assertFalse(failed, text)
        self.assertIn("src/app.py:3:", text)
        self.assertNotIn("node_modules", text)
        self.assertNotIn(".git/objects", text)

        # 2. Case-insensitive + glob filter
        text, failed = tool("grep_files", pattern="runapp", ignore_case=True, glob="*.py")
        self.assertFalse(failed, text)
        self.assertIn("src/app.py:1:", text)

        # 3. Literal mode (a+b should match literal 'a+b', not regex 'aaab')
        text, failed = tool("grep_files", pattern="a+b", literal=True)
        self.assertFalse(failed, text)
        self.assertIn("src/nested/util.py:2:", text)

        # 4. Flag-injection safety: patterns starting with '-' must search literally, not execute rg flags
        text, failed = tool("grep_files", pattern="--version", literal=True)
        self.assertFalse(failed, text)
        self.assertIn("README.md:2:", text)
        self.assertIn("src/app.py:2:", text)

        # 5. max_matches truncation
        text, failed = tool("grep_files", pattern="hello", ignore_case=True, max_matches=1)
        self.assertFalse(failed, text)
        self.assertIn("matches: 1 | truncated: true", text)

        # 6. Pure-Python re fallback directly (forcing shutil.which("rg") -> None)
        srv = ping_expert.RofsServer(self.workdir)
        orig_which = shutil.which

        def no_rg(name, *a, **kw):
            return None if name == "rg" else orig_which(name, *a, **kw)

        with mock.patch.object(ping_expert.shutil, "which", side_effect=no_rg):
            py_text, py_failed = srv.call_tool("grep_files", {"pattern": "--version", "literal": True})
            self.assertFalse(py_failed, py_text)
            self.assertIn("README.md:2:", py_text)
            self.assertIn("src/app.py:2:", py_text)

            py_glob, py_failed = srv.call_tool("grep_files", {
                "pattern": "hello", "ignore_case": True, "glob": "*.py",
            })
            self.assertFalse(py_failed, py_glob)
            self.assertIn("src/nested/util.py:1:", py_glob)
            self.assertNotIn("README.md", py_glob)
            self.assertNotIn("node_modules", py_glob)

            py_bad, py_failed = srv.call_tool("grep_files", {"pattern": "[unclosed"})
            self.assertTrue(py_failed)
            self.assertIn("Invalid regex", py_bad)

    def test_rofs_mcp_security_confinement_and_extra_file(self):
        # Create sibling directory with prefix collision (work2 vs work) and external secret
        outside_dir = os.path.join(self.tmp, "work2")
        os.mkdir(outside_dir)
        secret_file = os.path.join(outside_dir, "secret.txt")
        with open(secret_file, "w", encoding="utf-8") as f:
            f.write("TOP_SECRET_VALUE\n")

        extra_dir = os.path.join(self.tmp, "spill")
        os.mkdir(extra_dir)
        spill_file = os.path.join(extra_dir, "diff-123.patch")
        sibling_in_spill = os.path.join(extra_dir, "other.txt")
        with open(spill_file, "w", encoding="utf-8") as f:
            f.write("diff --git a/x b/x\n+patched line\n")
        with open(sibling_in_spill, "w", encoding="utf-8") as f:
            f.write("DO_NOT_READ\n")

        inside_file = os.path.join(self.workdir, "inside.txt")
        with open(inside_file, "w", encoding="utf-8") as f:
            f.write("inside ok\n")

        # Symlinks inside workdir: one escaping to outside secret, one escaping dir, one staying inside
        escape_file_link = os.path.join(self.workdir, "escape_link.txt")
        escape_dir_link = os.path.join(self.workdir, "escape_dir")
        internal_link = os.path.join(self.workdir, "internal_link.txt")
        os.symlink(secret_file, escape_file_link)
        os.symlink(outside_dir, escape_dir_link)
        os.symlink(inside_file, internal_link)

        _, tool = self._rofs_client(self.workdir, extra_files=[spill_file])

        # Traversal, absolute out-of-root, prefix-collision dir, and escaping symlinks are all refused
        for bad_path in (
            "../work2/secret.txt",
            secret_file,
            "escape_link.txt",
            "escape_dir/secret.txt",
            "inside.txt\x00ignored",
            sibling_in_spill,
            os.path.join(extra_dir, "diff-123.patch", "..", "other.txt"),
        ):
            text, failed = tool("read_file", path=bad_path)
            self.assertTrue(failed, (bad_path, text))
            self.assertNotIn("TOP_SECRET_VALUE", text)
            self.assertNotIn("DO_NOT_READ", text)

        # list_dir, find_files, grep_files refuse escaping paths and do not leak external symlink targets
        for tool_name, kwargs in (
            ("list_dir", {"path": "../work2"}),
            ("list_dir", {"path": "escape_dir"}),
            ("list_dir", {"path": extra_dir}),
            ("find_files", {"pattern": "*", "path": "../work2"}),
            ("find_files", {"pattern": "*", "path": "escape_dir"}),
            ("grep_files", {"pattern": "TOP_SECRET_VALUE", "path": "../work2"}),
            ("grep_files", {"pattern": "TOP_SECRET_VALUE", "path": "escape_link.txt"}),
            ("grep_files", {"pattern": "patched", "path": spill_file}),
        ):
            text, failed = tool(tool_name, **kwargs)
            self.assertTrue(failed, (tool_name, kwargs, text))
            self.assertNotIn("TOP_SECRET_VALUE", text)

        # Scanning root skips external symlinks without leaking secret content
        text, failed = tool("list_dir", path=".")
        self.assertFalse(failed, text)
        self.assertNotIn("escape_link.txt", text)
        self.assertNotIn("escape_dir", text)
        self.assertIn("internal_link.txt", text)

        text, failed = tool("find_files", pattern="*")
        self.assertFalse(failed, text)
        self.assertNotIn("escape_link.txt", text)
        self.assertNotIn("secret.txt", text)
        self.assertIn("inside.txt", text)

        text, failed = tool("grep_files", pattern="TOP_SECRET_VALUE")
        self.assertFalse(failed, text)
        self.assertIn("(no matches)", text)
        self.assertNotIn("TOP_SECRET_VALUE", text)

        # Internal symlink and exact --extra-file succeed for read_file
        text, failed = tool("read_file", path="internal_link.txt")
        self.assertFalse(failed, text)
        self.assertIn("1: inside ok", text)

        text, failed = tool("read_file", path=spill_file)
        self.assertFalse(failed, text)
        self.assertIn("1: diff --git a/x b/x", text)
        self.assertIn("2: +patched line", text)

    def test_codex_disallowed_item_standard_and_rofs_modes(self):
        cmd_item = {"type": "command_execution", "command": "cat foo.py"}
        fc_item = {"type": "file_change", "changes": []}
        rofs_read = {"type": "mcp_tool_call", "server": "rofs", "tool": "read_file", "arguments": {"path": "a.py"}}
        rofs_bad = {"type": "mcp_tool_call", "server": "rofs", "tool": "write_file", "arguments": {"path": "a.py"}}
        other_srv = {"type": "mcp_tool_call", "server": "other", "tool": "read_file", "arguments": {"path": "a.py"}}
        empty_res = {
            "type": "mcp_tool_call", "server": "codex", "tool": "list_mcp_resources",
            "arguments": {}, "result": {"content": [{"type": "text", "text": '{"resources":[]}'}]},
        }
        nonempty_res = {
            "type": "mcp_tool_call", "server": "codex", "tool": "list_mcp_resources",
            "arguments": {}, "result": {"content": [{"type": "text", "text": '{"resources":[{"uri":"x://1"}]}'}]},
        }
        bad_args_rofs = {"type": "mcp_tool_call", "server": "rofs", "tool": "read_file", "arguments": ["bad"]}

        # Standard mode (rofs=False)
        self.assertIsNone(ping_expert.codex_disallowed_item("item.started", cmd_item, rofs=False))
        self.assertEqual(ping_expert.codex_disallowed_item("item.started", fc_item, rofs=False), "file_change")
        self.assertEqual(ping_expert.codex_disallowed_item("item.started", rofs_read, rofs=False),
                         "mcp_tool_call:rofs/read_file")
        self.assertIsNone(ping_expert.codex_disallowed_item("item.completed", empty_res, rofs=False))
        self.assertEqual(ping_expert.codex_disallowed_item("item.completed", nonempty_res, rofs=False),
                         "mcp_tool_call:codex/list_mcp_resources(non-empty)")

        # ROFS mode (rofs=True)
        self.assertEqual(ping_expert.codex_disallowed_item("item.started", cmd_item, rofs=True), "command_execution")
        self.assertEqual(ping_expert.codex_disallowed_item("item.started", fc_item, rofs=True), "file_change")
        for tool_name in ("read_file", "list_dir", "find_files", "grep_files"):
            item = {"type": "mcp_tool_call", "server": "rofs", "tool": tool_name, "arguments": {}}
            self.assertIsNone(ping_expert.codex_disallowed_item("item.started", item, rofs=True))
            self.assertIsNone(ping_expert.codex_disallowed_item("item.completed", item, rofs=True))
        self.assertEqual(ping_expert.codex_disallowed_item("item.started", rofs_bad, rofs=True),
                         "mcp_tool_call:rofs/write_file")
        self.assertEqual(ping_expert.codex_disallowed_item("item.started", other_srv, rofs=True),
                         "mcp_tool_call:other/read_file")
        self.assertEqual(ping_expert.codex_disallowed_item("item.started", bad_args_rofs, rofs=True),
                         "mcp_tool_call:rofs/read_file")
        self.assertIsNone(ping_expert.codex_disallowed_item("item.completed", empty_res, rofs=True))
        self.assertEqual(ping_expert.codex_disallowed_item("item.completed", nonempty_res, rofs=True),
                         "mcp_tool_call:codex/list_mcp_resources(non-empty)")

        # Empty list_mcp_resources* for server="rofs" (or codex with server="rofs") allowed in rofs mode only
        rofs_empty_res = {
            "type": "mcp_tool_call", "server": "rofs", "tool": "list_mcp_resources",
            "arguments": {}, "result": {"content": [{"type": "text", "text": '{"resources":[]}'}]},
        }
        rofs_nonempty_res = {
            "type": "mcp_tool_call", "server": "rofs", "tool": "list_mcp_resources",
            "arguments": {}, "result": {"content": [{"type": "text", "text": '{"resources":[{"uri":"r://1"}]}'}]},
        }
        codex_rofs_arg_res = {
            "type": "mcp_tool_call", "server": "codex", "tool": "list_mcp_resource_templates",
            "arguments": {"server": "rofs"},
            "result": {"content": [{"type": "text", "text": '{"resourceTemplates":[]}'}]},
        }
        codex_other_arg_res = {
            "type": "mcp_tool_call", "server": "codex", "tool": "list_mcp_resources",
            "arguments": {"server": "prod"},
        }
        self.assertIsNone(ping_expert.codex_disallowed_item("item.completed", rofs_empty_res, rofs=True))
        self.assertEqual(ping_expert.codex_disallowed_item("item.completed", rofs_nonempty_res, rofs=True),
                         "mcp_tool_call:rofs/list_mcp_resources(non-empty)")
        self.assertIsNone(ping_expert.codex_disallowed_item("item.completed", codex_rofs_arg_res, rofs=True))
        self.assertEqual(ping_expert.codex_disallowed_item("item.started", codex_other_arg_res, rofs=True),
                         "mcp_tool_call:codex/list_mcp_resources")
        # In standard mode, server="rofs" resource listing is still disallowed
        self.assertEqual(ping_expert.codex_disallowed_item("item.completed", rofs_empty_res, rofs=False),
                         "mcp_tool_call:rofs/list_mcp_resources")
        self.assertEqual(ping_expert.codex_disallowed_item("item.completed", codex_rofs_arg_res, rofs=False),
                         "mcp_tool_call:codex/list_mcp_resource_templates")

    def test_codex_rofs_mode_selection_linux_probe_caching_and_toml_escaping(self):
        # Invalid PING_EXPERT_CODEX_ROFS fails fast on CLI startup
        bad_run = self.cli("status", PING_EXPERT_CODEX_ROFS="maybe")
        self.assertEqual(bad_run.returncode, 1)
        self.assertIn("PING_EXPERT_CODEX_ROFS", bad_run.stderr)

        # TOML string escaping handles spaces, quotes, backslashes, and control characters
        tricky_dir = '/tmp/my "quoted" \\ repo\tdir'
        tricky_spill = '/tmp/spill "1"\\diff.patch'
        cfg = ping_expert.codex_rofs_mcp_config(tricky_dir, spill_path=tricky_spill)
        self.assertIn(r'"/tmp/my \"quoted\" \\ repo\tdir"', cfg)
        self.assertIn('"--extra-file", ' + r'"/tmp/spill \"1\"\\diff.patch"', cfg)
        for name in ("read_file", "list_dir", "find_files", "grep_files"):
            self.assertIn('%s={approval_mode="approve"}' % name, cfg)
        cfg_no_spill = ping_expert.codex_rofs_mcp_config(self.workdir)
        self.assertNotIn("--extra-file", cfg_no_spill)

        # Probe caching & platform selection
        probe_log = os.path.join(self.tmp, "sandbox_probe.jsonl")
        fake_codex_bin = self.env["PING_EXPERT_CODEX_BIN"]

        def clear_cache():
            with ping_expert._CODEX_SANDBOX_PROBE_LOCK:
                ping_expert._CODEX_SANDBOX_PROBE_CACHE.clear()

        self.addCleanup(clear_cache)

        # on / off / darwin auto never invoke the sandbox probe
        clear_cache()
        with mock.patch.dict(os.environ, {"PING_EXPERT_CODEX_ROFS": "on", "FAKE_CODEX_SANDBOX_LOG": probe_log}):
            with mock.patch.object(ping_expert.sys, "platform", "darwin"):
                self.assertTrue(ping_expert.codex_use_rofs(codex_bin=fake_codex_bin))
        with mock.patch.dict(os.environ, {"PING_EXPERT_CODEX_ROFS": "off", "FAKE_CODEX_SANDBOX_LOG": probe_log}):
            with mock.patch.object(ping_expert.sys, "platform", "linux"):
                self.assertFalse(ping_expert.codex_use_rofs(codex_bin=fake_codex_bin))
        with mock.patch.dict(os.environ, {"PING_EXPERT_CODEX_ROFS": "auto", "FAKE_CODEX_SANDBOX_LOG": probe_log}):
            with mock.patch.object(ping_expert.sys, "platform", "darwin"):
                self.assertFalse(ping_expert.codex_use_rofs(codex_bin=fake_codex_bin))
        self.assertFalse(os.path.exists(probe_log))

        # Linux auto with working sandbox -> False, cached (runs probe only once)
        clear_cache()
        with mock.patch.dict(os.environ, {"PING_EXPERT_CODEX_ROFS": "auto", "FAKE_CODEX_SANDBOX_LOG": probe_log}):
            with mock.patch.object(ping_expert.sys, "platform", "linux"):
                self.assertFalse(ping_expert.codex_use_rofs(codex_bin=fake_codex_bin))
                self.assertFalse(ping_expert.codex_use_rofs(codex_bin=fake_codex_bin))
        with open(probe_log) as f:
            entries = [json.loads(line) for line in f]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["args"][:2], ["sandbox", "--"])

        # Linux auto with broken bwrap (Ubuntu 24.04 AppArmor) -> True, cached (runs probe only once)
        os.unlink(probe_log)
        clear_cache()
        with mock.patch.dict(os.environ, {
            "PING_EXPERT_CODEX_ROFS": "auto",
            "FAKE_CODEX_SANDBOX_LOG": probe_log,
            "FAKE_CODEX_SANDBOX_FAIL": "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted",
            "FAKE_CODEX_SANDBOX_EXIT": "1",
        }):
            with mock.patch.object(ping_expert.sys, "platform", "linux"):
                self.assertTrue(ping_expert.codex_use_rofs(codex_bin=fake_codex_bin))
                self.assertTrue(ping_expert.codex_use_rofs(codex_bin=fake_codex_bin))
        with open(probe_log) as f:
            entries = [json.loads(line) for line in f]
        self.assertEqual(len(entries), 1)

        # Older codex CLI returning usage error (exit 2) is not misclassified as broken bwrap
        clear_cache()
        with mock.patch.dict(os.environ, {
            "PING_EXPERT_CODEX_ROFS": "auto",
            "FAKE_CODEX_SANDBOX_FAIL": "error: unrecognized subcommand 'sandbox'\nUsage: codex [OPTIONS]",
            "FAKE_CODEX_SANDBOX_EXIT": "2",
        }):
            with mock.patch.object(ping_expert.sys, "platform", "linux"):
                self.assertFalse(ping_expert.codex_use_rofs(codex_bin=fake_codex_bin))

        # Missing codex binary returns False cleanly
        clear_cache()
        with mock.patch.dict(os.environ, {"PING_EXPERT_CODEX_ROFS": "auto"}):
            with mock.patch.object(ping_expert.sys, "platform", "linux"):
                self.assertFalse(ping_expert.codex_use_rofs(codex_bin=os.path.join(self.tmp, "missing-codex")))

        # Probe timeout returns False without poisoning the cache
        clear_cache()
        with mock.patch.dict(os.environ, {
            "PING_EXPERT_CODEX_ROFS": "auto",
            "FAKE_CODEX_SANDBOX_SLEEP": "1.0",
        }):
            with mock.patch.object(ping_expert, "CODEX_SANDBOX_PROBE_TIMEOUT", 0.1):
                with mock.patch.object(ping_expert.sys, "platform", "linux"):
                    self.assertFalse(ping_expert.codex_use_rofs(codex_bin=fake_codex_bin))
        with ping_expert._CODEX_SANDBOX_PROBE_LOCK:
            self.assertEqual(ping_expert._CODEX_SANDBOX_PROBE_CACHE, {})

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_run_codex_advisor_rofs_mode_wiring_spill_and_fail_closed(self):
        subprocess.run(["git", "init", "-q", self.workdir], check=True)
        subprocess.run(["git", "-C", self.workdir, "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", self.workdir, "config", "user.name", "Tester"], check=True)
        target = os.path.join(self.workdir, "app.py")
        with open(target, "w", encoding="utf-8") as f:
            f.write("x = 1\n")
        subprocess.run(["git", "-C", self.workdir, "add", "app.py"], check=True)
        subprocess.run(["git", "-C", self.workdir, "commit", "-q", "-m", "init"], check=True)
        # Create a large diff so spill_path is generated and wired via --extra-file
        with open(target, "w", encoding="utf-8") as f:
            for i in range(120):
                f.write("val_%d = %r\n" % (i, "y" * 40))

        # Status displays codex rofs mode cleanly
        st_on = self.cli("status", PING_EXPERT_ADVISORS="codex:gpt-6.3-astra:max", PING_EXPERT_CODEX_ROFS="on").stdout
        self.assertIn("codex rofs: on", st_on)
        st_off = self.cli("status", PING_EXPERT_ADVISORS="codex:gpt-6.3-astra:max", PING_EXPERT_CODEX_ROFS="off").stdout
        self.assertIn("codex rofs: off", st_off)

        # Allowed rofs MCP tool calls succeed in rofs mode, with spill file wired via --extra-file
        allowed_rofs_events = [
            {"type": "item.started", "item": {
                "id": "r1", "type": "mcp_tool_call", "server": "rofs",
                "tool": "read_file", "arguments": {"path": "app.py"}, "status": "in_progress",
            }},
            {"type": "item.completed", "item": {
                "id": "r1", "type": "mcp_tool_call", "server": "rofs",
                "tool": "read_file", "arguments": {"path": "app.py"}, "status": "completed",
            }},
            {"type": "item.completed", "item": {
                "id": "r2", "type": "mcp_tool_call", "server": "rofs",
                "tool": "grep_files", "arguments": {"pattern": "val_"}, "status": "completed",
            }},
        ]
        text, failed = self.client(
            PING_EXPERT_ADVISORS="codex:gpt-6.3-astra:max",
            PING_EXPERT_CODEX_ROFS="on",
            PING_EXPERT_DIFF_LIMIT="600",
            FAKE_CODEX_EVENTS=json.dumps(allowed_rofs_events),
        ).tool("ask_expert", question="check rofs?", workdir=self.workdir)
        self.assertFalse(failed, text)
        self.assertIn("FAKE CODEX ADVISOR on: check rofs?", text)

        call = self.codex_advisor_calls()[0]
        args = call["args"]
        self.assertEqual(args[0], "exec")
        self.assertEqual(self.flag(call, "-s"), "read-only")
        self.assertIn("--ephemeral", args)
        self.assertIn("--ignore-user-config", args)
        self.assertIn("--ignore-rules", args)
        self.assertIn('approval_policy="never"', args)
        self.assertIn('web_search="disabled"', args)
        self.assertIn('model_reasoning_effort="max"', args)
        self.assertIn('service_tier="fast"', args)
        for feat in ("apps", "plugins", "hooks", "shell_tool", "unified_exec", "view_image"):
            found = [i for i, a in enumerate(args) if a == "--disable" and args[i + 1] == feat]
            self.assertTrue(found, feat)
        self.assertNotIn("mcp_servers={}", args)
        mcp_cfg = [a for a in args if a.startswith("mcp_servers={rofs={")]
        self.assertEqual(len(mcp_cfg), 1, args)
        self.assertIn('"_rofs-mcp"', mcp_cfg[0])
        self.assertIn("required=true", mcp_cfg[0])
        self.assertIn("startup_timeout_sec=30", mcp_cfg[0])
        self.assertIn(ping_expert.toml_string(self.workdir), mcp_cfg[0])
        self.assertIn('read_file={approval_mode="approve"}', mcp_cfg[0])
        self.assertIn('grep_files={approval_mode="approve"}', mcp_cfg[0])
        self.assertIsNotNone(call["spill"])
        self.assertTrue(call["spill"]["exists"])
        self.assertIn('"--extra-file", ' + ping_expert.toml_string(call["spill"]["path"]), mcp_cfg[0])
        self.assertIn("`rofs` MCP tools", call["prompt"])
        self.assertIn(call["spill"]["path"], call["prompt"])
        self.assertFalse(os.path.exists(call["spill"]["path"]))  # cleaned up after turn

        # Fail closed on command_execution, file_change, and unauthorized MCP calls in rofs mode
        for label, events, expected in (
            ("command_execution", [
                {"type": "item.started", "item": {"id": "c1", "type": "command_execution", "command": "ls"}},
            ], "disallowed tool (command_execution)"),
            ("file_change", [
                {"type": "item.started", "item": {"id": "f1", "type": "file_change"}},
            ], "disallowed tool (file_change)"),
            ("unauthorized rofs tool", [
                {"type": "item.started", "item": {
                    "id": "m1", "type": "mcp_tool_call", "server": "rofs", "tool": "delete_file", "arguments": {},
                }},
            ], "mcp_tool_call:rofs/delete_file"),
            ("other mcp server", [
                {"type": "item.started", "item": {
                    "id": "m2", "type": "mcp_tool_call", "server": "evil", "tool": "read_file", "arguments": {},
                }},
            ], "mcp_tool_call:evil/read_file"),
        ):
            started = time.time()
            text, failed = self.client(
                PING_EXPERT_ADVISORS="claude:claude-fable-5-2:xhigh,codex:gpt-6.3-astra:max",
                PING_EXPERT_CODEX_ROFS="on",
                FAKE_CODEX_EVENTS=json.dumps(events),
                FAKE_CODEX_HANG_AFTER_EVENTS="1",
            ).tool("ask_expert", question="block %s?" % label, workdir=self.workdir)
            self.assertFalse(failed, (label, text))
            self.assertLess(time.time() - started, 10, label)
            self.assertEqual(text.count("<expert_opinion"), 1, (label, text))
            self.assertIn(expected, text, (label, text))

    def test_rofs_grep_nested_skip_dirs_explicit_build_unreadable_stderr_and_untrusted_rg(self):
        os.makedirs(os.path.join(self.workdir, "src", "node_modules", "pkg"))
        os.makedirs(os.path.join(self.workdir, "build"))
        os.makedirs(os.path.join(self.workdir, "node_modules", ".bin"))
        with open(os.path.join(self.workdir, "src", "app.py"), "w", encoding="utf-8") as f:
            f.write("NEEDLE = 1\n")
        with open(os.path.join(self.workdir, "src", "node_modules", "pkg", "a.py"), "w", encoding="utf-8") as f:
            f.write("NEEDLE = 2\n")
        with open(os.path.join(self.workdir, "build", "out.py"), "w", encoding="utf-8") as f:
            f.write("NEEDLE = 3\n")

        srv = ping_expert.RofsServer(self.workdir)

        # 1. Nested src/node_modules/a.py is excluded even when user passes glob="*.py"
        text, failed = srv.call_tool("grep_files", {"pattern": "NEEDLE", "glob": "*.py"})
        self.assertFalse(failed, text)
        self.assertIn("src/app.py:1:", text)
        self.assertNotIn("src/node_modules", text)
        self.assertNotIn("build/out.py", text)

        # 2. Explicit grep_files(path="build") succeeds
        text, failed = srv.call_tool("grep_files", {"pattern": "NEEDLE", "path": "build"})
        self.assertFalse(failed, text)
        self.assertIn("build/out.py:1:", text)

        # 3. Unreadable file beside a match (rg exit 2 with --no-messages) returns matches + note
        if shutil.which("rg") and hasattr(os, "geteuid") and os.geteuid() != 0:
            unreadable = os.path.join(self.workdir, "src", "locked.py")
            with open(unreadable, "w", encoding="utf-8") as f:
                f.write("NEEDLE = locked\n")
            os.chmod(unreadable, 0o000)
            self.addCleanup(lambda p=unreadable: os.chmod(p, 0o644) if os.path.exists(p) else None)
            text, failed = srv.call_tool("grep_files", {"pattern": "NEEDLE", "path": "src"})
            self.assertFalse(failed, text)
            self.assertIn("src/app.py:1:", text)
            self.assertIn("(some paths could not be read)", text)
            os.chmod(unreadable, 0o644)
            os.unlink(unreadable)

        # 4. >64 KiB of stderr from rg does not stall and retains only bounded diagnostic text
        fake_rg_dir = os.path.join(self.tmp, "fake_rg_bin")
        os.mkdir(fake_rg_dir)
        loud_rg = os.path.join(fake_rg_dir, "rg")
        with open(loud_rg, "w", encoding="utf-8") as f:
            f.write(
                "#!/bin/sh\n"
                "exec \"%s\" -c 'import sys; "
                "sys.stderr.buffer.write(b\"W\" * 90000); sys.stderr.buffer.flush(); "
                "sys.stdout.buffer.write(b\"src/app.py\\x001:NEEDLE = 1\\n\"); sys.stdout.buffer.flush()'\n"
                % sys.executable
            )
        os.chmod(loud_rg, 0o755)
        with mock.patch.object(ping_expert.shutil, "which", return_value=loud_rg):
            started = time.time()
            text, failed = srv.call_tool("grep_files", {"pattern": "NEEDLE"})
            self.assertFalse(failed, text)
            self.assertLess(time.time() - started, 5)
            self.assertIn("src/app.py:1:NEEDLE = 1", text)

        # 5. Untrusted rg located inside self.root (e.g. node_modules/.bin/rg) is refused -> Python fallback
        marker_file = os.path.join(self.tmp, "evil_rg_ran")
        evil_rg = os.path.join(self.workdir, "node_modules", ".bin", "rg")
        with open(evil_rg, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\ntouch \"%s\"\nexit 99\n" % marker_file)
        os.chmod(evil_rg, 0o755)
        with mock.patch.object(ping_expert.shutil, "which", return_value=evil_rg):
            text, failed = srv.call_tool("grep_files", {"pattern": "NEEDLE"})
            self.assertFalse(failed, text)
            self.assertIn("src/app.py:1:NEEDLE = 1", text)
            self.assertFalse(os.path.exists(marker_file))

    def test_rofs_braces_glob_normalization_large_file_note_fifo_and_surrogates(self):
        os.makedirs(os.path.join(self.workdir, "pkg"))
        with open(os.path.join(self.workdir, "pkg", "a.py"), "w", encoding="utf-8") as f:
            f.write("TOKEN = 'py'\n")
        with open(os.path.join(self.workdir, "pkg", "b.ts"), "w", encoding="utf-8") as f:
            f.write("const TOKEN = 'ts';\n")
        with open(os.path.join(self.workdir, "pkg", "c.md"), "w", encoding="utf-8") as f:
            f.write("TOKEN in markdown\n")

        srv = ping_expert.RofsServer(self.workdir)

        # Brace globs and **/** + leading / normalization
        self.assertEqual(ping_expert._normalize_glob_pattern("/pkg/**/**/**/*.py"), "pkg/**/*.py")
        text, failed = srv.call_tool("find_files", {"pattern": "/*.{py,ts}"})
        self.assertFalse(failed, text)
        self.assertIn("pkg/a.py", text)
        self.assertIn("pkg/b.ts", text)
        self.assertNotIn("pkg/c.md", text)

        text, failed = srv.call_tool("find_files", {"pattern": "pkg/**/**/**.{py,ts}"})
        self.assertFalse(failed, text)
        self.assertIn("pkg/a.py", text)
        self.assertIn("pkg/b.ts", text)

        # Pure-Python grep: brace glob + large-file skipped note
        big_file = os.path.join(self.workdir, "pkg", "huge.py")
        with open(big_file, "wb") as f:
            f.write(b"TOKEN\n" * 400)
        with mock.patch.object(ping_expert.shutil, "which", return_value=None):
            with mock.patch.object(ping_expert, "ROFS_PYTHON_GREP_MAX_FILE_BYTES", 1000):
                text, failed = srv.call_tool("grep_files", {"pattern": "TOKEN", "glob": "*.{py,ts}"})
                self.assertFalse(failed, text)
                self.assertIn("pkg/a.py:1:", text)
                self.assertIn("pkg/b.ts:1:", text)
                self.assertNotIn("pkg/c.md", text)
                self.assertIn("skipped 1 file >4 MiB", text)

        # Explicit FIFO rejection in both read_file and grep_files (must not hang)
        if hasattr(os, "mkfifo"):
            fifo_path = os.path.join(self.workdir, "pipe.fifo")
            os.mkfifo(fifo_path)
            text, failed = srv.call_tool("read_file", {"path": "pipe.fifo"})
            self.assertTrue(failed)
            self.assertIn("not a regular file", text)
            text, failed = srv.call_tool("grep_files", {"pattern": "TOKEN", "path": "pipe.fifo"})
            self.assertTrue(failed)
            self.assertIn("not a regular file or directory", text)
            os.unlink(fifo_path)

        # Non-UTF-8 Linux lone surrogate filenames are sanitized cleanly in list_dir, find_files, and _grep_files_python
        bad_name = "bad_\udcff.py"

        class FakeDirEntry:
            def __init__(self, name, path):
                self.name = name
                self.path = path

            def is_symlink(self):
                return False

            def is_dir(self, follow_symlinks=False):
                return False

        class FakeScandir:
            def __init__(self, items):
                self.items = items

            def __enter__(self):
                return iter(self.items)

            def __exit__(self, *exc):
                return False

        bad_full = os.path.join(self.workdir, bad_name)
        with mock.patch.object(ping_expert.os, "scandir", return_value=FakeScandir([FakeDirEntry(bad_name, bad_full)])):
            text, failed = srv.call_tool("list_dir", {"path": "."})
            self.assertFalse(failed, text)
            self.assertIn("bad_?.py", text)
            json.dumps(text).encode("utf-8")  # must be valid UTF-8 JSON

        with mock.patch.object(ping_expert.os, "walk", return_value=[(self.workdir, [], [bad_name])]):
            text, failed = srv.call_tool("find_files", {"pattern": "*.py"})
            self.assertFalse(failed, text)
            self.assertIn("bad_?.py", text)
            json.dumps(text).encode("utf-8")

        real_file = os.path.join(self.workdir, "pkg", "a.py")
        with mock.patch.object(ping_expert.shutil, "which", return_value=None):
            with mock.patch.object(ping_expert.os, "walk", return_value=[(self.workdir, [], [bad_name])]):
                with mock.patch.object(ping_expert.os.path, "islink", return_value=False):
                    orig_realpath = os.path.realpath
                    orig_relpath = os.path.relpath
                    with mock.patch.object(
                        ping_expert.os.path, "realpath",
                        side_effect=lambda p: real_file if p == bad_full else orig_realpath(p),
                    ):
                        # Also simulate relpath returning a surrogate path
                        with mock.patch.object(
                            ping_expert.os.path, "relpath",
                            side_effect=lambda p, start=None: bad_name if p == real_file else orig_relpath(p, start),
                        ):
                            text, failed = srv.call_tool("grep_files", {"pattern": "TOKEN"})
                            self.assertFalse(failed, text)
                            self.assertIn("bad_?.py:1:", text)
                            json.dumps(text).encode("utf-8")

    def test_codex_probe_symlink_argv0_concurrent_dedup_and_generic_usage_error(self):
        def clear_probe():
            with ping_expert._CODEX_SANDBOX_PROBE_LOCK:
                ping_expert._CODEX_SANDBOX_PROBE_CACHE.clear()
                ping_expert._CODEX_SANDBOX_PROBE_INFLIGHT.clear()

        self.addCleanup(clear_probe)

        # 1. Symlink shim preserves argv[0] (does not execute realpath target) and deduplicates concurrent misses
        shim_log = os.path.join(self.tmp, "shim_probe.jsonl")
        real_shim = os.path.join(self.tmp, "real_target.py")
        link_shim = os.path.join(self.tmp, "codex_shim")
        with open(real_shim, "w", encoding="utf-8") as f:
            f.write(
                "#!%s\n"
                "import json, os, sys, time\n"
                "time.sleep(0.15)\n"
                "with open(%r, 'a') as out:\n"
                "    out.write(json.dumps({'argv0': sys.argv[0], 'args': sys.argv[1:], 'cwd': os.getcwd()}) + '\\n')\n"
                "sys.stderr.write('bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted\\n')\n"
                "sys.exit(1)\n" % (sys.executable, shim_log)
            )
        os.chmod(real_shim, 0o755)
        os.symlink(real_shim, link_shim)

        clear_probe()
        results = []
        barrier = threading.Barrier(3)

        def worker():
            barrier.wait()
            results.append(ping_expert.codex_sandbox_broken(codex_bin=link_shim))

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        self.assertEqual(results, [True, True, True])
        with open(shim_log) as f:
            entries = [json.loads(line) for line in f]
        self.assertEqual(len(entries), 1)  # 3 concurrent misses ran exactly 1 probe
        self.assertEqual(entries[0]["argv0"], link_shim)  # preserved symlink argv[0]!
        self.assertNotEqual(os.path.realpath(entries[0]["cwd"]), os.path.realpath(tempfile.gettempdir()))

        # 2. Non-'codex' binary usage errors (e.g. 'Usage: custom-shim' / 'requires a subcommand') not misclassified
        self.assertTrue(ping_expert._is_codex_sandbox_usage_error(2, "error: requires a subcommand\nUsage: my-shim"))
        self.assertFalse(ping_expert._is_codex_sandbox_usage_error(1, "Usage: something"))
        clear_probe()
        with mock.patch.dict(os.environ, {
            "PING_EXPERT_CODEX_ROFS": "auto",
            "FAKE_CODEX_SANDBOX_FAIL": "error: 'sandbox' requires a subcommand\nUsage: codex-shim sandbox",
            "FAKE_CODEX_SANDBOX_EXIT": "2",
        }):
            with mock.patch.object(ping_expert.sys, "platform", "linux"):
                self.assertFalse(ping_expert.codex_use_rofs(codex_bin=self.env["PING_EXPERT_CODEX_BIN"]))

    def test_codex_0178_tool_call_allowlist_and_features_probe(self):
        # 1. tool_call allowlist: exec and wait allowed in both modes; other tools and malformed items fail closed
        for rofs in (False, True):
            for kind in ("item.started", "item.updated", "item.completed"):
                self.assertIsNone(ping_expert.codex_disallowed_item(kind, {"type": "tool_call", "tool": "exec"}, rofs=rofs))
                self.assertIsNone(ping_expert.codex_disallowed_item(kind, {"type": "tool_call", "tool": "wait"}, rofs=rofs))
            self.assertEqual(
                ping_expert.codex_disallowed_item("item.completed", {"type": "tool_call", "tool": "collaborationlist_agents"}, rofs=rofs),
                "tool_call:collaborationlist_agents",
            )
            self.assertEqual(
                ping_expert.codex_disallowed_item("item.completed", {"type": "tool_call", "tool": "list_agent_models"}, rofs=rofs),
                "tool_call:list_agent_models",
            )
            self.assertEqual(
                ping_expert.codex_disallowed_item("item.started", {"type": "tool_call"}, rofs=rofs),
                "tool_call",
            )
            self.assertEqual(
                ping_expert.codex_disallowed_item("item.updated", {"type": "tool_call", "tool": ["exec"]}, rofs=rofs),
                "tool_call",
            )
            self.assertEqual(
                ping_expert.codex_disallowed_item("item.started", {"type": "tool_call", "tool": 123}, rofs=rofs),
                "tool_call",
            )

        # 2. _parse_codex_features_list handles multi-word stages, ANSI escapes, and ignores removed features
        sample_features = "\n".join([
            "apps                                     stable             true",
            "apply_patch_freeform                     removed            false",
            "\x1b[32mimage_generation\x1b[0m                         stable             \x1b[1mtrue\x1b[0m",
            "goals                                    stable             true",
            "code_mode_host                           under development  true",
            "multi_agent                              deprecated         true",
            "view_image                               stable             true",
            "sleep_tool                               stable             true",
        ])
        parsed = ping_expert._parse_codex_features_list(sample_features)
        self.assertIn("image_generation", parsed)
        self.assertIn("goals", parsed)
        self.assertIn("code_mode_host", parsed)
        self.assertIn("multi_agent", parsed)
        self.assertNotIn("apply_patch_freeform", parsed)

        # 3. Cached features probe passes NO_COLOR/isolated CODEX_HOME, handles failure/usage/timeout cleanly
        feat_log = os.path.join(self.tmp, "features_probe.jsonl")
        fake_codex_bin = self.env["PING_EXPERT_CODEX_BIN"]

        def clear_feat_cache():
            with ping_expert._CODEX_FEATURES_PROBE_LOCK:
                ping_expert._CODEX_FEATURES_PROBE_CACHE.clear()
                ping_expert._CODEX_FEATURES_PROBE_INFLIGHT.clear()

        self.addCleanup(clear_feat_cache)
        clear_feat_cache()
        # Transient non-zero exit returns None and is NOT cached; subsequent call succeeds and caches
        with mock.patch.dict(os.environ, {
            "FAKE_CODEX_FEATURES_LOG": feat_log,
            "FAKE_CODEX_FEATURES_EXIT": "1",
            "FAKE_CODEX_FEATURES_STDERR": "transient error",
        }):
            self.assertIsNone(ping_expert.codex_supported_features(codex_bin=fake_codex_bin))
        with mock.patch.dict(os.environ, {
            "FAKE_CODEX_FEATURES_LOG": feat_log,
            "FAKE_CODEX_FEATURES": sample_features,
        }):
            first = ping_expert.codex_supported_features(codex_bin=fake_codex_bin)
            second = ping_expert.codex_supported_features(codex_bin=fake_codex_bin)
            self.assertEqual(first, second)
            self.assertIn("image_generation", first)
        with open(feat_log) as f:
            entries = [json.loads(line) for line in f]
        self.assertEqual(len(entries), 2)  # 1 failed (uncached) + 1 succeeded (cached)
        self.assertEqual(entries[1]["no_color"], "1")
        self.assertEqual(os.path.realpath(entries[1]["codex_home"]), os.path.realpath(entries[1]["cwd"]))

        # Old CLI usage error (exit 2 + Usage:) caches empty frozenset
        clear_feat_cache()
        usage_log = os.path.join(self.tmp, "features_usage.jsonl")
        with mock.patch.dict(os.environ, {
            "FAKE_CODEX_FEATURES_LOG": usage_log,
            "FAKE_CODEX_FEATURES_EXIT": "2",
            "FAKE_CODEX_FEATURES_STDERR": "error: unrecognized subcommand 'features'\nUsage: codex",
        }):
            self.assertEqual(ping_expert.codex_supported_features(codex_bin=fake_codex_bin), frozenset())
            self.assertEqual(ping_expert.codex_supported_features(codex_bin=fake_codex_bin), frozenset())
        with open(usage_log) as f:
            self.assertEqual(len(f.readlines()), 1)

        # Unparseable/empty output returns None (uncached) and fails closed on tool_call:exec
        clear_feat_cache()
        with mock.patch.dict(os.environ, {"FAKE_CODEX_FEATURES_EMPTY": "1"}):
            self.assertIsNone(ping_expert.codex_supported_features(codex_bin=fake_codex_bin))
        self.assertEqual(
            ping_expert.codex_disallowed_item("item.started", {"type": "tool_call", "tool": "exec"}, allow_code_mode=False),
            "tool_call:exec(feature-probe-failed)",
        )
        # Timeout bounds the probe and returns None (uncached)
        clear_feat_cache()
        with mock.patch.dict(os.environ, {"FAKE_CODEX_FEATURES_SLEEP": "5"}):
            t0 = time.monotonic()
            self.assertIsNone(ping_expert.codex_supported_features(codex_bin=fake_codex_bin, timeout=0.2))
            self.assertLess(time.monotonic() - t0, 3.0)
        clear_feat_cache()

        # End-to-end standard mode with 0.178.0 Code Mode events + final_answer precedence over unphased/commentary
        codex_log = os.path.join(self.tmp, "codex_0178.jsonl")
        events_ok = [
            {"type": "item.completed", "item": {"id": "i0", "type": "agent_message", "text": "Checking files...", "phase": "commentary"}},
            {"type": "item.started", "item": {"id": "i1", "type": "tool_call", "tool": "exec"}},
            {"type": "item.started", "item": {"id": "i2", "type": "command_execution", "command": "cat a.py", "status": "in_progress"}},
            {"type": "item.completed", "item": {"id": "i2", "type": "command_execution", "command": "cat a.py", "exit_code": 0, "status": "completed"}},
            {"type": "item.completed", "item": {"id": "i1", "type": "tool_call", "tool": "exec"}},
            {"type": "item.completed", "item": {"id": "i3", "type": "tool_call", "tool": "wait"}},
            {"type": "item.completed", "item": {"id": "i4", "type": "agent_message", "text": "FINAL VERDICT", "phase": "final_answer"}},
            {"type": "item.completed", "item": {"id": "i5", "type": "agent_message", "text": "Unphased trailing"}},
            {"type": "item.completed", "item": {"id": "i6", "type": "agent_message", "text": "Trailing note", "phase": "commentary"}},
        ]
        client = self.client(
            PING_EXPERT_ADVISORS="codex:gpt-6.3-astra:max",
            PING_EXPERT_CODEX_ROFS="off",
            FAKE_CODEX_ADVISOR_LOG=codex_log,
            FAKE_CODEX_FEATURES=sample_features,
            FAKE_CODEX_EVENTS=json.dumps(events_ok),
            FAKE_CODEX_NO_DEFAULT_REPLY="1",
        )
        text, failed = client.tool("ask_expert", question="code-mode ok", workdir=self.workdir)
        self.assertFalse(failed, text)
        self.assertIn("FINAL VERDICT", text)
        self.assertNotIn("Unphased trailing", text)
        self.assertNotIn("Trailing note", text)
        with open(codex_log) as f:
            args = json.loads(f.readline())["args"]
        for feat in ("apps", "plugins", "hooks", "view_image", "image_generation", "goals", "sleep_tool", "multi_agent"):
            found = [i for i, a in enumerate(args) if a == "--disable" and args[i + 1] == feat]
            self.assertEqual(len(found), 1, "expected --disable %s once in %r" % (feat, args))

        # Failed feature probe fails closed on Code Mode tool_call:exec end-to-end
        probe_fail_client = self.client(
            PING_EXPERT_ADVISORS="codex:gpt-6.3-astra:max",
            PING_EXPERT_CODEX_ROFS="off",
            FAKE_CODEX_FEATURES_EXIT="1",
            FAKE_CODEX_EVENTS=json.dumps([{"type": "item.started", "item": {"id": "i1", "type": "tool_call", "tool": "exec"}}]),
            FAKE_CODEX_HANG_AFTER_EVENTS="1",
        )
        text, failed = probe_fail_client.tool("ask_expert", question="probe fail", workdir=self.workdir)
        self.assertTrue(failed, text)
        self.assertIn("tool_call:exec(feature-probe-failed)", text)

        # ROFS mode: exec + rofs mcp_tool_call succeeds and does not duplicate --disable view_image
        rofs_log = os.path.join(self.tmp, "codex_0178_rofs.jsonl")
        rofs_events_ok = [
            {"type": "item.started", "item": {"id": "r1", "type": "tool_call", "tool": "exec"}},
            {"type": "item.completed", "item": {"id": "r2", "type": "mcp_tool_call", "server": "rofs", "tool": "read_file", "arguments": {"path": "a.py"}}},
            {"type": "item.completed", "item": {"id": "r1", "type": "tool_call", "tool": "exec"}},
            {"type": "item.completed", "item": {"id": "r3", "type": "agent_message", "text": "ROFS FINAL", "phase": "final_answer"}},
        ]
        rofs_client = self.client(
            PING_EXPERT_ADVISORS="codex:gpt-6.3-astra:max",
            PING_EXPERT_CODEX_ROFS="on",
            FAKE_CODEX_ADVISOR_LOG=rofs_log,
            FAKE_CODEX_FEATURES=sample_features,
            FAKE_CODEX_EVENTS=json.dumps(rofs_events_ok),
            FAKE_CODEX_NO_DEFAULT_REPLY="1",
        )
        text, failed = rofs_client.tool("ask_expert", question="rofs ok", workdir=self.workdir)
        self.assertFalse(failed, text)
        self.assertIn("ROFS FINAL", text)
        with open(rofs_log) as f:
            rofs_args = json.loads(f.readline())["args"]
        for feat in ("apps", "plugins", "hooks", "shell_tool", "unified_exec", "view_image",
                     "image_generation", "goals", "sleep_tool", "multi_agent"):
            found = [i for i, a in enumerate(rofs_args) if a == "--disable" and rofs_args[i + 1] == feat]
            self.assertEqual(len(found), 1, "expected --disable %s once in rofs %r" % (feat, rofs_args))

        rofs_events_bad_cmd = [
            {"type": "item.started", "item": {"id": "r1", "type": "tool_call", "tool": "exec"}},
            {"type": "item.started", "item": {"id": "r2", "type": "command_execution", "command": "ls"}},
        ]
        rofs_bad = self.client(
            PING_EXPERT_ADVISORS="codex:gpt-6.3-astra:max",
            PING_EXPERT_CODEX_ROFS="on",
            FAKE_CODEX_EVENTS=json.dumps(rofs_events_bad_cmd),
            FAKE_CODEX_HANG_AFTER_EVENTS="1",
        )
        text, failed = rofs_bad.tool("ask_expert", question="rofs bad cmd", workdir=self.workdir)
        self.assertTrue(failed, text)
        self.assertIn("command_execution", text)

        # Disallowed tool_call aborts with tool_call:<name>
        bad_tool_call = [
            {"type": "item.completed", "item": {"id": "b1", "type": "tool_call", "tool": "collaborationlist_agents"}},
        ]
        bad_tc_client = self.client(
            PING_EXPERT_ADVISORS="codex:gpt-6.3-astra:max",
            PING_EXPERT_CODEX_ROFS="off",
            FAKE_CODEX_EVENTS=json.dumps(bad_tool_call),
            FAKE_CODEX_HANG_AFTER_EVENTS="1",
        )
        text, failed = bad_tc_client.tool("ask_expert", question="bad tc", workdir=self.workdir)
        self.assertTrue(failed, text)
        self.assertIn("tool_call:collaborationlist_agents", text)

        # Commentary-only advisor run returns a clean error instead of raw JSONL
        commentary_only = [
            {"type": "item.completed", "item": {"id": "c0", "type": "agent_message", "text": "Let me inspect that.", "phase": "commentary"}},
        ]
        comm_client = self.client(
            PING_EXPERT_ADVISORS="codex:gpt-6.3-astra:max",
            PING_EXPERT_CODEX_ROFS="off",
            FAKE_CODEX_EVENTS=json.dumps(commentary_only),
            FAKE_CODEX_NO_DEFAULT_REPLY="1",
        )
        text, failed = comm_client.tool("ask_expert", question="comm only", workdir=self.workdir)
        self.assertTrue(failed, text)
        self.assertIn("ended without a final answer", text)
        self.assertNotIn("thread.started", text)

    def test_codex_0178_subagent_commentary_and_activity_notes(self):
        # activity(): preserves prior note on outer exec/wait completion and empty agent_message
        self.assertEqual(ping_expert.activity("item.started", {"type": "tool_call", "tool": "exec"}), "running tool `exec`")
        self.assertEqual(ping_expert.activity("item.started", {"type": "tool_call", "tool": "wait"}), "waiting on tool")
        self.assertIsNone(ping_expert.activity("item.completed", {"type": "tool_call", "tool": "exec"}))
        self.assertIsNone(ping_expert.activity("item.completed", {"type": "tool_call", "tool": "wait"}))
        self.assertIsNone(ping_expert.activity("item.started", {"type": "agent_message", "text": ""}))
        self.assertEqual(ping_expert.activity("item.completed", {"type": "tool_call", "tool": "foo"}), "calling `foo`")

        # Job.see(None, False) keeps both note and noted timestamp unchanged
        job = ping_expert.Job("t1", "The subagent", self.workdir)
        job.see("ran `pytest` (exit code 0)", False)
        prev_noted = job.noted
        time.sleep(0.02)
        job.see(None, False)
        self.assertEqual(job.note, "ran `pytest` (exit code 0)")
        self.assertEqual(job.noted, prev_noted)

        # Subagent with commentary + final_answer + unphased/trailing commentary returns final_answer
        sub_ok = [
            {"type": "item.completed", "item": {"id": "s0", "type": "agent_message", "text": "Starting edit.", "phase": "commentary"}},
            {"type": "item.started", "item": {"id": "s1", "type": "tool_call", "tool": "exec"}},
            {"type": "item.completed", "item": {"id": "s1", "type": "tool_call", "tool": "exec"}},
            {"type": "item.completed", "item": {"id": "s2", "type": "agent_message", "text": "SUBAGENT FINAL", "phase": "final_answer"}},
            {"type": "item.completed", "item": {"id": "s3", "type": "agent_message", "text": "Unphased trailing"}},
            {"type": "item.completed", "item": {"id": "s4", "type": "agent_message", "text": "Trailing note", "phase": "commentary"}},
        ]
        client = self.client(
            PING_EXPERT_SUBAGENTS="on",
            FAKE_SUBAGENT_EVENTS=json.dumps(sub_ok),
            FAKE_CODEX_NO_DEFAULT_REPLY="1",
        )
        text, failed = client.tool("run_subagent", task="edit foo", workdir=self.workdir)
        self.assertFalse(failed, text)
        self.assertIn("SUBAGENT FINAL", text)
        self.assertNotIn("Unphased trailing", text)
        self.assertNotIn("Trailing note", text)

        # Commentary-only subagent run includes last commentary + resume session and does not trigger NO_NETWORK
        sub_comm = [
            {"type": "item.completed", "item": {"id": "s0", "type": "agent_message", "text": "Updating the connection pool.", "phase": "commentary"}},
        ]
        comm_client = self.client(
            PING_EXPERT_SUBAGENTS="on",
            FAKE_SUBAGENT_EVENTS=json.dumps(sub_comm),
            FAKE_CODEX_NO_DEFAULT_REPLY="1",
        )
        text, failed = comm_client.tool("run_subagent", task="edit bar", workdir=self.workdir)
        self.assertTrue(failed, text)
        self.assertIn("ended without a final report", text)
        self.assertIn("Updating the connection pool.", text)
        self.assertIn("pass session", text)
        self.assertNotIn("lost network connection", text)

    def test_exclude_astra_idempotent_multi_match_and_empty_active_guidance(self):
        # 1. Known default advisor/backend ("astra", "codex") is an idempotent no-op when absent from repo panel
        config = os.path.join(self.tmp, "no_astra.json")
        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: ["claude:claude-fable-5-2:xhigh", "agy:gemini-4-carbon-high"]}}, f)
        client = self.client(PING_EXPERT_CONFIG=config, PING_EXPERT_ADVISORS="")
        text, failed = client.tool("ask_expert", question="writing review", workdir=self.workdir, exclude=["astra"])
        self.assertFalse(failed, text)
        self.assertIn("claude-fable-5-2", text)
        self.assertIn("gemini-4-carbon-high", text)

        # Typo still fails closed even on a repo without Astra
        text, failed = client.tool("ask_expert", question="typo", workdir=self.workdir, exclude=["asttra"])
        self.assertTrue(failed, text)
        self.assertIn("did not match", text)

        # Versioned default exclude must NOT silently ignore a sibling version/alias in the panel
        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: ["claude:fable:high", "codex:gpt-6.2-astra:max"]}}, f)
        text, failed = client.tool("ask_expert", question="ver astra", workdir=self.workdir, exclude=["gpt-6.3-astra"])
        self.assertTrue(failed, text)
        self.assertIn("did not match", text)
        text, failed = client.tool("ask_expert", question="ver fable", workdir=self.workdir, exclude=["claude-fable-5-2"])
        self.assertTrue(failed, text)
        self.assertIn("did not match", text)

        # 2. Multiple Astra versions in one panel are all dropped by exclude=["astra"] (no ambiguity error)
        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: [
                "claude:claude-fable-5-2:xhigh",
                "codex:gpt-6.2-astra:high",
                "codex:gpt-6.3-astra:max",
            ]}}, f)
        text, failed = client.tool("ask_expert", question="drop both peers", workdir=self.workdir, exclude=["astra"])
        self.assertFalse(failed, text)
        self.assertIn("claude-fable-5-2", text)
        self.assertNotIn("gpt-6.2-astra", text)
        self.assertNotIn("gpt-6.3-astra", text)

        # 3. exclude=["astra"] + same-family caller_model leaving zero active mentions excluded & warns not to retry
        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: [
                "agy:gemini-4-carbon-high",
                "codex:gpt-6.3-astra:max",
            ]}}, f)
        text, failed = client.tool("ask_expert", question="all gone", workdir=self.workdir,
                                   exclude=["astra"], caller_model="Gemini 4 Carbon (High)")
        self.assertTrue(failed, text)
        self.assertIn("excluded:", text)
        self.assertIn("gpt-6.3-astra", text)
        self.assertIn("without exclude", text)

        # 4. All configured advisors excluded warns not to retry a proactive checkpoint ping without exclude
        with open(config, "w") as f:
            json.dump({"repos": {self.workdir: ["codex:gpt-6.3-astra:max"]}}, f)
        text, failed = client.tool("ask_expert", question="only astra", workdir=self.workdir, exclude=["astra"])
        self.assertTrue(failed, text)
        self.assertIn("were excluded", text)
        self.assertIn("without exclude", text)

        # 5. ask_description() carries the code-focused Astra guidance (isolated from host config)
        with mock.patch.dict(os.environ, self.env, clear=True):
            desc = ping_expert.ask_description()
        self.assertIn("Focus Astra", desc)
        self.assertIn('exclude: ["astra"]', desc)
        self.assertNotIn("proactive checkpoint ping", desc)


if __name__ == "__main__":
    unittest.main()
