import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import pingExpertExtension, {
	ASK_TOOL,
	DEFAULT_WAIT_SECONDS,
	REPLY_TOOL,
	SERVER_NAME,
	STATUS_TOOL,
	SUBAGENT_REPLY_TOOL,
	SUBAGENT_TOOL,
	buildPromptSection,
	checkStartupCompanionDrift,
	formatCallerModel,
	loadConfigFile,
	patchToolInput,
	resolveConfig,
} from "../pi/extension.ts";
import {
	COMPANION_MANIFEST,
	SETUP_STATE_FILENAME,
	SUBAGENT_MARKER_FILENAME,
	canonicalJsonStringify,
	inspectCompanionDrift,
	parseFrontmatterModel,
	resolvePiPackageInfo,
	sha256CanonicalJson,
	sha256FileNormalized,
	sha256Text,
	splitModelSpec,
} from "../pi/companion-drift.mjs";
import {
	CODEX_COMPAT_MIN_PI_VERSION,
	expandCodexCompatTools,
	isAnthropicModel,
	isAstraModel,
	isOpenAICodexModel,
	isPiVersionAtLeast,
	registerSubagentPromptSection,
	resolveChildExtensions,
	resolvePackageExtensionEntries,
} from "../docs/pi-setup/subagent-companion.ts";
import { parseArgs as parseSyncArgs, runSync } from "../docs/pi-setup/sync-pi-setup.mjs";
import {
	evaluateCodexCompanionChecks,
	evaluateCompanionDriftChecks,
	inspectCodexCompanionConfigs,
	parseArgs as parseVerifyArgs,
	resolveModelInRuntime,
} from "../docs/pi-setup/verify-pi-setup.mjs";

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
			assert.equal(resolved.proactive, false);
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

	it("leaves repository and file-level advisor selection to Python and honors PING_EXPERT_CONFIG", () => {
		const dir = makeTempDir();
		try {
			fs.writeFileSync(path.join(dir, "ping-expert.json"), JSON.stringify({
				PING_EXPERT_ADVISORS: ["claude:global"],
				PING_EXPERT_WAIT: 120,
				repos: { "/repo": ["claude:local:high"] },
			}));
			const resolved = resolveConfig({ processEnv: { PI_CODING_AGENT_DIR: dir } });
			assert.deepEqual(resolved.warnings, []);
			assert.equal(resolved.mcpConfig.env?.PI_CODING_AGENT_DIR, dir);
			// Panel settings from ping-expert.json stay out of env so Python reads edits live.
			assert.equal(resolved.mcpConfig.env?.PING_EXPERT_ADVISORS, undefined);
			assert.equal(resolved.mcpConfig.env?.repos, undefined);
			assert.equal(resolved.waitSeconds, 120);

			// Explicit processEnv PING_EXPERT_ADVISORS still forwards as an env override.
			const withEnvPanel = resolveConfig({
				processEnv: { PI_CODING_AGENT_DIR: dir, PING_EXPERT_ADVISORS: "claude:env:low" },
			});
			assert.equal(withEnvPanel.mcpConfig.env?.PING_EXPERT_ADVISORS, "claude:env:low");

			// PING_EXPERT_CONFIG redirects both Pi's file load and Python's config path (resolving relative paths).
			const custom = path.join(dir, "custom.json");
			fs.writeFileSync(custom, JSON.stringify({ PING_EXPERT_WAIT: 75, PING_EXPERT_SUBAGENTS: true }));
			const relCustom = path.relative(process.cwd(), custom);
			const override = resolveConfig({ agentDir: dir, processEnv: { PING_EXPERT_CONFIG: relCustom } });
			assert.equal(override.mcpConfig.env?.PING_EXPERT_CONFIG, custom);
			assert.equal(override.waitSeconds, 75);
			assert.equal(override.subagents, true);
			assert.deepEqual(override.warnings, []);

			// Missing explicit PING_EXPERT_CONFIG emits a startup warning matching Python's fail-closed check.
			const missing = resolveConfig({
				agentDir: dir,
				processEnv: { PING_EXPERT_CONFIG: path.join(dir, "missing.json") },
			});
			assert.equal(missing.warnings.length, 1);
			assert.match(missing.warnings[0], /does not exist/);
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
					PING_EXPERT_ADVISORS: [
						"claude:claude-fable-5-2:xhigh",
						"agy:gemini-4-carbon-high",
						"codex:gpt-6.3-astra:max",
					],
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
			assert.equal(
				loaded.env.PING_EXPERT_ADVISORS,
				"claude:claude-fable-5-2:xhigh,agy:gemini-4-carbon-high,codex:gpt-6.3-astra:max",
			);
			assert.equal(loaded.env.PING_EXPERT_SECOND, "gemini-4-carbon-high");
			assert.equal(loaded.env.PING_EXPERT_SUBAGENTS, "on");
			assert.equal(loaded.env.PING_EXPERT_PROACTIVE, "off");
			assert.equal(loaded.env.PING_EXPERT_WAIT, "90");
			assert.equal(loaded.warnings.length, 1);

			// Invalid PING_EXPERT_ADVISORS arrays (empty, comma-containing, non-string) are ignored with a warning
			for (const bad of [[], ["claude:opus,agy:x"], [123]]) {
				fs.writeFileSync(configPath, JSON.stringify({ PING_EXPERT_ADVISORS: bad }));
				const badLoaded = loadConfigFile(configPath);
				assert.equal(badLoaded.env.PING_EXPERT_ADVISORS, undefined);
				assert.equal(badLoaded.warnings.length, 1);
			}

			// Restore valid config before checking processEnv precedence
			fs.writeFileSync(
				configPath,
				JSON.stringify({
					PING_EXPERT_SECOND: "gemini-4-carbon-high",
					PING_EXPERT_SUBAGENTS: true,
					PING_EXPERT_PROACTIVE: false,
					PING_EXPERT_WAIT: 90,
				}),
			);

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

		const statusInput: Record<string, unknown> = { workdir: "~/repo" };
		patchToolInput(STATUS_TOOL, statusInput, { cwd: "/workspace", modelId: "gemini-4-carbon", modelProvider: "antigravity-acp" }, 165);
		assert.equal(statusInput.caller_model, "antigravity-acp/gemini-4-carbon");
		assert.equal(statusInput.workdir, path.join(os.homedir(), "repo"));

		const statusOptOut: Record<string, unknown> = { workdir: "", caller_model: "" };
		patchToolInput(STATUS_TOOL, statusOptOut, { cwd: "/workspace", modelId: "gemini-4-carbon" }, 165);
		assert.equal(statusOptOut.caller_model, "");
		assert.equal(statusOptOut.workdir, "/workspace");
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
		assert.match(withBoth, /mcp__ping_expert__expert_status/);
		assert.match(withBoth, /exclude/);
		assert.match(withBoth, /Focus Astra/);
		assert.match(withBoth, /non-code tasks/);
		assert.match(withBoth, /do not proactively delegate non-code tasks/);
		assert.match(withBoth, /mcp__ping_expert__run_subagent/);
		assert.match(withBoth, /at these checkpoints/);
		assert.match(withBoth, /on the combined result/);
		assert.match(withBoth, /attributing points by advisor model name/);
		assert.match(withBoth, /each advisor's distinct or unique points by name/);

		const noProactive = buildPromptSection({ proactive: false, subagents: true });
		assert.doesNotMatch(noProactive, /at these checkpoints/);
		assert.doesNotMatch(noProactive, /proactive checkpoint ping/);
		assert.match(noProactive, /only when the user asks, whatever the size or risk/);
		assert.match(noProactive, /one specific question or names one specific point/);
		assert.match(noProactive, /for a task as a whole/);
		assert.match(noProactive, /if the user asked to involve experts for this task, call `mcp__ping_expert__ask_expert` once on the combined result/);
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

			// Prompt 1 before direct tools connect: fallback active (default opt-in, no proactive marker)
			const sections: Record<string, string> = {};
			handlers.get("before_agent_start")?.({ systemPromptOptions: { sections } }, {});
			assert.ok(sections.ping_expert);
			assert.doesNotMatch(sections.ping_expert, /at these checkpoints/);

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

			// Server override turning proactive on in live description switches prompt section to proactive
			allTools = [
				{ name: ASK_TOOL, exposure: "direct", description: "Also call it on your own at these checkpoints." },
			];
			handlers.get("before_agent_start")?.({ systemPromptOptions: { sections } }, {});
			assert.ok(sections.ping_expert);
			assert.match(sections.ping_expert, /at these checkpoints/);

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

describe("docs/pi-setup companion helpers & assets", () => {
	it("matches Anthropic, Astra, and OpenAI Codex model specs while rejecting foreign providers", () => {
		assert.equal(isAnthropicModel("anthropic/claude-fable-5-2:xhigh"), true);
		assert.equal(isAnthropicModel("anthropic/claude-mythos-5-2:xhigh"), true);
		assert.equal(isAnthropicModel("claude-sonnet-5-5"), true);
		assert.equal(isAnthropicModel("openai-codex/gpt-6.3-astra:medium"), false);

		assert.equal(isAstraModel("openai-codex/gpt-6.3-astra:medium"), true);
		assert.equal(isAstraModel("openai-codex/gpt-6.2-astra:medium"), true);
		assert.equal(isAstraModel("openai/gpt-6.3-astra:medium"), true);
		assert.equal(isAstraModel("gpt-6.3-astra:high"), true);
		assert.equal(isAstraModel("openai-codex/gpt-6.2-sol:medium"), false);
		assert.equal(isAstraModel("anthropic/claude-fable-5-2:xhigh"), false);
		assert.equal(isAstraModel("openrouter/openai/gpt-6.3-astra"), false);

		assert.equal(isOpenAICodexModel("openai-codex/gpt-6.3-astra:medium"), true);
		assert.equal(isOpenAICodexModel("openai-codex/gpt-6.2-sol:medium"), true);
		assert.equal(isOpenAICodexModel("gpt-6.3-astra:high"), true);
		assert.equal(isOpenAICodexModel("openai/gpt-6.3-astra:medium"), false);
		assert.equal(isOpenAICodexModel("openrouter/openai/gpt-6.3-astra"), false);
		assert.equal(isOpenAICodexModel("openai-codex/"), false);
		assert.equal(isOpenAICodexModel("anthropic/claude-fable-5-2:xhigh"), false);

		assert.equal(isPiVersionAtLeast("1.10.0", CODEX_COMPAT_MIN_PI_VERSION), true);
		assert.equal(isPiVersionAtLeast("1.10.1-rc.1", CODEX_COMPAT_MIN_PI_VERSION), true);
		assert.equal(isPiVersionAtLeast("2.0.0", CODEX_COMPAT_MIN_PI_VERSION), true);
		assert.equal(isPiVersionAtLeast("1.9.9", CODEX_COMPAT_MIN_PI_VERSION), false);
		assert.equal(isPiVersionAtLeast("1.10.0-alpha.1", CODEX_COMPAT_MIN_PI_VERSION), false);
		assert.equal(isPiVersionAtLeast(undefined, CODEX_COMPAT_MIN_PI_VERSION), false);

		assert.deepEqual(expandCodexCompatTools(["read", "bash", "edit", "write", "grep", "find", "ls"]), [
			"read",
			"bash",
			"edit",
			"write",
			"grep",
			"find",
			"ls",
			"apply_patch",
			"exec_command",
			"write_stdin",
			"shell_command",
		]);
		assert.deepEqual(expandCodexCompatTools(["read", "edit"]), ["read", "edit"]);
		assert.deepEqual(expandCodexCompatTools(["read", "bash"]), [
			"read",
			"bash",
			"exec_command",
			"write_stdin",
			"shell_command",
		]);
		assert.deepEqual(expandCodexCompatTools(["read", "apply_patch"]), ["read", "apply_patch"]);
		assert.deepEqual(expandCodexCompatTools(["read", "grep", "find", "ls"]), ["read", "grep", "find", "ls"]);
		assert.equal(expandCodexCompatTools(undefined), undefined);
	});

	it("resolves child extensions in order, expands Codex tools safely, and gates compat on Pi >= 1.10.0", () => {
		const dir = makeTempDir();
		try {
			const anthPkg = path.join(dir, "npm", "node_modules", "@gotgenes", "pi-anthropic-auth");
			const ponyPkg = path.join(dir, "npm", "node_modules", "@dietrichgebert", "ponytail");
			const longCtxPkg = path.join(dir, "npm", "node_modules", "pi-openai-long-context");
			const compatPkg = path.join(dir, "npm", "node_modules", "pi-openai-codex-compat");
			fs.mkdirSync(path.join(anthPkg, "src"), { recursive: true });
			fs.mkdirSync(path.join(ponyPkg, "pi-extension"), { recursive: true });
			fs.mkdirSync(longCtxPkg, { recursive: true });
			fs.mkdirSync(path.join(compatPkg, "extensions"), { recursive: true });
			const anthEntry = path.join(anthPkg, "src", "index.ts");
			const ponyEntry = path.join(ponyPkg, "pi-extension", "index.js");
			const longCtxEntry = path.join(longCtxPkg, "index.ts");
			const compatEntry = path.join(compatPkg, "extensions", "index.ts");
			fs.writeFileSync(anthEntry, "export default function() {}\n");
			fs.writeFileSync(ponyEntry, "export default function() {}\n");
			fs.writeFileSync(longCtxEntry, "export default function() {}\n");
			fs.writeFileSync(compatEntry, "export default function() {}\n");
			fs.writeFileSync(path.join(anthPkg, "package.json"), JSON.stringify({ pi: { extensions: ["./src/index.ts"] } }));
			fs.writeFileSync(
				path.join(ponyPkg, "package.json"),
				JSON.stringify({ pi: { extensions: ["./pi-extension/index.js"], skills: ["./skills"] } }),
			);
			fs.writeFileSync(path.join(longCtxPkg, "package.json"), JSON.stringify({ pi: { extensions: ["./index.ts"] } }));
			fs.writeFileSync(
				path.join(compatPkg, "package.json"),
				JSON.stringify({ pi: { extensions: ["./extensions/index.ts"] } }),
			);

			assert.deepEqual(resolvePackageExtensionEntries(ponyPkg), [ponyEntry]);

			// Astra on Pi 1.10.0: long-context -> codex-compat -> ponytail, tools expanded, imagegen off
			const astra110 = resolveChildExtensions("openai-codex/gpt-6.3-astra:medium", {
				agentDir: dir,
				processEnv: {},
				piVersion: "1.10.0",
				tools: ["read", "bash", "edit", "write", "grep", "find", "ls"],
			});
			assert.deepEqual(astra110.args, ["-e", longCtxEntry, "-e", compatEntry, "-e", ponyEntry]);
			assert.deepEqual(astra110.tools, [
				"read",
				"bash",
				"edit",
				"write",
				"grep",
				"find",
				"ls",
				"apply_patch",
				"exec_command",
				"write_stdin",
				"shell_command",
			]);
			assert.equal(astra110.env?.PONYTAIL_DEFAULT_MODE, "full");
			assert.equal(astra110.env?.PONYTAIL_QUIET_STARTUP, "1");
			assert.equal(astra110.env?.PONYTAIL_HIDE_STATUS, "1");
			assert.equal(astra110.env?.PI_OPENAI_CODEX_COMPAT_IMAGE_GENERATION, "false");
			assert.equal(astra110.env?.PI_OPENAI_CODEX_COMPAT_APPLY_PATCH, undefined);
			assert.equal(astra110.env?.PI_OPENAI_CODEX_COMPAT_SPEED, undefined);

			// Astra on Pi 1.9.0 and omitted piVersion: both fail closed (skip pi-openai-codex-compat), still load long-context + ponytail
			for (const ver of ["1.9.0", undefined]) {
				const astraOld = resolveChildExtensions("openai-codex/gpt-6.3-astra:medium", {
					agentDir: dir,
					processEnv: {},
					piVersion: ver,
					tools: ["read", "bash", "edit", "write", "grep", "find", "ls"],
				});
				assert.deepEqual(astraOld.args, ["-e", longCtxEntry, "-e", ponyEntry]);
				assert.equal(astraOld.tools, undefined);
				assert.equal(astraOld.env?.PI_OPENAI_CODEX_COMPAT_IMAGE_GENERATION, undefined);
			}

			// Custom read-only Astra agent: keeps read-only tools and forces apply_patch off even if inherited env set it true
			const readOnlyAstra = resolveChildExtensions("openai-codex/gpt-6.3-astra:high", {
				agentDir: dir,
				processEnv: { PI_OPENAI_CODEX_COMPAT_APPLY_PATCH: "true" },
				piVersion: "1.10.0",
				tools: ["read", "grep", "find", "ls"],
			});
			assert.deepEqual(readOnlyAstra.tools, ["read", "grep", "find", "ls"]);
			assert.equal(readOnlyAstra.env?.PI_OPENAI_CODEX_COMPAT_APPLY_PATCH, "false");
			assert.equal(readOnlyAstra.env?.PI_OPENAI_CODEX_COMPAT_IMAGE_GENERATION, "false");

			// Shell-only and edit-only agents: never escalate to apply_patch (can create/delete files)
			const shellOnly = resolveChildExtensions("openai-codex/gpt-6.3-astra:medium", {
				agentDir: dir,
				processEnv: {},
				piVersion: "1.10.0",
				tools: ["read", "bash"],
			});
			assert.deepEqual(shellOnly.tools, ["read", "bash", "exec_command", "write_stdin", "shell_command"]);
			assert.equal(shellOnly.env?.PI_OPENAI_CODEX_COMPAT_APPLY_PATCH, "false");

			const editOnly = resolveChildExtensions("openai-codex/gpt-6.3-astra:medium", {
				agentDir: dir,
				processEnv: {},
				piVersion: "1.10.0",
				tools: ["read", "edit"],
			});
			assert.deepEqual(editOnly.tools, ["read", "edit"]);
			assert.equal(editOnly.env?.PI_OPENAI_CODEX_COMPAT_APPLY_PATCH, "false");

			// Explicit apply_patch in frontmatter tools: honored without force-disabling
			const explicitPatch = resolveChildExtensions("openai-codex/gpt-6.3-astra:medium", {
				agentDir: dir,
				processEnv: {},
				piVersion: "1.10.0",
				tools: ["read", "apply_patch"],
			});
			assert.deepEqual(explicitPatch.tools, ["read", "apply_patch"]);
			assert.equal(explicitPatch.env?.PI_OPENAI_CODEX_COMPAT_APPLY_PATCH, undefined);

			// Omitted tools (undefined) on openai-codex agent: tools stays undefined, imagegen off, apply_patch left to config
			const defaultToolsAstra = resolveChildExtensions("openai-codex/gpt-6.3-astra:medium", {
				agentDir: dir,
				processEnv: {},
				piVersion: "1.10.0",
			});
			assert.equal(defaultToolsAstra.tools, undefined);
			assert.equal(defaultToolsAstra.env?.PI_OPENAI_CODEX_COMPAT_IMAGE_GENERATION, "false");
			assert.equal(defaultToolsAstra.env?.PI_OPENAI_CODEX_COMPAT_APPLY_PATCH, undefined);

			// Non-Astra openai-codex model: gets long-context + codex-compat, NO ponytail
			const sol = resolveChildExtensions("openai-codex/gpt-6.2-sol:medium", {
				agentDir: dir,
				processEnv: {},
				piVersion: "1.10.0",
			});
			assert.deepEqual(sol.args, ["-e", longCtxEntry, "-e", compatEntry]);
			assert.equal(sol.env?.PONYTAIL_DEFAULT_MODE, undefined);
			assert.equal(sol.env?.PI_OPENAI_CODEX_COMPAT_IMAGE_GENERATION, "false");

			// API-key openai/* Astra keeps Ponytail without attaching Codex compat/long-context; foreign router attaches nothing
			const apiAstra = resolveChildExtensions("openai/gpt-6.3-astra:medium", {
				agentDir: dir,
				processEnv: {},
				piVersion: "1.10.0",
			});
			assert.deepEqual(apiAstra.args, ["-e", ponyEntry]);
			assert.equal(apiAstra.env?.PONYTAIL_DEFAULT_MODE, "full");
			assert.equal(apiAstra.tools, undefined);

			const openrouterAstra = resolveChildExtensions("openrouter/openai/gpt-6.3-astra", {
				agentDir: dir,
				processEnv: {},
				piVersion: "1.10.0",
			});
			assert.deepEqual(openrouterAstra.args, []);
			assert.equal(openrouterAstra.env, undefined);
			assert.equal(openrouterAstra.tools, undefined);

			// Explicit env override for image generation is preserved
			const customEnv = resolveChildExtensions("openai-codex/gpt-6.3-astra:medium", {
				agentDir: dir,
				processEnv: { PI_OPENAI_CODEX_COMPAT_IMAGE_GENERATION: "true" },
				piVersion: "1.10.0",
			});
			assert.equal(customEnv.env?.PI_OPENAI_CODEX_COMPAT_IMAGE_GENERATION, "true");

			// Graceful degradation when compat package is missing
			fs.rmSync(compatPkg, { recursive: true, force: true });
			const withoutCompat = resolveChildExtensions("openai-codex/gpt-6.3-astra:medium", {
				agentDir: dir,
				processEnv: {},
				piVersion: "1.10.0",
				tools: ["read", "bash", "edit", "write"],
			});
			assert.deepEqual(withoutCompat.args, ["-e", longCtxEntry, "-e", ponyEntry]);
			assert.equal(withoutCompat.tools, undefined);

			const fable = resolveChildExtensions("anthropic/claude-fable-5-2:xhigh", { agentDir: dir, processEnv: {} });
			assert.deepEqual(fable.args, ["-e", anthEntry]);
			assert.equal(fable.env, undefined);

			const gemini = resolveChildExtensions("google-ai-ultra/gemini-4-neon", { agentDir: dir, processEnv: {} });
			assert.deepEqual(gemini.args, []);
			assert.equal(gemini.env, undefined);
		} finally {
			fs.rmSync(dir, { recursive: true, force: true });
		}
	});

	it("guards <pi_subagents> injection on active tools and uses conditional combined-diff wording", () => {
		let handler: ((event: any, ctx: { cwd: string }) => void) | undefined;
		let activeTools = ["read", "bash", "subagent", ASK_TOOL];
		const fakePi = {
			on(event: "before_agent_start", fn: (event: any, ctx: { cwd: string }) => void) {
				if (event === "before_agent_start") handler = fn;
			},
			getActiveTools: () => activeTools,
		};
		const discover = () => ({
			agents: [{ name: "codex", source: "user" as const, description: "Astra worker" }],
		});
		const format = (agents: { name: string }[]) => ({
			text: agents.map((a) => a.name).join(", "),
			remaining: 0,
		});

		registerSubagentPromptSection(fakePi, discover, format);

		// Connected ask_expert tool: conditional combined-diff guidance included
		const sections: Record<string, string> = {};
		handler?.({ systemPromptOptions: { sections } }, { cwd: "/repo" });
		assert.match(sections.pi_subagents, /Available user agents: codex/);
		assert.match(sections.pi_subagents, /When pinging the advisor about parallel subagent work/);

		// Prompt 1 before MCP connects (ask_expert not yet active, but sections.ping_expert fallback present)
		activeTools = ["read", "bash", "subagent"];
		const prompt1Sections: Record<string, string> = { ping_expert: "Second opinions..." };
		handler?.({ systemPromptOptions: { sections: prompt1Sections } }, { cwd: "/repo" });
		assert.match(prompt1Sections.pi_subagents, /When pinging the advisor about parallel subagent work/);

		// Without ping-expert active or fallback section: combined-diff line omitted
		const noPingSections: Record<string, string> = {};
		handler?.({ systemPromptOptions: { sections: noPingSections } }, { cwd: "/repo" });
		assert.ok(noPingSections.pi_subagents);
		assert.doesNotMatch(noPingSections.pi_subagents, /When pinging the advisor/);

		// Without subagent tool active: section removed
		activeTools = ["read", "bash"];
		handler?.({ systemPromptOptions: { sections } }, { cwd: "/repo" });
		assert.equal(sections.pi_subagents, undefined);
	});

	it("ships valid docs/pi-setup assets", () => {
		const root = fileURLToPath(new URL("..", import.meta.url));
		const mythos = JSON.parse(fs.readFileSync(path.join(root, "docs", "pi-setup", "models.mythos.json"), "utf8"));
		assert.equal(mythos.id, "claude-mythos-5-2");
		assert.equal(mythos.api, "anthropic-messages");
		const astra63 = JSON.parse(fs.readFileSync(path.join(root, "docs", "pi-setup", "models.astra63.json"), "utf8"));
		assert.equal(astra63.id, "gpt-6.3-astra");
		assert.equal(astra63.api, "openai-codex-responses");
		const patch = fs.readFileSync(path.join(root, "docs", "pi-setup", "subagent-1.9.0.patch"), "utf8");
		assert.match(patch, /subagent-companion\.ts/);
		assert.match(patch, /--no-skills/);
		assert.match(patch, /--no-mcp/);
		assert.match(patch, /piVersion:\s*VERSION/);
		assert.match(patch, /childExtensions\.tools/);
		assert.doesNotMatch(patch, /getAgentDir\(\)/);
		const verifyScript = fs.readFileSync(path.join(root, "docs", "pi-setup", "verify-pi-setup.mjs"), "utf8");
		assert.match(verifyScript, /DefaultResourceLoader/);
		const shippedAgents = fs.readdirSync(path.join(root, "docs", "pi-setup", "agents")).filter((f) => f.endsWith(".md")).sort();
		assert.deepEqual(shippedAgents, ["codex.md"]);
		const codexAgent = fs.readFileSync(path.join(root, "docs", "pi-setup", "agents", "codex.md"), "utf8");
		assert.match(codexAgent, /managed-by: ping-expert SETUP_PI\.md/);
		assert.match(codexAgent, /model: openai-codex\/gpt-6\.3-astra:medium/);
		const pkg = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8"));
		assert.ok(pkg.files.includes("pi/"));
		assert.ok(pkg.files.includes("docs/pi-setup/"));
		assert.ok(pkg.files.includes("SETUP_PI.md"));
	});

	it("keeps COMPANION_MANIFEST current hashes synchronized with live docs/pi-setup assets", () => {
		const root = fileURLToPath(new URL("..", import.meta.url));
		const docsDir = path.join(root, "docs", "pi-setup");
		assert.equal(
			sha256FileNormalized(path.join(docsDir, COMPANION_MANIFEST.patchFile)),
			COMPANION_MANIFEST.patchSha256,
		);
		assert.equal(
			sha256FileNormalized(path.join(docsDir, COMPANION_MANIFEST.companionFile)),
			COMPANION_MANIFEST.companionSha256,
		);
		for (const [file, info] of Object.entries(COMPANION_MANIFEST.agents)) {
			assert.equal(
				sha256FileNormalized(path.join(docsDir, "agents", file)),
				info.currentSha256,
				`Rotate previous hash into historySha256s and update currentSha256 for ${file}`,
			);
			assert.ok(!info.historySha256s.includes(info.currentSha256));
		}
		assert.deepEqual(
			fs.readdirSync(path.join(docsDir, "agents")).filter((f) => f.endsWith(".md")).sort(),
			Object.keys(COMPANION_MANIFEST.agents).sort(),
		);
		assert.deepEqual(Object.keys(COMPANION_MANIFEST.agents), ["codex.md"]);
		assert.deepEqual(Object.keys(COMPANION_MANIFEST.retiredAgents).sort(), ["fable.md", "mythos.md"]);
		assert.equal(sha256Text(RETIRED_FABLE_MD), COMPANION_MANIFEST.retiredAgents["fable.md"].sha256s[0]);
		assert.equal(sha256Text(RETIRED_MYTHOS_MD), COMPANION_MANIFEST.retiredAgents["mythos.md"].sha256s[0]);
		assert.ok(
			COMPANION_MANIFEST.agents["codex.md"].historySha256s.includes(
				"4e50886a15b329168c0462d7919f0a4ae50d895ac1cb40d342ac6ed01ca6f459",
			),
		);
		assert.ok(COMPANION_MANIFEST.agents["codex.md"].historicalModels.includes("openai-codex/gpt-6.2-astra"));
		for (const [key, info] of Object.entries(COMPANION_MANIFEST.models)) {
			const obj = JSON.parse(fs.readFileSync(path.join(docsDir, info.file), "utf8"));
			assert.equal(
				sha256CanonicalJson(obj),
				info.currentCanonicalSha256,
				`Rotate previous canonical hash into historyCanonicalSha256s and update currentCanonicalSha256 for ${key}`,
			);
			assert.ok(!info.historyCanonicalSha256s.includes(info.currentCanonicalSha256));
		}
	});
});

const RETIRED_FABLE_MD = `---
name: fable
description: Coding subagent powered by Anthropic Claude Fable 5.2 (claude-fable-5-2:xhigh) with full file and shell tools
tools: read, bash, edit, write, grep, find, ls
model: anthropic/claude-fable-5-2:xhigh
---

<!-- managed-by: ping-expert SETUP_PI.md -->

You are an autonomous coding subagent working in an isolated context window for a parent orchestrator agent.

Rules:
- Complete the assigned task end-to-end using the available tools, and verify your changes (tests/checks) when applicable.
- Stay strictly within your assigned files and scope: other subagents may be editing other files in the same repository concurrently.
- Do not commit, push, or reset git state unless the task explicitly asks for it.
- Keep your final report concise and factual: list files changed, key edits, verification commands run with results, and any remaining caveats.
`;

const RETIRED_MYTHOS_MD = `---
name: mythos
description: Coding subagent powered by Anthropic Claude Mythos 5.2 (claude-mythos-5-2:xhigh) with full file and shell tools
tools: read, bash, edit, write, grep, find, ls
model: anthropic/claude-mythos-5-2:xhigh
---

<!-- managed-by: ping-expert SETUP_PI.md -->

You are an autonomous coding subagent working in an isolated context window for a parent orchestrator agent.

Rules:
- Complete the assigned task end-to-end using the available tools, and verify your changes (tests/checks) when applicable.
- Stay strictly within your assigned files and scope: other subagents may be editing other files in the same repository concurrently.
- Do not commit, push, or reset git state unless the task explicitly asks for it.
- Keep your final report concise and factual: list files changed, key edits, verification commands run with results, and any remaining caveats.
`;

const OLD_07X_CODEX_MD = `---
name: codex
description: Coding subagent powered by openai-codex (gpt-6.2-astra:medium) with full file and shell tools
tools: read, bash, edit, write, grep, find, ls
model: openai-codex/gpt-6.2-astra:medium
---

<!-- managed-by: ping-expert SETUP_PI.md -->

You are an autonomous coding subagent working in an isolated context window for a parent orchestrator agent.

Rules:
- Complete the assigned task end-to-end using the available tools, and verify your changes (tests/checks) when applicable.
- Stay strictly within your assigned files and scope: other subagents may be editing other files in the same repository concurrently.
- Do not commit, push, or reset git state unless the task explicitly asks for it.
- Keep your final report concise and factual: list files changed, key edits, verification commands run with results, and any remaining caveats.
`;

function makeFakePiPackage(root: string, version: string, files: Record<string, string>): string {
	const pkgDir = path.join(root, `pi-${version}`);
	const exDir = path.join(pkgDir, "examples", "extensions", "subagent");
	fs.mkdirSync(exDir, { recursive: true });
	fs.writeFileSync(
		path.join(pkgDir, "package.json"),
		JSON.stringify({ name: "@earendil-works/pi-coding-agent", version }),
	);
	for (const [name, content] of Object.entries(files)) {
		fs.writeFileSync(path.join(exDir, name), content, "utf8");
	}
	return pkgDir;
}

describe("companion drift detection, verification, and sync", () => {
	it("canonicalizes nested JSON, normalizes CRLF/BOM text, and parses frontmatter models", () => {
		const a = { b: 1, nested: { z: [1, 2], a: -0, undef: undefined }, a: "x" };
		const b = { a: "x", nested: { a: 0, z: [1, 2] }, b: 1 };
		const diffArrayOrder = { a: "x", nested: { a: 0, z: [2, 1] }, b: 1 };
		assert.equal(canonicalJsonStringify(a), canonicalJsonStringify(b));
		assert.equal(sha256CanonicalJson(a), sha256CanonicalJson(b));
		assert.notEqual(sha256CanonicalJson(a), sha256CanonicalJson(diffArrayOrder));

		assert.equal(sha256Text("hello\nworld\n"), sha256Text("\uFEFFhello\r\nworld\r\n"));
		assert.equal(
			sha256Text(OLD_07X_CODEX_MD.replace(/\n/g, "\r\n")),
			"4e50886a15b329168c0462d7919f0a4ae50d895ac1cb40d342ac6ed01ca6f459",
		);

		assert.deepEqual(parseFrontmatterModel("---\nmodel: openai-codex/gpt-6.3-astra:medium # comment\n---\n"), {
			valid: true,
			model: "openai-codex/gpt-6.3-astra:medium",
			reason: null,
		});
		assert.deepEqual(parseFrontmatterModel('---\r\nmodel: "anthropic/claude-fable-5-2:xhigh"\r\n---\r\n'), {
			valid: true,
			model: "anthropic/claude-fable-5-2:xhigh",
			reason: null,
		});
		assert.deepEqual(parseFrontmatterModel("---\nname: custom\n---\nbody\n"), {
			valid: true,
			model: null,
			reason: null,
		});
		assert.deepEqual(parseFrontmatterModel("---\nmodel: # comment only\n---\n"), {
			valid: true,
			model: null,
			reason: null,
		});
		assert.deepEqual(parseFrontmatterModel('---\n"model": openai-codex/gpt-6.3-astra:medium\n---\n'), {
			valid: true,
			model: "openai-codex/gpt-6.3-astra:medium",
			reason: null,
		});
		assert.equal(parseFrontmatterModel("no frontmatter").valid, false);
		assert.equal(parseFrontmatterModel('---\nmodel: "unclosed\n---\n').valid, false);
		assert.equal(parseFrontmatterModel("---\nmodel: [unterminated\n---\n").valid, false);
		assert.equal(parseFrontmatterModel("---\nmodel: a/b\nmodel: c/d\n---\n").valid, false);
		assert.equal(parseFrontmatterModel("---\nmodel: foo bar\n---\n").valid, false);

		const astraSpec = splitModelSpec("openai-codex/gpt-6.3-astra:medium");
		assert.equal(astraSpec.valid, true);
		assert.equal(astraSpec.provider, "openai-codex");
		assert.equal(astraSpec.strippedId, "gpt-6.3-astra");
		assert.equal(astraSpec.thinkingLevel, "medium");
		assert.equal(astraSpec.canonicalBase, "openai-codex/gpt-6.3-astra");

		const colonTagSpec = splitModelSpec("anthropic/custom:v2");
		assert.equal(colonTagSpec.valid, true);
		assert.equal(colonTagSpec.exactId, "custom:v2");
		assert.equal(colonTagSpec.strippedId, "custom:v2");
		assert.equal(colonTagSpec.thinkingLevel, null);

		const noProvider = splitModelSpec("claude-fable-5-2:xhigh");
		assert.equal(noProvider.valid, true);
		assert.equal(noProvider.provider, null);
		assert.equal(noProvider.strippedId, "claude-fable-5-2");

		assert.equal(splitModelSpec("/missing-provider").valid, false);
		assert.equal(splitModelSpec("provider/").valid, false);
	});

	it("stays silent for Part A-only users and harmless Pi version-only bumps, while flagging real drift", () => {
		const tmp = makeTempDir();
		const root = fileURLToPath(new URL("..", import.meta.url));
		try {
			// Part A-only user (even with an unrelated custom agent): silent
			const partA = path.join(tmp, "part-a");
			fs.mkdirSync(path.join(partA, "agents"), { recursive: true });
			fs.writeFileSync(path.join(partA, "agents", "reviewer.md"), "---\nname: reviewer\n---\n");
			const partAReport = inspectCompanionDrift({ agentDir: partA, repoDir: root, piPackageDir: "" });
			assert.equal(partAReport.detected, false);
			assert.deepEqual(partAReport.actionableIssues, []);
			assert.equal(checkStartupCompanionDrift(partA, { repoDir: root, piPackageDir: "" }), null);

			// Managed companion up to date even after Pi version bumps 1.9.0 -> 1.10.0 with identical upstream files
			const upToDate = path.join(tmp, "up-to-date");
			const indexBody = "export default function() {}\n";
			const agentsBody = "export function discoverAgents() {}\n";
			const pi110 = makeFakePiPackage(tmp, "1.10.0", { "index.ts": indexBody, "agents.ts": agentsBody });
			const subDir = path.join(upToDate, "extensions", "subagent");
			fs.mkdirSync(subDir, { recursive: true });
			fs.mkdirSync(path.join(upToDate, "agents"), { recursive: true });
			fs.writeFileSync(path.join(subDir, "index.ts"), "// patched\n");
			fs.writeFileSync(path.join(subDir, "agents.ts"), agentsBody);
			fs.copyFileSync(
				path.join(root, "docs", "pi-setup", "subagent-companion.ts"),
				path.join(subDir, "subagent-companion.ts"),
			);
			fs.writeFileSync(
				path.join(subDir, SUBAGENT_MARKER_FILENAME),
				JSON.stringify({
					pi_version: "1.9.0",
					upstream_index_sha256: sha256Text(indexBody),
					upstream_agents_sha256: sha256Text(agentsBody),
					patch_sha256: COMPANION_MANIFEST.patchSha256,
					companion_sha256: COMPANION_MANIFEST.companionSha256,
				}),
			);
			fs.copyFileSync(
				path.join(root, "docs", "pi-setup", "agents", "codex.md"),
				path.join(upToDate, "agents", "codex.md"),
			);
			// Customized retired fable.md (narrowed tools) must NOT spam startup warnings
			const customFable = RETIRED_FABLE_MD.replace(
				"tools: read, bash, edit, write, grep, find, ls",
				"tools: read, grep, find, ls",
			);
			fs.writeFileSync(path.join(upToDate, "agents", "fable.md"), customFable);

			const cleanReport = inspectCompanionDrift({ agentDir: upToDate, repoDir: root, piPackageDir: pi110 });
			assert.equal(cleanReport.detected, true);
			assert.equal(cleanReport.subagent.status, "up-to-date");
			assert.equal(cleanReport.subagent.piVersionDiffers, true);
			assert.equal(cleanReport.retiredAgents["fable.md"].status, "customized");
			assert.deepEqual(cleanReport.actionableIssues, []);
			assert.equal(checkStartupCompanionDrift(upToDate, { repoDir: root, piPackageDir: pi110 }), null);

			// Now simulate upstream agents.ts changing + stale 0.7.x codex.md + stale models.json
			fs.writeFileSync(path.join(pi110, "examples", "extensions", "subagent", "agents.ts"), "// changed\n");
			fs.writeFileSync(path.join(upToDate, "agents", "codex.md"), OLD_07X_CODEX_MD);
			const oldAstraModel = { id: "gpt-6.3-astra", api: "openai-codex-responses", contextWindow: 200000 };
			fs.writeFileSync(
				path.join(upToDate, "models.json"),
				JSON.stringify({ providers: { "openai-codex": { models: [oldAstraModel] } } }),
			);
			fs.writeFileSync(
				path.join(upToDate, SETUP_STATE_FILENAME),
				JSON.stringify({
					version: 1,
					agent_templates: {},
					model_entries: { "openai-codex/gpt-6.3-astra": sha256CanonicalJson(oldAstraModel) },
				}),
			);

			// Update marker with modern installed_files so changing upstream agents.ts is detected as upstream drift
			fs.writeFileSync(
				path.join(subDir, SUBAGENT_MARKER_FILENAME),
				JSON.stringify({
					pi_version: "1.9.0",
					upstream_index_sha256: sha256Text(indexBody),
					upstream_agents_sha256: sha256Text(agentsBody),
					upstream_files: { "index.ts": sha256Text(indexBody), "agents.ts": sha256Text(agentsBody) },
					installed_files: {
						"index.ts": sha256FileNormalized(path.join(subDir, "index.ts")),
						"agents.ts": sha256FileNormalized(path.join(subDir, "agents.ts")),
						"subagent-companion.ts": sha256FileNormalized(path.join(subDir, "subagent-companion.ts")),
					},
					patch_sha256: COMPANION_MANIFEST.patchSha256,
					companion_sha256: COMPANION_MANIFEST.companionSha256,
				}),
			);

			const drifted = inspectCompanionDrift({ agentDir: upToDate, repoDir: root, piPackageDir: pi110 });
			assert.equal(drifted.subagent.status, "drifted");
			assert.equal(drifted.subagent.upstreamAgentsDrifted, true);
			assert.equal(drifted.agents["codex.md"].status, "stale-official");
			assert.equal(drifted.models.entries["openai-codex/gpt-6.3-astra"].status, "stale-official");
			assert.equal(drifted.hasAutoSyncableDrift, true);
			const toast = checkStartupCompanionDrift(upToDate, { repoDir: root, piPackageDir: pi110 });
			assert.ok(toast);
			assert.match(toast, /extensions\/subagent/);
			assert.match(toast, /agents\/codex\.md/);
			assert.match(toast, /gpt-6\.2-astra:medium -> openai-codex\/gpt-6\.3-astra:medium/);
			assert.match(toast, /models\.json/);
			assert.match(toast, /sync-pi-setup\.mjs" --agent-dir .* --pi-package .* --upgrade-only --apply/);

			// Customized/pre-marker codex.md still on deprecated gpt-6.2-astra warns without auto-sync claim
			const customOldCodex = OLD_07X_CODEX_MD.replace("<!-- managed-by: ping-expert SETUP_PI.md -->\n\n", "");
			fs.writeFileSync(path.join(upToDate, "agents", "codex.md"), customOldCodex);
			fs.writeFileSync(path.join(pi110, "examples", "extensions", "subagent", "agents.ts"), agentsBody);
			fs.unlinkSync(path.join(upToDate, "models.json"));
			const deprecatedCustom = inspectCompanionDrift({ agentDir: upToDate, repoDir: root, piPackageDir: pi110 });
			assert.equal(deprecatedCustom.agents["codex.md"].status, "customized");
			assert.equal(deprecatedCustom.agents["codex.md"].deprecatedModel, "openai-codex/gpt-6.2-astra:medium");
			assert.equal(deprecatedCustom.hasAutoSyncableDrift, false);
			const customToast = checkStartupCompanionDrift(upToDate, { repoDir: root, piPackageDir: pi110 });
			assert.ok(customToast);
			assert.match(customToast, /deprecated openai-codex\/gpt-6\.2-astra:medium/);
			assert.doesNotMatch(customToast, /--upgrade-only --apply/);
		} finally {
			fs.rmSync(tmp, { recursive: true, force: true });
		}
	});

	it("notifies startup drift once in UI sessions and respects headless mode and PING_EXPERT_CHECK_DRIFT=off", () => {
		const tmp = makeTempDir();
		const origDir = process.env.PI_CODING_AGENT_DIR;
		const savedPingEnv = Object.entries(process.env).filter(([key]) => key.startsWith("PING_EXPERT_"));
		for (const [key] of savedPingEnv) delete process.env[key];
		process.env.PI_CODING_AGENT_DIR = tmp;
		try {
			fs.mkdirSync(path.join(tmp, "agents"), { recursive: true });
			fs.writeFileSync(path.join(tmp, "agents", "codex.md"), OLD_07X_CODEX_MD);

			const handlers = new Map<string, (...args: any[]) => void>();
			const fakePi = {
				registerMcpServer: () => {},
				on: (event: string, fn: (...args: any[]) => void) => handlers.set(event, fn),
				getAllTools: () => [],
				getCommands: () => [],
			};
			pingExpertExtension(fakePi as any);

			const notifications: string[] = [];
			// Headless session_start does not notify or consume the one-shot UI check
			handlers.get("session_start")?.({}, { hasUI: false, ui: { notify: (m: string) => notifications.push(m) } });
			assert.equal(notifications.length, 0);

			// First UI session_start notifies once
			handlers.get("session_start")?.({}, { hasUI: true, ui: { notify: (m: string) => notifications.push(m) } });
			assert.equal(notifications.length, 1);
			assert.match(notifications[0], /agents\/codex\.md/);

			// Second UI session_start in same process does not re-notify
			handlers.get("session_start")?.({}, { hasUI: true, ui: { notify: (m: string) => notifications.push(m) } });
			assert.equal(notifications.length, 1);

			// Opt-out via ping-expert.json silences startup drift notification
			fs.writeFileSync(path.join(tmp, "ping-expert.json"), JSON.stringify({ PING_EXPERT_CHECK_DRIFT: "off" }));
			const optOutHandlers = new Map<string, (...args: any[]) => void>();
			pingExpertExtension({
				registerMcpServer: () => {},
				on: (event: string, fn: (...args: any[]) => void) => optOutHandlers.set(event, fn),
				getAllTools: () => [],
				getCommands: () => [],
			} as any);
			const optOutNotes: string[] = [];
			optOutHandlers.get("session_start")?.({}, { hasUI: true, ui: { notify: (m: string) => optOutNotes.push(m) } });
			assert.deepEqual(optOutNotes, []);
		} finally {
			if (origDir === undefined) delete process.env.PI_CODING_AGENT_DIR;
			else process.env.PI_CODING_AGENT_DIR = origDir;
			for (const [key, value] of savedPingEnv) {
				if (value !== undefined) process.env[key] = value;
			}
			fs.rmSync(tmp, { recursive: true, force: true });
		}
	});

	it("evaluates verify-pi-setup drift failures vs warnings and validates frontmatter models", () => {
		const tmp = makeTempDir();
		const root = fileURLToPath(new URL("..", import.meta.url));
		try {
			const catalog = [
				{ provider: "openai-codex", id: "gpt-6.3-astra" },
				{ provider: "openai-codex", id: "gpt-6.2-astra" },
				{ provider: "anthropic", id: "claude-fable-5-2" },
				{ provider: "anthropic", id: "claude-fable-5-2:custom-tag" },
			];
			const fakeRuntime = {
				getModel: (p: string, id: string) => catalog.find((m) => m.provider === p && m.id === id),
				getModels: (p?: string) => (p ? catalog.filter((m) => m.provider === p) : catalog),
			};

			assert.equal(
				resolveModelInRuntime(fakeRuntime, splitModelSpec("anthropic/claude-fable-5-2:custom-tag")).resolved,
				true,
			);
			assert.equal(
				resolveModelInRuntime(fakeRuntime, splitModelSpec("openai-codex/gpt-6.3-astra:medium")).resolved,
				true,
			);
			assert.equal(resolveModelInRuntime(fakeRuntime, splitModelSpec("claude-fable-5-2:xhigh")).resolved, true);

			// Stale official codex.md and retired official fable.md both fail under --expect-companion
			fs.mkdirSync(path.join(tmp, "agents"), { recursive: true });
			fs.writeFileSync(path.join(tmp, "agents", "codex.md"), OLD_07X_CODEX_MD);
			fs.writeFileSync(path.join(tmp, "agents", "fable.md"), RETIRED_FABLE_MD);
			const staleEval = evaluateCompanionDriftChecks({
				companionDrift: inspectCompanionDrift({ agentDir: tmp, repoDir: root, piPackageDir: "" }),
				modelRuntime: fakeRuntime,
				expectCompanion: true,
				expectMythos: false,
			});
			assert.ok(staleEval.failures.some((f) => f.includes("agents/codex.md") && f.includes("outdated official template")));
			assert.ok(staleEval.failures.some((f) => f.includes("agents/fable.md") && f.includes("retired official coding subagent")));

			// Customized codex.md with nonexistent model fails even though it's customized
			fs.writeFileSync(
				path.join(tmp, "agents", "codex.md"),
				"---\nname: codex\nmodel: openai-codex/missing-model:medium\n---\ncustom\n",
			);
			const brokenEval = evaluateCompanionDriftChecks({
				companionDrift: inspectCompanionDrift({ agentDir: tmp, repoDir: root, piPackageDir: "" }),
				modelRuntime: fakeRuntime,
				expectCompanion: true,
				expectMythos: false,
			});
			assert.ok(brokenEval.failures.some((f) => f.includes("does not resolve in ModelRuntime")));

			// Customized codex.md omitting model + customized retired fable.md -> warnings only, zero failures
			fs.writeFileSync(path.join(tmp, "agents", "codex.md"), "---\nname: codex\n---\ncustom\n");
			fs.writeFileSync(
				path.join(tmp, "agents", "fable.md"),
				RETIRED_FABLE_MD.replace("tools: read, bash, edit, write, grep, find, ls", "tools: read, grep, find, ls"),
			);
			const customEval = evaluateCompanionDriftChecks({
				companionDrift: inspectCompanionDrift({ agentDir: tmp, repoDir: root, piPackageDir: "" }),
				modelRuntime: fakeRuntime,
				expectCompanion: true,
				expectMythos: false,
			});
			assert.deepEqual(customEval.failures, []);
			assert.ok(customEval.warnings.some((w) => w.includes("omits frontmatter model")));
			assert.ok(customEval.warnings.some((w) => w.includes("agents/fable.md is a customized copy of a retired coding subagent")));

			// expectMythos: true succeeds with NO mythos.md (Mythos is model-catalog only, never a coding subagent)
			fs.copyFileSync(path.join(root, "docs", "pi-setup", "agents", "codex.md"), path.join(tmp, "agents", "codex.md"));
			fs.unlinkSync(path.join(tmp, "agents", "fable.md"));
			const mythosEval = evaluateCompanionDriftChecks({
				companionDrift: inspectCompanionDrift({ agentDir: tmp, repoDir: root, piPackageDir: "" }),
				modelRuntime: fakeRuntime,
				expectCompanion: true,
				expectMythos: true,
			});
			assert.deepEqual(mythosEval.failures, []);
			assert.deepEqual(mythosEval.warnings, []);

			// Part A-only users (expectCompanion: false, undetected) are not warned about unrelated broken symlinks
			const partADir = path.join(tmp, "part-a-broken-sym");
			fs.mkdirSync(path.join(partADir, "agents"), { recursive: true });
			fs.symlinkSync(path.join(tmp, "missing-retired.md"), path.join(partADir, "agents", "fable.md"));
			const partAEval = evaluateCompanionDriftChecks({
				companionDrift: inspectCompanionDrift({ agentDir: partADir, repoDir: root, piPackageDir: "" }),
				modelRuntime: fakeRuntime,
				expectCompanion: false,
				expectMythos: false,
			});
			assert.deepEqual(partAEval.failures, []);
			assert.deepEqual(partAEval.warnings, []);
		} finally {
			fs.rmSync(tmp, { recursive: true, force: true });
		}
	});

	it("evaluates verify-pi-setup Codex companion load, ordering, and config checks", () => {
		const tmp = makeTempDir();
		try {
			const parsed = parseVerifyArgs(["--pi-package", "/pi", "--expect-companion", "--expect-codex-compat"]);
			assert.equal(parsed.ok, true);
			assert.equal(parsed.opts?.expectCodexCompat, true);

			const longCtxPath = "/agent/npm/node_modules/pi-openai-long-context/index.ts";
			const compatPath = "/agent/npm/node_modules/pi-openai-codex-compat/extensions/index.ts";
			const goodChild = {
				source: "/agent/extensions/subagent/subagent-companion.ts",
				args: ["-e", longCtxPath, "-e", compatPath],
				tools: ["read", "bash", "edit", "write", "grep", "find", "ls", "apply_patch", "exec_command", "write_stdin", "shell_command"],
				envKeys: ["PI_OPENAI_CODEX_COMPAT_IMAGE_GENERATION"],
			};

			// Clean full setup -> zero failures, zero warnings
			fs.writeFileSync(path.join(tmp, "openai-long-context.json"), JSON.stringify({ autoEnable: true }));
			fs.writeFileSync(
				path.join(tmp, "openai-codex-compat.json"),
				JSON.stringify({ speed: "fast", autoCompactAtPercent: 90 }),
			);
			const clean = evaluateCodexCompanionChecks({
				loadedExtPaths: [longCtxPath, compatPath],
				codexCompanionConfigs: inspectCodexCompanionConfigs(tmp, { compactionEnabled: true }),
				piVersion: "1.10.0",
				expectCompanion: true,
				expectCodexCompat: true,
				resolvedCodexChild: goodChild,
				installedSubagentHasToolsWiring: true,
			});
			assert.equal(clean.longContextLoaded, true);
			assert.equal(clean.codexCompatLoaded, true);
			assert.equal(clean.codexExtensionOrderOk, true);
			assert.deepEqual(clean.failures, []);
			assert.deepEqual(clean.warnings, []);

			// Reversed load order -> hard failure under Part B
			const reversed = evaluateCodexCompanionChecks({
				loadedExtPaths: [compatPath, longCtxPath],
				codexCompanionConfigs: inspectCodexCompanionConfigs(tmp, { compactionEnabled: true }),
				piVersion: "1.10.0",
				expectCompanion: true,
				expectCodexCompat: true,
				resolvedCodexChild: goodChild,
				installedSubagentHasToolsWiring: true,
			});
			assert.equal(reversed.codexExtensionOrderOk, false);
			assert.ok(reversed.failures.some((f) => f.includes("before pi-openai-codex-compat")));

			// Missing packages & broken child wiring & Pi < 1.10.0 under --expect-codex-compat -> hard failures
			const missingHard = evaluateCodexCompanionChecks({
				loadedExtPaths: [],
				codexCompanionConfigs: inspectCodexCompanionConfigs(tmp, { compactionEnabled: true }),
				piVersion: "1.9.0",
				expectCompanion: true,
				expectCodexCompat: true,
				resolvedCodexChild: { source: "x", args: ["-e", longCtxPath], tools: ["read", "bash"] },
				installedSubagentHasToolsWiring: false,
			});
			assert.ok(missingHard.failures.some((f) => f.includes("requires Pi 1.10.0+")));
			assert.ok(missingHard.failures.some((f) => f.includes("pi-openai-long-context did not load")));
			assert.ok(missingHard.failures.some((f) => f.includes("pi-openai-codex-compat did not load")));
			assert.ok(missingHard.failures.some((f) => f.includes("did not resolve pi-openai-codex-compat")));
			assert.ok(missingHard.failures.some((f) => f.includes("did not expand Codex replacement tools")));
			assert.ok(missingHard.failures.some((f) => f.includes("childExtensions.tools")));

			// Child resolver import error surfaces as warning instead of silent pass
			const childImportErr = evaluateCodexCompanionChecks({
				loadedExtPaths: [longCtxPath, compatPath],
				codexCompanionConfigs: inspectCodexCompanionConfigs(tmp, { compactionEnabled: true }),
				piVersion: "1.10.0",
				expectCompanion: true,
				expectCodexCompat: true,
				resolvedCodexChild: null,
				resolvedCodexChildError: "ERR_UNSUPPORTED_NODE_IMPORT",
				installedSubagentHasToolsWiring: true,
			});
			assert.deepEqual(childImportErr.failures, []);
			assert.ok(childImportErr.warnings.some((w) => w.includes("ERR_UNSUPPORTED_NODE_IMPORT")));

			// Plain --expect-companion on Pi 1.9.0 with long-context loaded -> warning tailored to Fast + native compaction only
			const missingLegacyCompatOnly = evaluateCodexCompanionChecks({
				loadedExtPaths: [longCtxPath],
				codexCompanionConfigs: inspectCodexCompanionConfigs(tmp, { compactionEnabled: true }),
				piVersion: "1.9.0",
				expectCompanion: true,
				expectCodexCompat: false,
			});
			assert.deepEqual(missingLegacyCompatOnly.failures, []);
			assert.ok(missingLegacyCompatOnly.warnings.some((w) => w.includes("older than 1.10.0")));
			assert.ok(missingLegacyCompatOnly.warnings.every((w) => !w.includes("872k long context")));

			// Preserved user overrides (autoEnable: false, speed: "standard", compaction.enabled: false) -> warnings, not failures
			fs.writeFileSync(path.join(tmp, "openai-long-context.json"), JSON.stringify({ autoEnable: false }));
			fs.writeFileSync(path.join(tmp, "openai-codex-compat.json"), JSON.stringify({ speed: "standard" }));
			const overrides = evaluateCodexCompanionChecks({
				loadedExtPaths: [longCtxPath, compatPath],
				codexCompanionConfigs: inspectCodexCompanionConfigs(tmp, { compactionEnabled: false }),
				piVersion: "1.10.0",
				expectCompanion: true,
				expectCodexCompat: true,
				resolvedCodexChild: goodChild,
				installedSubagentHasToolsWiring: true,
			});
			assert.deepEqual(overrides.failures, []);
			assert.ok(overrides.warnings.some((w) => w.includes("autoEnable=false")));
			assert.ok(overrides.warnings.some((w) => w.includes('speed="standard"')));
			assert.ok(overrides.warnings.some((w) => w.includes("autoCompactAtPercent")));
			assert.ok(overrides.warnings.some((w) => w.includes("compaction.enabled=false")));

			// speedByModel override (bare or provider-qualified) satisfies Fast check even when global speed is "standard"
			for (const key of ["gpt-6.3-astra", "openai-codex/gpt-6.3-astra"]) {
				fs.writeFileSync(
					path.join(tmp, "openai-codex-compat.json"),
					JSON.stringify({ speed: "standard", speedByModel: { [key]: "ultrafast" }, autoCompactAtPercent: 90 }),
				);
				const modelSpeedOk = evaluateCodexCompanionChecks({
					loadedExtPaths: [longCtxPath, compatPath],
					codexCompanionConfigs: inspectCodexCompanionConfigs(tmp, { compactionEnabled: true }),
					piVersion: "1.10.0",
					expectCompanion: true,
					expectCodexCompat: true,
					resolvedCodexChild: goodChild,
					installedSubagentHasToolsWiring: true,
				});
				assert.deepEqual(modelSpeedOk.failures, []);
				assert.ok(!modelSpeedOk.warnings.some((w) => w.includes("Fast mode is off")));
			}

			// Malformed config JSON -> hard failure under Part B
			fs.writeFileSync(path.join(tmp, "openai-codex-compat.json"), "{bad json");
			const badJson = evaluateCodexCompanionChecks({
				loadedExtPaths: [longCtxPath, compatPath],
				codexCompanionConfigs: inspectCodexCompanionConfigs(tmp, { compactionEnabled: true }),
				piVersion: "1.10.0",
				expectCompanion: true,
				expectCodexCompat: true,
				resolvedCodexChild: goodChild,
				installedSubagentHasToolsWiring: true,
			});
			assert.ok(badJson.failures.some((f) => f.includes("openai-codex-compat.json is invalid")));

			// Part A-only verifier call (expectCompanion: false, expectCodexCompat: false): zero failures, no Part B preference spam
			const partAOnly = evaluateCodexCompanionChecks({
				loadedExtPaths: [compatPath, longCtxPath],
				codexCompanionConfigs: inspectCodexCompanionConfigs(tmp, { compactionEnabled: false }),
				piVersion: "1.10.0",
				expectCompanion: false,
				expectCodexCompat: false,
			});
			assert.deepEqual(partAOnly.failures, []);
			assert.ok(partAOnly.warnings.some((w) => w.includes("before pi-openai-codex-compat")));
			assert.ok(partAOnly.warnings.some((w) => w.includes("openai-codex-compat.json is invalid")));
			assert.ok(!partAOnly.warnings.some((w) => w.includes("compaction.enabled=false")));
		} finally {
			fs.rmSync(tmp, { recursive: true, force: true });
		}
	});

	it("sync-pi-setup upgrades stale official agents/models safely, removes retired official agents, preserves customizations, and stays idempotent", () => {
		const tmp = makeTempDir();
		const root = fileURLToPath(new URL("..", import.meta.url));
		try {
			const agentDir = path.join(tmp, "agent");
			fs.mkdirSync(path.join(agentDir, "agents"), { recursive: true });
			// 1. Stale 0.7.x codex.md (should upgrade + back up)
			fs.writeFileSync(path.join(agentDir, "agents", "codex.md"), OLD_07X_CODEX_MD);
			// 2. Customized retired fable.md with narrowed tools (must remain untouched)
			const customFable = RETIRED_FABLE_MD.replace(
				"tools: read, bash, edit, write, grep, find, ls",
				"tools: read, grep, find, ls",
			);
			fs.writeFileSync(path.join(agentDir, "agents", "fable.md"), customFable);
			// 3. Unmodified retired official mythos.md (should back up and remove)
			fs.writeFileSync(path.join(agentDir, "agents", "mythos.md"), RETIRED_MYTHOS_MD);
			// 4. models.json with stale official gpt-6.3-astra (different indentation) + customized mythos + other provider
			const staleAstra = { id: "gpt-6.3-astra", api: "openai-codex-responses", contextWindow: 128000 };
			const customMythosModel = { id: "claude-mythos-5-2", api: "anthropic-messages", contextWindow: 500000 };
			fs.writeFileSync(
				path.join(agentDir, "models.json"),
				JSON.stringify(
					{
						providers: {
							"openai-codex": { models: [staleAstra, { id: "other-codex" }] },
							anthropic: { models: [customMythosModel] },
							custom: { baseUrl: "https://example.invalid", models: [] },
						},
					},
					null,
					4,
				),
			);
			fs.writeFileSync(
				path.join(agentDir, SETUP_STATE_FILENAME),
				JSON.stringify({
					version: 1,
					agent_templates: { "mythos.md": sha256Text(RETIRED_MYTHOS_MD) },
					model_entries: { "openai-codex/gpt-6.3-astra": sha256CanonicalJson(staleAstra) },
				}),
			);

			// Dry-run does not modify files or create backups
			const dryRun = runSync({
				agentDir,
				repoDir: root,
				skipSubagent: true,
				skipAstraModel: true, // existing stale official entry must STILL plan upgrade!
				apply: false,
			});
			assert.equal(dryRun.ok, true);
			assert.equal(dryRun.mode, "check");
			assert.equal(dryRun.backupDir, null);
			assert.equal(dryRun.agents.items["codex.md"].action, "upgrade");
			assert.equal(dryRun.agents.retired["fable.md"].action, "skip-customized");
			assert.equal(dryRun.agents.retired["mythos.md"].action, "remove-retired");
			assert.equal(dryRun.models.items["openai-codex/gpt-6.3-astra"].action, "upgrade");
			assert.equal(dryRun.models.items["anthropic/claude-mythos-5-2"].action, "skip-customized");
			assert.equal(fs.existsSync(path.join(agentDir, "backups")), false);
			assert.equal(fs.existsSync(path.join(agentDir, "agents", "mythos.md")), true);

			// Apply performs backups, upgrades codex.md, removes retired mythos.md, and preserves custom fable.md
			const applied = runSync({
				agentDir,
				repoDir: root,
				skipSubagent: true,
				skipAstraModel: true,
				apply: true,
			});
			assert.equal(applied.ok, true);
			assert.ok(applied.backupDir && fs.existsSync(applied.backupDir));
			assert.ok(fs.existsSync(path.join(applied.backupDir, "agents", "codex.md")));
			assert.ok(fs.existsSync(path.join(applied.backupDir, "agents", "mythos.md")));
			assert.ok(fs.existsSync(path.join(applied.backupDir, "models.json")));
			assert.equal(
				sha256FileNormalized(path.join(agentDir, "agents", "codex.md")),
				COMPANION_MANIFEST.agents["codex.md"].currentSha256,
			);
			assert.equal(fs.existsSync(path.join(agentDir, "agents", "mythos.md")), false);
			assert.equal(
				sha256FileNormalized(path.join(applied.backupDir, "agents", "mythos.md")),
				COMPANION_MANIFEST.retiredAgents["mythos.md"].sha256s[0],
			);
			assert.equal(fs.readFileSync(path.join(agentDir, "agents", "fable.md"), "utf8"), customFable);

			const updatedModels = JSON.parse(fs.readFileSync(path.join(agentDir, "models.json"), "utf8"));
			const astraEntry = updatedModels.providers["openai-codex"].models.find((m: any) => m.id === "gpt-6.3-astra");
			assert.equal(
				sha256CanonicalJson(astraEntry),
				COMPANION_MANIFEST.models["openai-codex/gpt-6.3-astra"].currentCanonicalSha256,
			);
			assert.ok(updatedModels.providers["openai-codex"].models.some((m: any) => m.id === "other-codex"));
			assert.deepEqual(updatedModels.providers.anthropic.models, [customMythosModel]);
			assert.deepEqual(updatedModels.providers.custom, { baseUrl: "https://example.invalid", models: [] });

			// Recorded state only tracks verified official active templates/entries, never customized or retired ones
			const state = JSON.parse(fs.readFileSync(path.join(agentDir, SETUP_STATE_FILENAME), "utf8"));
			assert.equal(state.agent_templates["codex.md"], COMPANION_MANIFEST.agents["codex.md"].currentSha256);
			assert.equal(state.agent_templates["fable.md"], undefined);
			assert.equal(state.agent_templates["mythos.md"], undefined);
			assert.equal(
				state.model_entries["openai-codex/gpt-6.3-astra"],
				COMPANION_MANIFEST.models["openai-codex/gpt-6.3-astra"].currentCanonicalSha256,
			);
			assert.equal(state.model_entries["anthropic/claude-mythos-5-2"], undefined);

			// Second apply is idempotent: no new backup directory and no state rewrite
			const second = runSync({ agentDir, repoDir: root, skipSubagent: true, apply: true });
			assert.equal(second.ok, true);
			assert.equal(second.backupDir, null);
			assert.equal(second.stateWritten, false);
			assert.equal(second.agents.items["codex.md"].action, "up-to-date");
			assert.equal(second.agents.retired["mythos.md"].action, "absent");
			assert.equal(second.models.items["openai-codex/gpt-6.3-astra"].action, "up-to-date");
		} finally {
			fs.rmSync(tmp, { recursive: true, force: true });
		}
	});

	it("sync-pi-setup stages, patches, guards symlinks/unmanaged/local edits, and detects managed Pi layout", () => {
		const tmp = makeTempDir();
		try {
			// Build a self-contained synthetic repo + Pi package fixture so Step 7 runs in CI without Pi installed
			const fakeRepo = path.join(tmp, "repo");
			const fakeDocs = path.join(fakeRepo, "docs", "pi-setup");
			fs.mkdirSync(path.join(fakeDocs, "agents"), { recursive: true });
			const origIndex = "import { discoverAgents } from './agents.ts';\nexport default function() {}\n";
			const patchText = [
				"--- a/index.ts",
				"+++ b/index.ts",
				"@@ -1,2 +1,3 @@",
				" import { discoverAgents } from './agents.ts';",
				"+import { helper } from './subagent-companion.ts';",
				" export default function() {}",
				"",
			].join("\n");
			fs.writeFileSync(path.join(fakeDocs, COMPANION_MANIFEST.patchFile), patchText);
			fs.writeFileSync(path.join(fakeDocs, COMPANION_MANIFEST.companionFile), "export const helper = 1;\n");

			const agentDir = path.join(tmp, "agent");
			const installRoot = path.join(agentDir, "install");
			const relPkg = path.join(installRoot, "releases", "1.10.0", "node_modules", "@earendil-works", "pi-coding-agent");
			fs.mkdirSync(path.join(relPkg, "examples", "extensions", "subagent"), { recursive: true });
			fs.writeFileSync(path.join(installRoot, "current-version"), "1.10.0\n");
			fs.writeFileSync(
				path.join(relPkg, "package.json"),
				JSON.stringify({ name: "@earendil-works/pi-coding-agent", version: "1.10.0" }),
			);
			fs.writeFileSync(path.join(relPkg, "examples", "extensions", "subagent", "index.ts"), origIndex);
			fs.writeFileSync(path.join(relPkg, "examples", "extensions", "subagent", "agents.ts"), "export const a = 1;\n");
			fs.writeFileSync(path.join(relPkg, "examples", "extensions", "subagent", "extra.ts"), "export const e = 1;\n");

			const resolvedPkg = resolvePiPackageInfo({ agentDir, processEnv: {}, argv1: "" });
			assert.equal(resolvedPkg?.version, "1.10.0");
			assert.equal(resolvedPkg?.dir, relPkg);

			// Fresh install via sync-pi-setup
			const install = runSync({
				agentDir,
				repoDir: fakeRepo,
				piPackageDir: relPkg,
				skipAgents: true,
				skipModels: true,
				apply: true,
			});
			assert.equal(install.ok, true);
			assert.equal(install.subagent.action, "install");
			assert.equal(install.subagent.applied, true);
			assert.ok(fs.existsSync(path.join(agentDir, "extensions", "subagent", "extra.ts")));
			const marker = JSON.parse(
				fs.readFileSync(path.join(agentDir, "extensions", "subagent", SUBAGENT_MARKER_FILENAME), "utf8"),
			);
			assert.ok(marker.upstream_files["extra.ts"]);
			assert.ok(marker.installed_files["index.ts"]);

			// Local hand-edit to installed index.ts is detected and NOT overwritten
			fs.appendFileSync(path.join(agentDir, "extensions", "subagent", "index.ts"), "// my local edit\n");
			fs.writeFileSync(path.join(fakeDocs, COMPANION_MANIFEST.companionFile), "export const helper = 2;\n");
			const guarded = runSync({
				agentDir,
				repoDir: fakeRepo,
				piPackageDir: relPkg,
				skipAgents: true,
				skipModels: true,
				apply: true,
			});
			assert.equal(guarded.ok, true);
			assert.equal(guarded.subagent.action, "skip-customized");
			assert.match(fs.readFileSync(path.join(agentDir, "extensions", "subagent", "index.ts"), "utf8"), /my local edit/);

			// Symlink guard
			const symAgentDir = path.join(tmp, "sym-agent");
			fs.mkdirSync(path.join(symAgentDir, "extensions"), { recursive: true });
			fs.symlinkSync(path.join(relPkg, "examples", "extensions", "subagent"), path.join(symAgentDir, "extensions", "subagent"));
			const symRes = runSync({
				agentDir: symAgentDir,
				repoDir: fakeRepo,
				piPackageDir: relPkg,
				skipAgents: true,
				skipModels: true,
				apply: true,
			});
			assert.equal(symRes.ok, true);
			assert.equal(symRes.subagent.action, "skip-symlink");

			// Unmanaged directory guard
			const unmAgentDir = path.join(tmp, "unmanaged-agent");
			fs.mkdirSync(path.join(unmAgentDir, "extensions", "subagent"), { recursive: true });
			fs.writeFileSync(path.join(unmAgentDir, "extensions", "subagent", "index.ts"), "// custom\n");
			const unmRes = runSync({
				agentDir: unmAgentDir,
				repoDir: fakeRepo,
				piPackageDir: relPkg,
				skipAgents: true,
				skipModels: true,
				apply: true,
			});
			assert.equal(unmRes.ok, true);
			assert.equal(unmRes.subagent.action, "skip-unmanaged");
		} finally {
			fs.rmSync(tmp, { recursive: true, force: true });
		}
	});

	it("enforces strict CLI args, symlink execution, symlink/mode preservation, fail-closed marker/state, and --upgrade-only", () => {
		const tmp = makeTempDir();
		const root = fileURLToPath(new URL("..", import.meta.url));
		try {
			// Strict CLI argument parsing
			assert.equal(parseSyncArgs(["--unknown"]).ok, false);
			assert.equal(parseSyncArgs(["--pi-package", "--apply"]).ok, false);
			assert.equal(parseSyncArgs(["--apply=true"]).ok, false);
			const inlineParsed = parseSyncArgs(["--agent-dir=/tmp/demo", "--pi-package=", "--upgrade-only", "--apply"]);
			assert.equal(inlineParsed.ok, true);
			if (inlineParsed.ok) {
				assert.equal(inlineParsed.opts.piPackageDir, "");
				assert.equal(inlineParsed.opts.upgradeOnly, true);
				assert.equal(inlineParsed.opts.apply, true);
			}
			assert.equal(parseVerifyArgs(["--unknown"]).ok, false);
			assert.equal(parseVerifyArgs(["--pi-package", "--expect-companion"]).ok, false);

			// Spawning both CLIs through symlinks runs main() cleanly (and rejects unknown flags with exit 2)
			const syncLink = path.join(tmp, "sync-link.mjs");
			const verifyLink = path.join(tmp, "verify-link.mjs");
			fs.symlinkSync(path.join(root, "docs", "pi-setup", "sync-pi-setup.mjs"), syncLink);
			fs.symlinkSync(path.join(root, "docs", "pi-setup", "verify-pi-setup.mjs"), verifyLink);
			const badSync = spawnSync(process.execPath, [syncLink, "--bogus"], { encoding: "utf8" });
			assert.equal(badSync.status, 2);
			assert.equal(JSON.parse(badSync.stderr).ok, false);
			const badVerify = spawnSync(process.execPath, [verifyLink, "--bogus"], { encoding: "utf8" });
			assert.equal(badVerify.status, 2);
			assert.equal(JSON.parse(badVerify.stderr).ok, false);
			const okSync = spawnSync(
				process.execPath,
				[syncLink, `--agent-dir=${path.join(tmp, "cli-agent")}`, "--skip-subagent", "--check"],
				{ encoding: "utf8" },
			);
			assert.equal(okSync.status, 0);
			assert.equal(JSON.parse(okSync.stdout).mode, "check");

			// Providerless getModels() throwing does not crash resolveModelInRuntime
			const throwingRuntime = {
				getModel: () => undefined,
				getModels: () => {
					throw new Error("provider required");
				},
			};
			assert.equal(resolveModelInRuntime(throwingRuntime, splitModelSpec("claude-fable-5-2")).resolved, false);

			// Live & broken symlinks for agents/*.md and models.json are never clobbered
			const symDir = path.join(tmp, "sym-files");
			fs.mkdirSync(path.join(symDir, "agents"), { recursive: true });
			const externalCodex = path.join(tmp, "dotfiles-codex.md");
			fs.writeFileSync(externalCodex, OLD_07X_CODEX_MD);
			fs.symlinkSync(externalCodex, path.join(symDir, "agents", "codex.md"));
			fs.symlinkSync(path.join(tmp, "does-not-exist.md"), path.join(symDir, "agents", "fable.md"));
			fs.symlinkSync(path.join(tmp, "does-not-exist-models.json"), path.join(symDir, "models.json"));
			const symSync = runSync({ agentDir: symDir, repoDir: root, skipSubagent: true, apply: true });
			assert.equal(symSync.agents.items["codex.md"].action, "skip-symlink");
			assert.equal(symSync.agents.retired["fable.md"].action, "skip-symlink");
			assert.equal(symSync.models.action, "skip-symlink");
			assert.equal(fs.lstatSync(path.join(symDir, "agents", "codex.md")).isSymbolicLink(), true);
			assert.equal(fs.lstatSync(path.join(symDir, "agents", "fable.md")).isSymbolicLink(), true);
			assert.equal(fs.lstatSync(path.join(symDir, "models.json")).isSymbolicLink(), true);

			// Restrictive 0o600 permissions on models.json are preserved on upgrade
			const permDir = path.join(tmp, "perm-agent");
			fs.mkdirSync(permDir, { recursive: true });
			const staleAstra = { id: "gpt-6.3-astra", api: "openai-codex-responses", contextWindow: 128000 };
			const modelsPath = path.join(permDir, "models.json");
			fs.writeFileSync(modelsPath, JSON.stringify({ providers: { "openai-codex": { models: [staleAstra] } } }), {
				mode: 0o600,
			});
			fs.chmodSync(modelsPath, 0o600);
			fs.writeFileSync(
				path.join(permDir, SETUP_STATE_FILENAME),
				JSON.stringify({
					version: 1,
					agent_templates: {},
					model_entries: { "openai-codex/gpt-6.3-astra": sha256CanonicalJson(staleAstra) },
				}),
			);
			const permSync = runSync({
				agentDir: permDir,
				repoDir: root,
				skipSubagent: true,
				skipAgents: true,
				apply: true,
			});
			assert.equal(permSync.ok, true);
			assert.equal(permSync.models.applied, true);
			if (process.platform !== "win32") {
				assert.equal(fs.statSync(modelsPath).mode & 0o777, 0o600);
			}

			// Partial structureError in models.json must NOT record unapplied hashes in state
			const structDir = path.join(tmp, "struct-err");
			fs.mkdirSync(structDir, { recursive: true });
			const badModelsRaw = JSON.stringify({
				providers: { anthropic: { models: "not-an-array" } },
			});
			fs.writeFileSync(path.join(structDir, "models.json"), badModelsRaw);
			const structRes = runSync({
				agentDir: structDir,
				repoDir: root,
				skipSubagent: true,
				skipAgents: true,
				includeMythos: true,
				apply: true,
			});
			assert.equal(structRes.ok, false);
			assert.equal(structRes.models.applied, false);
			assert.equal(structRes.models.items["openai-codex/gpt-6.3-astra"].applied, false);
			assert.equal(fs.readFileSync(path.join(structDir, "models.json"), "utf8"), badModelsRaw);
			assert.equal(fs.existsSync(path.join(structDir, SETUP_STATE_FILENAME)), false);

			// Unsupported setup state version is preserved untouched (never overwritten)
			const badStateDir = path.join(tmp, "bad-state");
			fs.mkdirSync(badStateDir, { recursive: true });
			const futureState = JSON.stringify({ version: 99, agent_templates: {} });
			fs.writeFileSync(path.join(badStateDir, SETUP_STATE_FILENAME), futureState);
			const badStateRes = runSync({
				agentDir: badStateDir,
				repoDir: root,
				skipSubagent: true,
				skipModels: true,
				apply: true,
			});
			assert.equal(badStateRes.stateWritten, false);
			assert.equal(fs.readFileSync(path.join(badStateDir, SETUP_STATE_FILENAME), "utf8"), futureState);

			// --upgrade-only upgrades stale codex.md without creating models.json, and --include-mythos never creates mythos.md
			const upgDir = path.join(tmp, "upgrade-only");
			fs.mkdirSync(path.join(upgDir, "agents"), { recursive: true });
			fs.writeFileSync(path.join(upgDir, "agents", "codex.md"), OLD_07X_CODEX_MD);
			const upgRes = runSync({
				agentDir: upgDir,
				repoDir: root,
				skipSubagent: true,
				includeMythos: true,
				upgradeOnly: true,
				apply: true,
			});
			assert.equal(upgRes.ok, true);
			assert.equal(upgRes.agents.items["codex.md"].action, "upgrade");
			assert.equal(upgRes.agents.retired["fable.md"].action, "absent");
			assert.equal(upgRes.agents.retired["mythos.md"].action, "absent");
			assert.equal(upgRes.models.items["openai-codex/gpt-6.3-astra"].action, "skip-upgrade-only");
			assert.equal(fs.existsSync(path.join(upgDir, "agents", "fable.md")), false);
			assert.equal(fs.existsSync(path.join(upgDir, "agents", "mythos.md")), false);
			assert.equal(fs.existsSync(path.join(upgDir, "models.json")), false);

			// Invalid marker fails closed; invalid --pi-package fails even on up-to-date subagent; failed patch suppresses repeat nag
			const subEdge = path.join(tmp, "sub-edge");
			const subDir = path.join(subEdge, "extensions", "subagent");
			fs.mkdirSync(subDir, { recursive: true });
			fs.writeFileSync(path.join(subDir, SUBAGENT_MARKER_FILENAME), "{corrupt");
			fs.writeFileSync(path.join(subDir, "index.ts"), "// keep me\n");
			const invalidMarkerRes = runSync({
				agentDir: subEdge,
				repoDir: root,
				piPackageDir: path.join(tmp, "nonexistent"),
				skipAgents: true,
				skipModels: true,
				apply: true,
			});
			assert.equal(invalidMarkerRes.ok, false);
			assert.equal(invalidMarkerRes.subagent.action, "error-invalid-marker");
			assert.equal(fs.readFileSync(path.join(subDir, "index.ts"), "utf8"), "// keep me\n");

			// Valid up-to-date marker + explicit invalid --pi-package must fail instead of returning up-to-date
			fs.writeFileSync(
				path.join(subDir, "agents.ts"),
				"export const a = 1;\n",
			);
			fs.copyFileSync(
				path.join(root, "docs", "pi-setup", "subagent-companion.ts"),
				path.join(subDir, "subagent-companion.ts"),
			);
			fs.writeFileSync(
				path.join(subDir, SUBAGENT_MARKER_FILENAME),
				JSON.stringify({
					pi_version: "1.9.0",
					upstream_index_sha256: COMPANION_MANIFEST.testedUpstreamIndexSha256,
					upstream_agents_sha256: COMPANION_MANIFEST.testedUpstreamAgentsSha256,
					installed_files: {
						"index.ts": sha256FileNormalized(path.join(subDir, "index.ts")),
						"agents.ts": sha256FileNormalized(path.join(subDir, "agents.ts")),
						"subagent-companion.ts": sha256FileNormalized(path.join(subDir, "subagent-companion.ts")),
					},
					patch_sha256: COMPANION_MANIFEST.patchSha256,
					companion_sha256: COMPANION_MANIFEST.companionSha256,
				}),
			);
			const invalidPkgRes = runSync({
				agentDir: subEdge,
				repoDir: root,
				piPackageDir: path.join(tmp, "not-a-pi-pkg"),
				skipAgents: true,
				skipModels: true,
				apply: false,
			});
			assert.equal(invalidPkgRes.ok, false);
			assert.equal(invalidPkgRes.subagent.action, "error-no-pi-package");

			// Unpatchable upstream Pi leaves existing subagent untouched and records failed_patch to suppress startup nag
			const unpatchablePi = makeFakePiPackage(tmp, "2.0.0", {
				"index.ts": "// completely rewritten upstream\n",
				"agents.ts": "export const a = 1;\n",
			});
			const failPatchRes = runSync({
				agentDir: subEdge,
				repoDir: root,
				piPackageDir: unpatchablePi,
				skipAgents: true,
				skipModels: true,
				apply: true,
			});
			assert.equal(failPatchRes.ok, false);
			assert.equal(failPatchRes.subagent.action, "error-patch-failed");
			assert.equal(fs.readFileSync(path.join(subDir, "index.ts"), "utf8"), "// keep me\n");
			assert.equal(checkStartupCompanionDrift(subEdge, { repoDir: root, piPackageDir: unpatchablePi }), null);

			// Legacy marker with hand-edited agents.ts or extra user file classifies as customized and is NOT overwritten
			const legDir = path.join(tmp, "legacy-edit");
			const legSub = path.join(legDir, "extensions", "subagent");
			fs.mkdirSync(legSub, { recursive: true });
			fs.writeFileSync(path.join(legSub, "index.ts"), "// patched\n");
			fs.writeFileSync(path.join(legSub, "agents.ts"), "// hand-edited legacy agents.ts\n");
			fs.copyFileSync(
				path.join(root, "docs", "pi-setup", "subagent-companion.ts"),
				path.join(legSub, "subagent-companion.ts"),
			);
			fs.writeFileSync(
				path.join(legSub, SUBAGENT_MARKER_FILENAME),
				JSON.stringify({
					pi_version: "1.9.0",
					upstream_index_sha256: COMPANION_MANIFEST.testedUpstreamIndexSha256,
					patch_sha256: COMPANION_MANIFEST.patchSha256,
					companion_sha256: COMPANION_MANIFEST.companionSha256,
				}),
			);
			const legDrift = inspectCompanionDrift({
				agentDir: legDir,
				repoDir: root,
				piPackageDir: unpatchablePi,
			});
			assert.equal(legDrift.subagent.status, "customized");
			assert.ok(legDrift.subagent.installedModifiedFiles.includes("agents.ts"));
			const legSync = runSync({
				agentDir: legDir,
				repoDir: root,
				piPackageDir: unpatchablePi,
				skipAgents: true,
				skipModels: true,
				apply: true,
			});
			assert.equal(legSync.subagent.action, "skip-customized");
			assert.match(fs.readFileSync(path.join(legSub, "agents.ts"), "utf8"), /hand-edited legacy/);
		} finally {
			fs.rmSync(tmp, { recursive: true, force: true });
		}
	});

	it("backs up and removes retired official coding subagents safely while guarding custom, symlink, and backup-error cases", () => {
		const tmp = makeTempDir();
		const root = fileURLToPath(new URL("..", import.meta.url));
		try {
			// 1. Retired-only installation is detected, produces backup-and-remove toast, and cleans up cleanly
			const retiredOnly = path.join(tmp, "retired-only");
			fs.mkdirSync(path.join(retiredOnly, "agents"), { recursive: true });
			fs.writeFileSync(path.join(retiredOnly, "agents", "fable.md"), RETIRED_FABLE_MD);
			const retiredDrift = inspectCompanionDrift({ agentDir: retiredOnly, repoDir: root, piPackageDir: "" });
			assert.equal(retiredDrift.detected, true);
			assert.equal(retiredDrift.hasAutoSyncableDrift, true);
			assert.equal(retiredDrift.retiredAgents["fable.md"].status, "retired-official");
			const retiredToast = checkStartupCompanionDrift(retiredOnly, { repoDir: root, piPackageDir: "" });
			assert.ok(retiredToast);
			assert.match(retiredToast, /agents\/fable\.md/);
			assert.match(retiredToast, /to back up and remove retired agent\(s\)/);

			// --skip-agents leaves retired official file untouched
			const skipped = runSync({
				agentDir: retiredOnly,
				repoDir: root,
				skipSubagent: true,
				skipAgents: true,
				skipModels: true,
				apply: true,
			});
			assert.equal(skipped.agents.action, "skipped-by-flag");
			assert.equal(fs.existsSync(path.join(retiredOnly, "agents", "fable.md")), true);

			// --upgrade-only --apply backs up and removes retired fable.md; subsequent drift check is clean
			const removed = runSync({
				agentDir: retiredOnly,
				repoDir: root,
				skipSubagent: true,
				skipModels: true,
				upgradeOnly: true,
				apply: true,
			});
			assert.equal(removed.ok, true);
			assert.equal(removed.agents.retired["fable.md"].action, "remove-retired");
			assert.equal(removed.agents.retired["fable.md"].applied, true);
			assert.equal(fs.existsSync(path.join(retiredOnly, "agents", "fable.md")), false);
			assert.equal(
				sha256FileNormalized(removed.agents.retired["fable.md"].backupPath),
				COMPANION_MANIFEST.retiredAgents["fable.md"].sha256s[0],
			);
			const afterRemoval = inspectCompanionDrift({ agentDir: retiredOnly, repoDir: root, piPackageDir: "" });
			assert.equal(afterRemoval.detected, false);
			assert.deepEqual(afterRemoval.actionableIssues, []);

			// 2. --include-mythos installs models.json entry ONLY and never creates mythos.md or fable.md
			const freshMythos = path.join(tmp, "fresh-mythos");
			const freshRes = runSync({
				agentDir: freshMythos,
				repoDir: root,
				skipSubagent: true,
				includeMythos: true,
				apply: true,
			});
			assert.equal(freshRes.ok, true);
			assert.equal(fs.existsSync(path.join(freshMythos, "agents", "codex.md")), true);
			assert.equal(fs.existsSync(path.join(freshMythos, "agents", "fable.md")), false);
			assert.equal(fs.existsSync(path.join(freshMythos, "agents", "mythos.md")), false);
			const freshModels = JSON.parse(fs.readFileSync(path.join(freshMythos, "models.json"), "utf8"));
			assert.ok(freshModels.providers.anthropic.models.some((m: any) => m.id === "claude-mythos-5-2"));

			// 3. State-only hash tamper must NEVER authorize deleting a customized retired agent
			const tamperDir = path.join(tmp, "state-tamper");
			fs.mkdirSync(path.join(tamperDir, "agents"), { recursive: true });
			const customBody = "---\nname: fable\n---\nuser custom prompt\n";
			fs.writeFileSync(path.join(tamperDir, "agents", "fable.md"), customBody);
			fs.writeFileSync(
				path.join(tamperDir, SETUP_STATE_FILENAME),
				JSON.stringify({ version: 1, agent_templates: { "fable.md": sha256Text(customBody) }, model_entries: {} }),
			);
			const tamperRes = runSync({
				agentDir: tamperDir,
				repoDir: root,
				skipSubagent: true,
				skipModels: true,
				upgradeOnly: true,
				apply: true,
			});
			assert.equal(tamperRes.ok, true);
			assert.equal(tamperRes.agents.retired["fable.md"].action, "skip-customized");
			assert.equal(fs.readFileSync(path.join(tamperDir, "agents", "fable.md"), "utf8"), customBody);

			// 4. Symlinked agents/ parent directory prevents unlinking retired agents inside it
			const parentSymDir = path.join(tmp, "parent-sym");
			const realAgentsDir = path.join(tmp, "real-agents");
			fs.mkdirSync(parentSymDir, { recursive: true });
			fs.mkdirSync(realAgentsDir, { recursive: true });
			fs.writeFileSync(path.join(realAgentsDir, "fable.md"), RETIRED_FABLE_MD);
			fs.symlinkSync(realAgentsDir, path.join(parentSymDir, "agents"));
			const parentSymRes = runSync({
				agentDir: parentSymDir,
				repoDir: root,
				skipSubagent: true,
				skipModels: true,
				upgradeOnly: true,
				apply: true,
			});
			assert.equal(parentSymRes.agents.retired["fable.md"].action, "skip-symlink");
			assert.equal(parentSymRes.agents.retired["fable.md"].parentSymlink, true);
			assert.equal(fs.existsSync(path.join(realAgentsDir, "fable.md")), true);

			// 5. Backup failure aborts deletion and preserves the original retired file
			const backupErrDir = path.join(tmp, "backup-err");
			fs.mkdirSync(path.join(backupErrDir, "agents"), { recursive: true });
			fs.writeFileSync(path.join(backupErrDir, "agents", "fable.md"), RETIRED_FABLE_MD);
			// Blocking regular file where backups/ directory must be created
			fs.writeFileSync(path.join(backupErrDir, "backups"), "not a directory\n");
			const backupErrRes = runSync({
				agentDir: backupErrDir,
				repoDir: root,
				skipSubagent: true,
				skipModels: true,
				upgradeOnly: true,
				apply: true,
			});
			assert.equal(backupErrRes.ok, false);
			assert.equal(backupErrRes.agents.retired["fable.md"].action, "error-remove-retired");
			assert.equal(fs.existsSync(path.join(backupErrDir, "agents", "fable.md")), true);
			assert.equal(fs.readFileSync(path.join(backupErrDir, "agents", "fable.md"), "utf8"), RETIRED_FABLE_MD);
			assert.deepEqual(
				fs.readdirSync(path.join(backupErrDir, "agents")).filter((f) => f.startsWith(".tmp-ping-expert-retire-")),
				[],
			);

			// 6. Leftover orphaned .tmp-ping-expert-retire-*.part files emit an explicit warning
			const orphanDir = path.join(tmp, "orphan-stage");
			fs.mkdirSync(path.join(orphanDir, "agents"), { recursive: true });
			fs.writeFileSync(path.join(orphanDir, "agents", ".tmp-ping-expert-retire-123-deadbeef.part"), RETIRED_FABLE_MD);
			const orphanRes = runSync({
				agentDir: orphanDir,
				repoDir: root,
				skipSubagent: true,
				skipModels: true,
				upgradeOnly: true,
				apply: false,
			});
			assert.equal(orphanRes.ok, true);
			assert.ok(orphanRes.warnings.some((w) => w.includes(".tmp-ping-expert-retire-123-deadbeef.part")));
		} finally {
			fs.rmSync(tmp, { recursive: true, force: true });
		}
	});
});
