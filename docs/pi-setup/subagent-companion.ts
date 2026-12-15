// managed-by: ping-expert SETUP_PI.md
/**
 * Companion helpers for Pi's bundled `examples/extensions/subagent/` extension:
 * - Re-enables `@gotgenes/pi-anthropic-auth` inside Anthropic subagents even when `--no-extensions` is set.
 * - Re-enables `pi-openai-long-context` (872k window) and `pi-openai-codex-compat` (Fast, native remote compaction,
 *   Codex patch/command tools; Pi >= 1.10.0) in OpenAI Codex subagents, expanding `--tools` for Codex replacements
 *   while keeping read-only subagents read-only and image generation off.
 * - Re-enables `@dietrichgebert/ponytail` (extension entry only, without pulling in skills) exclusively in Astra subagents.
 * - Injects a `<pi_subagents>` system-prompt section when the `subagent` tool is active.
 */

import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

const ASK_EXPERT_TOOL = "mcp__ping_expert__ask_expert";
const CODEX_APPLY_PATCH_TOOL = "apply_patch";
const CODEX_COMMAND_TOOLS = ["exec_command", "write_stdin", "shell_command"] as const;

export const CODEX_COMPAT_MIN_PI_VERSION = "1.10.0";

export interface AgentSummary {
	name: string;
	source: "user" | "project";
	description: string;
}

export interface SubagentPromptAPI {
	on(event: "before_agent_start", handler: (event: any, ctx: { cwd: string }) => void): void;
	getActiveTools(): string[];
}

export interface ResolveChildExtensionsOptions {
	agentDir?: string;
	processEnv?: NodeJS.ProcessEnv;
	piVersion?: string;
	tools?: readonly string[];
}

export interface ResolvedChildExtensions {
	args: string[];
	env?: NodeJS.ProcessEnv;
	tools?: string[];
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

function parseSemver(version?: string): { major: number; minor: number; patch: number; prerelease: boolean } | null {
	if (!version) return null;
	const match = /^\s*v?(\d+)\.(\d+)\.(\d+)(-[^\s+]+)?(?:\+[^\s]+)?\s*$/.exec(version);
	if (!match) return null;
	return {
		major: Number(match[1]),
		minor: Number(match[2]),
		patch: Number(match[3]),
		prerelease: Boolean(match[4]),
	};
}

export function isPiVersionAtLeast(version: string | undefined, minVersion: string): boolean {
	const actual = parseSemver(version);
	const minimum = parseSemver(minVersion);
	if (!actual || !minimum) return false;
	if (actual.major !== minimum.major) return actual.major > minimum.major;
	if (actual.minor !== minimum.minor) return actual.minor > minimum.minor;
	if (actual.patch !== minimum.patch) return actual.patch > minimum.patch;
	return !actual.prerelease || minimum.prerelease;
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
	const slashIdx = lower.indexOf("/");
	if (slashIdx !== -1) {
		const provider = lower.slice(0, slashIdx);
		if (provider !== "openai-codex" && provider !== "openai") return false;
	}
	const withoutProvider = slashIdx !== -1 ? lower.slice(slashIdx + 1) : lower;
	const modelId = withoutProvider.split(":")[0];
	return /(?:^|-)astra(?:$|-)/.test(modelId);
}

export function isOpenAICodexModel(model?: string): boolean {
	if (!model) return false;
	const lower = model.trim().toLowerCase();
	const slashIdx = lower.indexOf("/");
	if (slashIdx !== -1) {
		const provider = lower.slice(0, slashIdx);
		const rest = lower.slice(slashIdx + 1).trim();
		return provider === "openai-codex" && rest.length > 0;
	}
	return isAstraModel(lower);
}

/**
 * Expand a child agent's explicit `--tools` allowlist with the Codex replacement tools
 * corresponding to the built-in capabilities it already requested so Pi keeps them registered when
 * `pi-openai-codex-compat` swaps `edit`/`write` -> `apply_patch` and `bash` -> `exec_command`/`write_stdin`/`shell_command`.
 * Requires `write` (or explicit `apply_patch`) before allowing `apply_patch` because `apply_patch` can create
 * and delete files, so read-only and `edit`-only agents never gain broader write capability.
 */
export function expandCodexCompatTools(tools?: readonly string[]): string[] | undefined {
	if (!tools || tools.length === 0) return undefined;
	const expanded = [...tools];
	const seen = new Set(expanded);
	const hasWriteTool = seen.has("write");
	const hasBashTool = seen.has("bash");
	if (hasWriteTool && !seen.has(CODEX_APPLY_PATCH_TOOL)) {
		expanded.push(CODEX_APPLY_PATCH_TOOL);
		seen.add(CODEX_APPLY_PATCH_TOOL);
	}
	if (hasBashTool) {
		for (const toolName of CODEX_COMMAND_TOOLS) {
			if (!seen.has(toolName)) {
				expanded.push(toolName);
				seen.add(toolName);
			}
		}
	}
	return expanded;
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
	options: ResolveChildExtensionsOptions = {},
): ResolvedChildExtensions {
	const processEnv = options.processEnv ?? process.env;
	const agentDir = options.agentDir ?? resolveAgentDir(processEnv);
	const npmDir = path.join(agentDir, "npm", "node_modules");
	const args: string[] = [];
	const envOverrides: Record<string, string> = {};
	let tools: string[] | undefined;

	// Anthropic OAuth needs pi-anthropic-auth's billing header even when other extensions are disabled.
	const anthropicAuthPkg = path.join(npmDir, "@gotgenes", "pi-anthropic-auth");
	if (isAnthropicModel(model)) {
		for (const entry of resolvePackageExtensionEntries(anthropicAuthPkg)) {
			args.push("-e", entry);
		}
	}

	// Load pi-openai-long-context BEFORE pi-openai-codex-compat so the 872k window is raised
	// before Codex compaction hooks run. Skip pi-openai-codex-compat on Pi < 1.10.0 so older
	// Pi runtimes do not crash child processes.
	if (isOpenAICodexModel(model)) {
		const longContextPkg = path.join(npmDir, "pi-openai-long-context");
		for (const entry of resolvePackageExtensionEntries(longContextPkg)) {
			args.push("-e", entry);
		}

		// Fail closed when piVersion is missing or < 1.10.0 so older Pi runtimes never crash child processes.
		const supportsCodexCompat = isPiVersionAtLeast(options.piVersion, CODEX_COMPAT_MIN_PI_VERSION);
		if (supportsCodexCompat) {
			const codexCompatPkg = path.join(npmDir, "pi-openai-codex-compat");
			const compatEntries = resolvePackageExtensionEntries(codexCompatPkg);
			if (compatEntries.length > 0) {
				for (const entry of compatEntries) {
					args.push("-e", entry);
				}
				if (processEnv.PI_OPENAI_CODEX_COMPAT_IMAGE_GENERATION === undefined) {
					envOverrides.PI_OPENAI_CODEX_COMPAT_IMAGE_GENERATION = "false";
				}
				if (options.tools && options.tools.length > 0) {
					tools = expandCodexCompatTools(options.tools);
					if (!tools?.includes(CODEX_APPLY_PATCH_TOOL)) {
						// Always force apply_patch off when the agent's explicit tools list does not permit
						// full file creation/deletion (overrides any inherited PI_OPENAI_CODEX_COMPAT_APPLY_PATCH).
						envOverrides.PI_OPENAI_CODEX_COMPAT_APPLY_PATCH = "false";
					}
				}
			}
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
			envOverrides.PONYTAIL_DEFAULT_MODE = "full";
			envOverrides.PONYTAIL_QUIET_STARTUP = "1";
			envOverrides.PONYTAIL_HIDE_STATUS = "1";
		}
	}

	const env = Object.keys(envOverrides).length > 0 ? { ...processEnv, ...envOverrides } : undefined;
	return tools ? { args, env, tools } : { args, env };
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
