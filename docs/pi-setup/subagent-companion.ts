// managed-by: ping-expert SETUP_PI.md
/**
 * Companion helpers for Pi's bundled `examples/extensions/subagent/` extension:
 * - Re-enables `@gotgenes/pi-anthropic-auth` inside Anthropic subagents even when `--no-extensions` is set.
 * - Re-enables `@dietrichgebert/ponytail` (extension entry only, without pulling in skills) exclusively in Astra subagents.
 * - Injects a `<pi_subagents>` system-prompt section when the `subagent` tool is active.
 */

import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

const ASK_EXPERT_TOOL = "mcp__ping_expert__ask_expert";

export interface AgentSummary {
	name: string;
	source: "user" | "project";
	description: string;
}

export interface SubagentPromptAPI {
	on(event: "before_agent_start", handler: (event: any, ctx: { cwd: string }) => void): void;
	getActiveTools(): string[];
}

export function resolveAgentDir(processEnv: NodeJS.ProcessEnv = process.env): string {
	const configured = processEnv.PI_CODING_AGENT_DIR?.trim();
	if (!configured) return path.join(os.homedir(), ".pi", "agent");
	const expanded =
		configured === "~"
			? os.homedir()
			: configured.startsWith("~/") || configured.startsWith("~\\")
				? path.join(os.homedir(), configured.slice(2))
				: configured;
	return path.resolve(expanded);
}

export function isAnthropicModel(model?: string): boolean {
	if (!model) return false;
	const lower = model.trim().toLowerCase();
	if (lower.includes("/")) return lower.startsWith("anthropic/");
	return /^(?:claude-|fable|mythos|opus|sonnet|haiku)/.test(lower);
}

export function isAstraModel(model?: string): boolean {
	if (!model) return false;
	const lower = model.trim().toLowerCase();
	const withoutProvider = lower.includes("/") ? lower.slice(lower.indexOf("/") + 1) : lower;
	const modelId = withoutProvider.split(":")[0];
	return /(?:^|-)astra(?:$|-)/.test(modelId);
}

/**
 * Resolve explicit `pi.extensions` entry files from an installed package's `package.json`.
 * Passing entry files to `-e` (instead of the package directory) loads only extensions and
 * does not re-import package skills when `--no-skills` is active.
 */
export function resolvePackageExtensionEntries(pkgDir: string): string[] {
	const pkgJsonPath = path.join(pkgDir, "package.json");
	try {
		const parsed = JSON.parse(fs.readFileSync(pkgJsonPath, "utf-8")) as {
			pi?: { extensions?: unknown };
		};
		const declared = Array.isArray(parsed.pi?.extensions) ? parsed.pi.extensions : [];
		const entries = declared
			.filter((entry): entry is string => typeof entry === "string")
			.map((entry) => path.resolve(pkgDir, entry))
			.filter((entryPath) => fs.existsSync(entryPath));
		if (entries.length > 0) return entries;
	} catch {
		// Fall through to package directory if manifest cannot be read.
	}
	return fs.existsSync(pkgDir) ? [pkgDir] : [];
}

export function resolveChildExtensions(
	model?: string,
	options: { agentDir?: string; processEnv?: NodeJS.ProcessEnv } = {},
): { args: string[]; env?: NodeJS.ProcessEnv } {
	const processEnv = options.processEnv ?? process.env;
	const agentDir = options.agentDir ?? resolveAgentDir(processEnv);
	const npmDir = path.join(agentDir, "npm", "node_modules");
	const args: string[] = [];
	let env: NodeJS.ProcessEnv | undefined;

	// Anthropic OAuth needs pi-anthropic-auth's billing header even when other extensions are disabled.
	const anthropicAuthPkg = path.join(npmDir, "@gotgenes", "pi-anthropic-auth");
	if (isAnthropicModel(model)) {
		for (const entry of resolvePackageExtensionEntries(anthropicAuthPkg)) {
			args.push("-e", entry);
		}
	}

	// Only load ponytail's extension entry in Astra workers so updates follow the installed package without pulling in skills.
	const ponytailPkg = path.join(npmDir, "@dietrichgebert", "ponytail");
	if (isAstraModel(model)) {
		const entries = resolvePackageExtensionEntries(ponytailPkg);
		if (entries.length > 0) {
			for (const entry of entries) {
				args.push("-e", entry);
			}
			env = {
				...processEnv,
				PONYTAIL_DEFAULT_MODE: "full",
				PONYTAIL_QUIET_STARTUP: "1",
				PONYTAIL_HIDE_STATUS: "1",
			};
		}
	}

	return { args, env };
}

export function registerSubagentPromptSection(
	pi: SubagentPromptAPI,
	discoverAgents: (cwd: string, scope: "user") => { agents: AgentSummary[] },
	formatAgentList: (agents: AgentSummary[], maxItems: number) => { text: string; remaining: number },
): void {
	pi.on("before_agent_start", (event, ctx) => {
		const sections = event.systemPromptOptions?.sections;
		if (!sections) return;
		const activeTools = pi.getActiveTools();
		if (!activeTools.includes("subagent")) {
			delete sections.pi_subagents;
			return;
		}
		const { agents } = discoverAgents(ctx.cwd, "user");
		if (agents.length === 0) {
			delete sections.pi_subagents;
			return;
		}
		const { text, remaining } = formatAgentList(agents, 10);
		const suffix = remaining > 0 ? ` (+${remaining} more)` : "";
		const lines = [
			"Local Pi subagents (`subagent` tool):",
			`- Available user agents: ${text}${suffix}.`,
			"- Delegate independent coding tasks with single, parallel (`tasks`), or sequential (`chain`) mode; give parallel workers separate files (or separate worktrees if building/testing), and inspect diffs/tests yourself before reporting done.",
		];
		if (activeTools.includes(ASK_EXPERT_TOOL) || Boolean(sections.ping_expert)) {
			lines.push(
				"- When pinging the advisor about parallel subagent work, inspect the combined diff and ping once on the combined result rather than once per subagent.",
			);
		}
		sections.pi_subagents = lines.join("\n");
	});
}
