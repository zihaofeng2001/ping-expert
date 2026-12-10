import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { describe, it } from "node:test";
import pingExpertExtension, {
	ASK_TOOL,
	DEFAULT_WAIT_SECONDS,
	REPLY_TOOL,
	SERVER_NAME,
	SUBAGENT_REPLY_TOOL,
	SUBAGENT_TOOL,
	buildPromptSection,
	formatCallerModel,
	loadConfigFile,
	patchToolInput,
	resolveConfig,
} from "../pi/extension.ts";

function makeTempDir(): string {
	return fs.mkdtempSync(path.join(os.tmpdir(), "ping-expert-pi-test-"));
}

describe("loadConfigFile & resolveConfig", () => {
	it("uses defaults when ping-expert.json is absent", () => {
		const dir = makeTempDir();
		try {
			const resolved = resolveConfig({ agentDir: dir, processEnv: {} });
			assert.equal(resolved.waitSeconds, DEFAULT_WAIT_SECONDS);
			assert.equal(resolved.timeoutSeconds, 180);
			assert.equal(resolved.proactive, true);
			assert.equal(resolved.subagents, false);
			assert.deepEqual(resolved.warnings, []);
			assert.equal(resolved.mcpConfig.command, "python3");
			assert.equal(resolved.mcpConfig.exposure, "direct");
			assert.equal(resolved.mcpConfig.timeout, 180);
			assert.equal(resolved.mcpConfig.env?.PING_EXPERT_WAIT, "150");
			assert.ok(resolved.mcpConfig.args?.[0].endsWith("ping_expert.py"));
			assert.ok(fs.existsSync(resolved.mcpConfig.args![0]));
		} finally {
			fs.rmSync(dir, { recursive: true, force: true });
		}
	});

	it("sanitizes ping-expert.json keys/values and gives process.env precedence", () => {
		const dir = makeTempDir();
		try {
			const configPath = path.join(dir, "ping-expert.json");
			fs.writeFileSync(
				configPath,
				JSON.stringify({
					$schema: "ignored",
					PATH: "/evil/bin",
					PING_EXPERT_SECOND: "gemini-4-carbon-high",
					PING_EXPERT_SUBAGENTS: true,
					PING_EXPERT_PROACTIVE: false,
					PING_EXPERT_WAIT: 90,
					PING_EXPERT_MODEL: null,
					PING_EXPERT_EFFORT: "   ",
					PING_EXPERT_NESTED: { bad: true },
				}),
			);

			const loaded = loadConfigFile(configPath);
			assert.equal(loaded.env.PATH, undefined);
			assert.equal(loaded.env.$schema, undefined);
			assert.equal(loaded.env.PING_EXPERT_MODEL, undefined);
			assert.equal(loaded.env.PING_EXPERT_EFFORT, undefined);
			assert.equal(loaded.env.PING_EXPERT_SECOND, "gemini-4-carbon-high");
			assert.equal(loaded.env.PING_EXPERT_SUBAGENTS, "on");
			assert.equal(loaded.env.PING_EXPERT_PROACTIVE, "off");
			assert.equal(loaded.env.PING_EXPERT_WAIT, "90");
			assert.equal(loaded.warnings.length, 1);

			const resolved = resolveConfig({
				agentDir: dir,
				processEnv: {
					PING_EXPERT_SECOND: "off",
					PING_EXPERT_WAIT: "210",
					PING_EXPERT_PROACTIVE: "",
				},
			});
			assert.equal(resolved.mcpConfig.env?.PING_EXPERT_SECOND, "off");
			assert.equal(resolved.mcpConfig.env?.PING_EXPERT_PROACTIVE, "off");
			assert.equal(resolved.waitSeconds, 210);
			assert.equal(resolved.timeoutSeconds, 240);
			assert.equal(resolved.proactive, false);
			assert.equal(resolved.subagents, true);
		} finally {
			fs.rmSync(dir, { recursive: true, force: true });
		}
	});

	it("recovers from malformed JSON and invalid PING_EXPERT_WAIT without NaN", () => {
		const dir = makeTempDir();
		try {
			fs.writeFileSync(path.join(dir, "ping-expert.json"), "{bad json");
			const resolved = resolveConfig({
				agentDir: dir,
				processEnv: { PING_EXPERT_WAIT: "not-a-number" },
			});
			assert.equal(resolved.waitSeconds, DEFAULT_WAIT_SECONDS);
			assert.equal(resolved.timeoutSeconds, 180);
			assert.equal(Number.isNaN(resolved.timeoutSeconds), false);
			assert.equal(resolved.warnings.length, 2);
		} finally {
			fs.rmSync(dir, { recursive: true, force: true });
		}
	});
});

describe("patchToolInput & formatCallerModel", () => {
	it("formats caller model with provider prefix unless id already contains a slash", () => {
		assert.equal(formatCallerModel("gemini-4-carbon", "antigravity-acp"), "antigravity-acp/gemini-4-carbon");
		assert.equal(formatCallerModel("google/gemini-4-carbon", "openrouter"), "google/gemini-4-carbon");
		assert.equal(formatCallerModel("gemini-4-neon"), "gemini-4-neon");
		assert.equal(formatCallerModel(undefined, "google"), undefined);
	});

	it("overwrites missing or guessed caller_model, preserving explicit empty opt-out", () => {
		const inputAuto: Record<string, unknown> = { question: "q", workdir: "/repo" };
		patchToolInput(ASK_TOOL, inputAuto, { cwd: "/repo", modelId: "gemini-4-carbon", modelProvider: "antigravity-acp" }, 165);
		assert.equal(inputAuto.caller_model, "antigravity-acp/gemini-4-carbon");

		const inputOptOut: Record<string, unknown> = { question: "q", workdir: "/repo", caller_model: "" };
		patchToolInput(ASK_TOOL, inputOptOut, { cwd: "/repo", modelId: "gemini-4-carbon", modelProvider: "antigravity-acp" }, 165);
		assert.equal(inputOptOut.caller_model, "");

		const inputGuessed: Record<string, unknown> = { question: "q", workdir: "/repo", caller_model: "stale-guess" };
		patchToolInput(ASK_TOOL, inputGuessed, { cwd: "/repo", modelId: "gemini-4-carbon" }, 165);
		assert.equal(inputGuessed.caller_model, "gemini-4-carbon");
	});

	it("resolves missing/relative/tilde workdir and clamps wait_seconds across all four tools", () => {
		const askInput: Record<string, unknown> = { question: "q", workdir: "sub/dir", wait_seconds: 500 };
		patchToolInput(ASK_TOOL, askInput, { cwd: "/workspace" }, 165);
		assert.equal(askInput.workdir, path.resolve("/workspace", "sub/dir"));
		assert.equal(askInput.wait_seconds, 165);

		const tildeInput: Record<string, unknown> = { question: "q", workdir: "~/repo" };
		patchToolInput(ASK_TOOL, tildeInput, { cwd: "/workspace" }, 165);
		assert.equal(tildeInput.workdir, path.join(os.homedir(), "repo"));

		const subInput: Record<string, unknown> = { task: "t", workdir: "", wait_seconds: 200 };
		patchToolInput(SUBAGENT_TOOL, subInput, { cwd: "/workspace" }, 165);
		assert.equal(subInput.workdir, "/workspace");
		assert.equal(subInput.wait_seconds, 165);

		const absInput: Record<string, unknown> = { task: "t", workdir: "/other/worktree", wait_seconds: 0 };
		patchToolInput(SUBAGENT_TOOL, absInput, { cwd: "/workspace" }, 45);
		assert.equal(absInput.workdir, "/other/worktree");
		assert.equal(absInput.wait_seconds, 0);

		for (const waiter of [REPLY_TOOL, SUBAGENT_REPLY_TOOL]) {
			const replyInput: Record<string, unknown> = { ticket: "abc", wait_seconds: 999 };
			patchToolInput(waiter, replyInput, { cwd: "/workspace" }, 165);
			assert.equal(replyInput.wait_seconds, 165);
		}
	});
});

describe("buildPromptSection & extension lifecycle", () => {
	it("omits checkpoints and subagent done-checkpoint when proactive is false", () => {
		const withBoth = buildPromptSection({ proactive: true, subagents: true });
		assert.match(withBoth, /mcp__ping_expert__ask_expert/);
		assert.match(withBoth, /mcp__ping_expert__run_subagent/);
		assert.match(withBoth, /at these checkpoints/);
		assert.match(withBoth, /on the combined result/);

		const noProactive = buildPromptSection({ proactive: false, subagents: true });
		assert.doesNotMatch(noProactive, /at these checkpoints/);
		assert.doesNotMatch(noProactive, /on the combined result/);
		assert.match(noProactive, /mcp__ping_expert__run_subagent/);

		const noSubagents = buildPromptSection({ proactive: true, subagents: false });
		assert.match(noSubagents, /at these checkpoints/);
		assert.doesNotMatch(noSubagents, /mcp__ping_expert__run_subagent/);
	});

	it("registers MCP server, gates prompt section on tool exposure, and handles old Pi gracefully", () => {
		const oldPiHandlers = new Map<string, (...args: any[]) => void>();
		const warnings: string[] = [];
		pingExpertExtension({
			on: (event: string, fn: (...args: any[]) => void) => {
				oldPiHandlers.set(event, fn);
			},
		} as any);
		oldPiHandlers.get("session_start")?.({}, { hasUI: true, ui: { notify: (m: string) => warnings.push(m) } });
		assert.equal(warnings.length, 1);

		const handlers = new Map<string, (...args: any[]) => void>();
		let registered: { name: string; config: any } | undefined;
		let allTools: Array<{ name: string; exposure: string; description: string }> = [];
		let commands: Array<{ name: string }> = [{ name: "mcp" }];

		const fakePi = {
			registerMcpServer: (name: string, config: any) => {
				registered = { name, config };
			},
			on: (event: string, fn: (...args: any[]) => void) => {
				handlers.set(event, fn);
			},
			getAllTools: () => allTools,
			getCommands: () => commands,
		};

		const origDir = process.env.PI_CODING_AGENT_DIR;
		const savedPingEnv = Object.entries(process.env).filter(([key]) => key.startsWith("PING_EXPERT_"));
		for (const [key] of savedPingEnv) delete process.env[key];
		const dir = makeTempDir();
		process.env.PI_CODING_AGENT_DIR = dir;
		try {
			pingExpertExtension(fakePi as any);
			assert.equal(registered?.name, SERVER_NAME);
			assert.equal(registered?.config.exposure, "direct");
			assert.equal(registered?.config.timeout, 180);

			// Prompt 1 before direct tools connect: fallback active because /mcp exists
			const sections: Record<string, string> = {};
			handlers.get("before_agent_start")?.({ systemPromptOptions: { sections } }, {});
			assert.ok(sections.ping_expert);

			// Prompt 2 if server never connected (e.g. disabled in mcp.json): section removed
			handlers.get("before_agent_start")?.({ systemPromptOptions: { sections } }, {});
			assert.equal(sections.ping_expert, undefined);

			// Once connected as direct with subagents and proactive off in server description
			allTools = [
				{ name: ASK_TOOL, exposure: "direct", description: "Ask a read-only expert advisor." },
				{ name: SUBAGENT_TOOL, exposure: "direct", description: "Hand a coding task to a subagent." },
			];
			handlers.get("before_agent_start")?.({ systemPromptOptions: { sections } }, {});
			assert.ok(sections.ping_expert);
			assert.doesNotMatch(sections.ping_expert, /at these checkpoints/);
			assert.match(sections.ping_expert, /mcp__ping_expert__run_subagent/);

			// Overridden to codemode or hidden: section removed
			allTools = [{ name: ASK_TOOL, exposure: "codemode", description: "Ask at these checkpoints" }];
			handlers.get("before_agent_start")?.({ systemPromptOptions: { sections } }, {});
			assert.equal(sections.ping_expert, undefined);

			// --no-mcp (no /mcp command) on fresh session_start: no fallback
			allTools = [];
			commands = [];
			handlers.get("session_start")?.({}, { hasUI: false });
			handlers.get("before_agent_start")?.({ systemPromptOptions: { sections } }, {});
			assert.equal(sections.ping_expert, undefined);

			// tool_call patches caller_model, relative workdir, and oversized wait_seconds
			const input: Record<string, unknown> = { question: "q", workdir: ".", wait_seconds: 999 };
			handlers.get("tool_call")?.(
				{ toolName: ASK_TOOL, input },
				{ cwd: "/project", model: { id: "gemini-4-neon", provider: "google-ai-ultra" } },
			);
			assert.equal(input.caller_model, "google-ai-ultra/gemini-4-neon");
			assert.equal(input.workdir, "/project");
			assert.equal(input.wait_seconds, 165);
		} finally {
			if (origDir === undefined) delete process.env.PI_CODING_AGENT_DIR;
			else process.env.PI_CODING_AGENT_DIR = origDir;
			for (const [key, value] of savedPingEnv) {
				if (value !== undefined) process.env[key] = value;
			}
			fs.rmSync(dir, { recursive: true, force: true });
		}
	});
});
