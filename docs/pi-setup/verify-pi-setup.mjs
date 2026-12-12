#!/usr/bin/env node
/**
 * Non-interactive load check for SETUP_PI.md Step 10.
 *
 * Loads Pi's DefaultResourceLoader and createAgentSession against an agent dir
 * (no LLM requests) and prints a JSON report verifying:
 * - extension loading has no errors (and flags subagent-specific errors for rollback)
 * - ping-expert registered its MCP server
 * - optional companion checks (no Ponytail extension/skills in main session,
 *   pi-anthropic-auth and local subagent loaded)
 * - models.json parses cleanly (built-in openai-codex models survive when
 *   gpt-6.3-astra is configured for the companion codex agent, and built-in
 *   claude-fable-5-2 survives when claude-mythos-5-2 is configured)
 *
 * Usage:
 *   node verify-pi-setup.mjs \
 *     --pi-package /path/to/@earendil-works/pi-coding-agent \
 *     [--agent-dir /path/to/.pi/agent] \
 *     [--expect-companion] \
 *     [--expect-mythos]
 */

import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { pathToFileURL } from "node:url";

function expandTilde(p) {
	if (p === "~") return os.homedir();
	if (p.startsWith("~/") || p.startsWith("~\\")) return path.join(os.homedir(), p.slice(2));
	return p;
}

function parseArgs(argv) {
	const opts = {
		agentDir: path.resolve(expandTilde(process.env.PI_CODING_AGENT_DIR || "~/.pi/agent")),
		piPackage: "",
		expectCompanion: false,
		expectMythos: false,
	};
	for (let i = 0; i < argv.length; i += 1) {
		const arg = argv[i];
		if (arg === "--agent-dir" && argv[i + 1]) {
			opts.agentDir = path.resolve(expandTilde(argv[++i]));
		} else if (arg === "--pi-package" && argv[i + 1]) {
			opts.piPackage = path.resolve(expandTilde(argv[++i]));
		} else if (arg === "--expect-companion") {
			opts.expectCompanion = true;
		} else if (arg === "--expect-mythos") {
			opts.expectMythos = true;
		}
	}
	return opts;
}

const opts = parseArgs(process.argv.slice(2));
if (!opts.piPackage || !fs.existsSync(path.join(opts.piPackage, "dist", "index.js"))) {
	console.error(
		JSON.stringify({
			ok: false,
			error: "Pass --pi-package pointing to @earendil-works/pi-coding-agent (with dist/index.js).",
		}),
	);
	process.exit(2);
}

process.env.PI_CODING_AGENT_DIR = opts.agentDir;

const piEntry = pathToFileURL(path.join(opts.piPackage, "dist", "index.js")).href;
const { DefaultResourceLoader, SettingsManager, createAgentSession, SessionManager } = await import(piEntry);

const cwd = process.cwd();
const settingsManager = SettingsManager.create(cwd, opts.agentDir);
const loader = new DefaultResourceLoader({
	cwd,
	agentDir: opts.agentDir,
	settingsManager,
});
await loader.reload();

const extRes = loader.getExtensions();
const skillsRes = loader.getSkills();
const loadedExtPaths = extRes.extensions.map((e) => e.path);
const loadedSkillNames = skillsRes.skills.map((s) => s.name);

const subagentErrors = extRes.errors.filter((e) =>
	String(e.path || "").replace(/\\/g, "/").includes("/extensions/subagent/"),
);
const failures = [];

if (extRes.errors.length > 0) {
	failures.push(`Extension load errors: ${JSON.stringify(extRes.errors)}`);
}
if (!extRes.runtime.mcpServers.get("ping-expert")) {
	failures.push("ping-expert MCP server was not registered by pi/extension.ts");
}

const ponytailExtLoaded = loadedExtPaths.some((p) => p.includes("@dietrichgebert/ponytail"));
const ponytailSkillsLoaded = loadedSkillNames.filter((n) => n === "ponytail" || n.startsWith("ponytail-"));
const subagentLoaded = loadedExtPaths.some((p) => p.replace(/\\/g, "/").endsWith("/extensions/subagent/index.ts"));
const anthropicAuthLoaded = loadedExtPaths.some((p) => p.includes("@gotgenes/pi-anthropic-auth"));

if (opts.expectCompanion) {
	if (ponytailExtLoaded) failures.push("Ponytail extension loaded in main session (should be filtered out)");
	if (ponytailSkillsLoaded.length > 0) {
		failures.push(`Ponytail skills loaded in main session: ${ponytailSkillsLoaded.join(", ")}`);
	}
	if (!anthropicAuthLoaded) failures.push("@gotgenes/pi-anthropic-auth did not load");
	if (!subagentLoaded) failures.push("extensions/subagent/index.ts did not load");
}

const { session } = await createAgentSession({
	cwd,
	agentDir: opts.agentDir,
	resourceLoader: loader,
	sessionManager: SessionManager.inMemory(),
	settingsManager,
});
await session.bindExtensions({ mode: "json" });
const beforeRes = await session.extensionRunner.emitBeforeAgentStart(
	{ prompt: "verify" },
	{ cwd, sections: {} },
);
const sections = beforeRes?.systemPromptOptions?.sections || {};
const modelsError = session.modelRuntime.getError();
const hasMythos = Boolean(session.modelRuntime.getModel("anthropic", "claude-mythos-5-2"));
const hasFable = Boolean(session.modelRuntime.getModel("anthropic", "claude-fable-5-2"));
const hasAstra63 = Boolean(session.modelRuntime.getModel("openai-codex", "gpt-6.3-astra"));
const hasOtherCodexModel = session.modelRuntime
	.getModels("openai-codex")
	.some((m) => m.id !== "gpt-6.3-astra");

if (modelsError) {
	failures.push(`models.json error: ${modelsError}`);
}
if (opts.expectCompanion) {
	if (!hasAstra63) failures.push("openai-codex/gpt-6.3-astra not found in ModelRuntime");
	if (!hasOtherCodexModel) failures.push("built-in openai-codex models missing after models.json merge");
}
if (opts.expectMythos) {
	if (!hasMythos) failures.push("anthropic/claude-mythos-5-2 not found in ModelRuntime");
	if (!hasFable) failures.push("built-in anthropic/claude-fable-5-2 missing after models.json merge");
}
if (opts.expectCompanion && sections.ponytail) {
	failures.push("sections.ponytail unexpectedly present in main session");
}

await session.dispose();

const report = {
	ok: failures.length === 0,
	agentDir: opts.agentDir,
	extensionErrors: extRes.errors,
	subagentErrors,
	pingExpertRegistered: Boolean(extRes.runtime.mcpServers.get("ping-expert")),
	anthropicAuthLoaded,
	subagentLoaded,
	ponytailExtLoaded,
	ponytailSkillsLoaded,
	sectionKeys: Object.keys(sections),
	modelsError: modelsError ?? null,
	hasFable,
	hasMythos,
	hasAstra63,
	hasOtherCodexModel,
	failures,
};

console.log(JSON.stringify(report, null, 2));
process.exit(report.ok ? 0 : 1);
