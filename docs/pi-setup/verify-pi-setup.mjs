#!/usr/bin/env node
/**
 * Non-interactive load check for SETUP_PI.md Step 10.
 *
 * Loads Pi's DefaultResourceLoader and createAgentSession against an agent dir
 * (no LLM requests) and prints a JSON report verifying:
 * - extension loading has no errors (and flags subagent-specific errors for rollback)
 * - ping-expert registered its MCP server
 * - optional companion checks (no Ponytail extension/skills in main session,
 *   pi-anthropic-auth and local subagent loaded, plus optional pi-openai-long-context
 *   and pi-openai-codex-compat load/order/config checks)
 * - models.json parses cleanly (built-in openai-codex models survive when
 *   gpt-6.3-astra is configured for the companion codex agent, and built-in
 *   claude-fable-5-2 survives when claude-mythos-5-2 is configured)
 * - companion drift checks (extensions/subagent patch/companion/upstream files,
 *   agents/*.md template staleness, customizations, and frontmatter model
 *   resolution in ModelRuntime, plus models.json template drift)
 *
 * Usage:
 *   node verify-pi-setup.mjs \
 *     --pi-package /path/to/@earendil-works/pi-coding-agent \
 *     [--agent-dir /path/to/.pi/agent] \
 *     [--repo-dir /path/to/ping-expert] \
 *     [--expect-companion] \
 *     [--expect-codex-compat] \
 *     [--expect-mythos]
 */

import * as fs from "node:fs";
import * as path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { defaultRepoDir, expandTilde, inspectCompanionDrift } from "../../pi/companion-drift.mjs";

export function parseArgs(argv) {
	const opts = {
		agentDir: path.resolve(expandTilde(process.env.PI_CODING_AGENT_DIR || "~/.pi/agent")),
		piPackage: "",
		repoDir: defaultRepoDir(),
		expectCompanion: false,
		expectCodexCompat: false,
		expectMythos: false,
	};
	const valueFlags = new Set(["--agent-dir", "--pi-package", "--repo-dir"]);
	const boolFlags = new Set(["--expect-companion", "--expect-codex-compat", "--expect-mythos"]);

	for (let i = 0; i < argv.length; i += 1) {
		const rawArg = argv[i];
		let flag = rawArg;
		let inlineValue;
		const eqIdx = rawArg.indexOf("=");
		if (rawArg.startsWith("--") && eqIdx !== -1) {
			flag = rawArg.slice(0, eqIdx);
			inlineValue = rawArg.slice(eqIdx + 1);
		}
		if (valueFlags.has(flag)) {
			let value;
			if (inlineValue !== undefined) {
				value = inlineValue;
			} else {
				if (i + 1 >= argv.length) {
					return { ok: false, error: `Missing value for ${flag}` };
				}
				const next = argv[i + 1];
				if (next.startsWith("-")) {
					return { ok: false, error: `Missing value for ${flag} (got flag ${next})` };
				}
				value = next;
				i += 1;
			}
			if (flag === "--agent-dir") {
				if (!value.trim()) return { ok: false, error: "--agent-dir must not be empty" };
				opts.agentDir = path.resolve(expandTilde(value));
			} else if (flag === "--repo-dir") {
				if (!value.trim()) return { ok: false, error: "--repo-dir must not be empty" };
				opts.repoDir = path.resolve(expandTilde(value));
			} else if (flag === "--pi-package") {
				opts.piPackage = value.trim() ? path.resolve(expandTilde(value)) : "";
			}
		} else if (boolFlags.has(flag)) {
			if (inlineValue !== undefined) {
				return { ok: false, error: `Flag ${flag} does not accept a value` };
			}
			if (flag === "--expect-companion") opts.expectCompanion = true;
			else if (flag === "--expect-codex-compat") opts.expectCodexCompat = true;
			else if (flag === "--expect-mythos") opts.expectMythos = true;
		} else {
			return { ok: false, error: `Unknown argument: ${rawArg}` };
		}
	}
	return { ok: true, opts };
}

export function resolveModelInRuntime(modelRuntime, parsedSpec) {
	if (!parsedSpec || !parsedSpec.valid) {
		return { resolved: false, matchedModel: null };
	}
	if (parsedSpec.provider) {
		const exact = modelRuntime.getModel(parsedSpec.provider, parsedSpec.exactId);
		if (exact) {
			return { resolved: true, matchedModel: `${parsedSpec.provider}/${exact.id}` };
		}
		if (parsedSpec.strippedId && parsedSpec.strippedId !== parsedSpec.exactId) {
			const stripped = modelRuntime.getModel(parsedSpec.provider, parsedSpec.strippedId);
			if (stripped) {
				return { resolved: true, matchedModel: `${parsedSpec.provider}/${stripped.id}` };
			}
		}
		return { resolved: false, matchedModel: null };
	}
	let allModels = [];
	try {
		const raw = typeof modelRuntime.getModels === "function" ? modelRuntime.getModels() : [];
		if (Array.isArray(raw)) allModels = raw;
	} catch {
		return { resolved: false, matchedModel: null };
	}
	const match = allModels.find(
		(m) => m && (m.id === parsedSpec.exactId || (parsedSpec.strippedId && m.id === parsedSpec.strippedId)),
	);
	if (match) {
		return { resolved: true, matchedModel: match.provider ? `${match.provider}/${match.id}` : match.id };
	}
	return { resolved: false, matchedModel: null };
}

export function evaluateCompanionDriftChecks({ companionDrift, modelRuntime, expectCompanion, expectMythos }) {
	const failures = [];
	const warnings = [];
	const agentModels = {};
	const relevant = Boolean(expectCompanion || companionDrift.detected);

	// 1. Managed extensions/subagent drift checks
	const sub = companionDrift.subagent;
	if (sub.status === "drifted") {
		const msg = `extensions/subagent drifted (${sub.reasons.join("; ")}); run docs/pi-setup/sync-pi-setup.mjs --upgrade-only --apply`;
		if (expectCompanion) failures.push(msg);
		else warnings.push(msg);
	} else if (sub.status === "invalid-marker") {
		const msg = `extensions/subagent has an invalid .managed-by-ping-expert-setup marker (${sub.markerError}); inspect or move extensions/subagent manually`;
		if (expectCompanion) failures.push(msg);
		else warnings.push(msg);
	} else if (sub.status === "customized") {
		warnings.push(`extensions/subagent has local edits (${sub.reasons.join("; ")})`);
	} else if (expectCompanion && (sub.status === "symlink" || sub.status === "unmanaged")) {
		warnings.push(`extensions/subagent is ${sub.status} (not managed by ping-expert)`);
	}
	if (sub.untestedBase && (expectCompanion || sub.managed)) {
		warnings.push("extensions/subagent was patched against an untested Pi upstream base");
	}
	if (expectCompanion && sub.managed && sub.upstreamUnknown) {
		warnings.push("could not verify Pi upstream subagent files");
	}

	// 2. Active agent templates & frontmatter model resolution
	for (const agent of Object.values(companionDrift.agents)) {
		const isRequired = Boolean(expectCompanion && agent.required);
		const shouldCheckPresent = Boolean(agent.exists && relevant);

		let modelCheck = null;
		if (agent.exists && !agent.brokenSymlink && agent.frontmatterValid && agent.parsedModel) {
			modelCheck = resolveModelInRuntime(modelRuntime, agent.parsedModel);
		}
		agentModels[agent.file] = {
			status: agent.status,
			isSymlink: Boolean(agent.isSymlink),
			brokenSymlink: Boolean(agent.brokenSymlink),
			modelSpec: agent.modelSpec,
			templateModel: agent.templateModel,
			deprecatedModel: agent.deprecatedModel,
			frontmatterValid: agent.frontmatterValid,
			resolvedInRuntime: modelCheck ? modelCheck.resolved : null,
			matchedModel: modelCheck ? modelCheck.matchedModel : null,
		};

		if (!agent.exists) {
			if (isRequired) {
				failures.push(`agents/${agent.file} is missing; run docs/pi-setup/sync-pi-setup.mjs --apply`);
			}
			continue;
		}
		if (agent.brokenSymlink) {
			const msg = `agents/${agent.file} is a broken symlink`;
			if (isRequired) failures.push(msg);
			else if (shouldCheckPresent) warnings.push(msg);
			continue;
		}
		if (agent.status === "unreadable" || !agent.frontmatterValid) {
			const msg = `agents/${agent.file} has invalid frontmatter (${agent.frontmatterError || "unreadable"})`;
			if (isRequired) failures.push(msg);
			else if (shouldCheckPresent) warnings.push(msg);
			continue;
		}

		if (agent.status === "stale-official") {
			const detail =
				agent.modelSpec && agent.modelSpec !== agent.templateModel
					? ` (${agent.modelSpec} -> ${agent.templateModel})`
					: "";
			const msg = `agents/${agent.file} is on an outdated official template${detail}; run docs/pi-setup/sync-pi-setup.mjs --upgrade-only --apply`;
			if (isRequired) failures.push(msg);
			else if (shouldCheckPresent) warnings.push(msg);
		} else if (agent.status === "symlink") {
			if (agent.deprecatedModel) {
				warnings.push(
					`agents/${agent.file} is a symlink and still uses deprecated model ${agent.deprecatedModel} (template uses ${agent.templateModel})`,
				);
			} else if (shouldCheckPresent) {
				warnings.push(`agents/${agent.file} is a symlink (not managed in place by ping-expert)`);
			}
		} else if (agent.status === "customized") {
			if (agent.deprecatedModel) {
				warnings.push(
					`agents/${agent.file} is customized and still uses deprecated model ${agent.deprecatedModel} (template uses ${agent.templateModel})`,
				);
			} else if (agent.modelDiffersFromTemplate) {
				warnings.push(
					`agents/${agent.file} is customized (uses ${agent.modelSpec}; template uses ${agent.templateModel})`,
				);
			} else if (shouldCheckPresent) {
				warnings.push(`agents/${agent.file} is customized (differs from official template)`);
			}
		}

		if (agent.modelSpec && modelCheck && !modelCheck.resolved) {
			if (isRequired && agent.parsedModel?.provider) {
				failures.push(
					`agents/${agent.file} configures model ${agent.modelSpec} which does not resolve in ModelRuntime (template uses ${agent.templateModel})`,
				);
			} else if (isRequired && !agent.parsedModel?.provider) {
				warnings.push(
					`agents/${agent.file} configures model ${agent.modelSpec} without a provider prefix and could not be matched in ModelRuntime`,
				);
			} else if (shouldCheckPresent) {
				warnings.push(
					`agents/${agent.file} configures model ${agent.modelSpec} which does not resolve in ModelRuntime`,
				);
			}
		} else if (
			!agent.modelSpec &&
			(agent.status === "customized" || agent.status === "symlink") &&
			shouldCheckPresent
		) {
			warnings.push(`agents/${agent.file} omits frontmatter model (inherits parent dispatch defaults)`);
		}
	}

	// 2b. Retired official coding subagents (fable.md, mythos.md)
	for (const retired of Object.values(companionDrift.retiredAgents || {})) {
		if (!retired.exists) continue;
		if (retired.status === "retired-official") {
			const msg = `agents/${retired.file} is a retired official coding subagent; run docs/pi-setup/sync-pi-setup.mjs --upgrade-only --apply to back up and remove it`;
			if (expectCompanion) failures.push(msg);
			else if (relevant) warnings.push(msg);
		} else if (retired.status === "symlink") {
			if (retired.brokenSymlink && relevant) {
				warnings.push(`agents/${retired.file} is a broken symlink (retired coding subagent); remove manually if unwanted`);
			} else if (relevant) {
				warnings.push(`agents/${retired.file} is behind a symlink (retired coding subagent); remove manually if unwanted`);
			}
		} else if (retired.status === "customized") {
			if (relevant) {
				warnings.push(`agents/${retired.file} is a customized copy of a retired coding subagent; remove manually if you only want Astra (codex)`);
			}
		} else if (retired.status === "unreadable") {
			const msg = `agents/${retired.file} could not be read (${retired.error || "unreadable"})`;
			if (expectCompanion) failures.push(msg);
			else if (relevant) warnings.push(msg);
		}
	}

	// 3. models.json official template drift checks
	if (companionDrift.models.brokenSymlink) {
		const msg = "models.json is a broken symlink";
		if (expectCompanion) failures.push(msg);
		else if (relevant) warnings.push(msg);
	} else {
		if (companionDrift.models.isSymlink && relevant) {
			warnings.push("models.json is a symlink (not modified in place by sync-pi-setup.mjs)");
		}
		for (const entry of Object.values(companionDrift.models.entries)) {
			const isRequired = Boolean(
				expectCompanion &&
					(entry.required || (entry.key === "anthropic/claude-mythos-5-2" && expectMythos)),
			);
			if (entry.status === "stale-official") {
				const msg = `models.json entry ${entry.key} is an outdated official template; run docs/pi-setup/sync-pi-setup.mjs --upgrade-only --apply`;
				if (isRequired && !companionDrift.models.isSymlink) failures.push(msg);
				else if (relevant) warnings.push(msg);
			} else if (entry.status === "customized" && relevant) {
				warnings.push(`models.json entry ${entry.key} is customized (differs from official template)`);
			}
		}
	}

	return { failures, warnings, agentModels };
}

function isPlainObject(value) {
	return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

function parseSemverLoose(version) {
	if (typeof version !== "string") return null;
	const match = /^\s*v?(\d+)\.(\d+)\.(\d+)(-[^\s+]+)?(?:\+[^\s]+)?\s*$/.exec(version);
	if (!match) return null;
	return {
		major: Number(match[1]),
		minor: Number(match[2]),
		patch: Number(match[3]),
		prerelease: Boolean(match[4]),
	};
}

function isVersionBelow(version, target) {
	const actual = parseSemverLoose(version);
	const minimum = parseSemverLoose(target);
	if (!actual || !minimum) return false;
	if (actual.major !== minimum.major) return actual.major < minimum.major;
	if (actual.minor !== minimum.minor) return actual.minor < minimum.minor;
	if (actual.patch !== minimum.patch) return actual.patch < minimum.patch;
	return actual.prerelease && !minimum.prerelease;
}

function readJsonObjectFile(filePath) {
	try {
		const raw = fs.readFileSync(filePath, "utf8").replace(/^\uFEFF/, "");
		const parsed = JSON.parse(raw);
		if (!isPlainObject(parsed)) {
			return { path: filePath, exists: true, parseError: "root value must be a JSON object", value: null };
		}
		return { path: filePath, exists: true, parseError: null, value: parsed };
	} catch (error) {
		if (error && error.code === "ENOENT") {
			return { path: filePath, exists: false, parseError: null, value: null };
		}
		return {
			path: filePath,
			exists: true,
			parseError: error instanceof Error ? error.message : String(error),
			value: null,
		};
	}
}

export function inspectCodexCompanionConfigs(agentDir, { compactionEnabled = null } = {}) {
	const longContextRes = readJsonObjectFile(path.join(agentDir, "openai-long-context.json"));
	const codexCompatRes = readJsonObjectFile(path.join(agentDir, "openai-codex-compat.json"));
	const speedByModel = isPlainObject(codexCompatRes.value?.speedByModel) ? codexCompatRes.value.speedByModel : null;

	return {
		longContext: {
			path: longContextRes.path,
			exists: longContextRes.exists,
			parseError: longContextRes.parseError,
			autoEnable: longContextRes.value?.autoEnable ?? null,
		},
		codexCompat: {
			path: codexCompatRes.path,
			exists: codexCompatRes.exists,
			parseError: codexCompatRes.parseError,
			speed: typeof codexCompatRes.value?.speed === "string" ? codexCompatRes.value.speed : null,
			speedByModel,
			autoCompactAtPercent:
				typeof codexCompatRes.value?.autoCompactAtPercent === "number"
					? codexCompatRes.value.autoCompactAtPercent
					: null,
		},
		compactionEnabled: typeof compactionEnabled === "boolean" ? compactionEnabled : null,
	};
}

export function evaluateCodexCompanionChecks({
	loadedExtPaths = [],
	codexCompanionConfigs,
	piVersion = null,
	expectCompanion = false,
	expectCodexCompat = false,
	resolvedCodexChild = null,
	resolvedCodexChildError = null,
	installedSubagentHasToolsWiring = null,
}) {
	const normalizedPaths = loadedExtPaths.map((p) => String(p || "").replace(/\\/g, "/"));
	const longContextIdx = normalizedPaths.findIndex((p) => /(?:^|\/)pi-openai-long-context(?:\/|$)/.test(p));
	const codexCompatIdx = normalizedPaths.findIndex((p) => /(?:^|\/)pi-openai-codex-compat(?:\/|$)/.test(p));
	const longContextLoaded = longContextIdx !== -1;
	const codexCompatLoaded = codexCompatIdx !== -1;
	const codexExtensionOrderOk = !(longContextLoaded && codexCompatLoaded) || longContextIdx < codexCompatIdx;
	const strictPartB = Boolean(expectCompanion || expectCodexCompat);

	const failures = [];
	const warnings = [];
	const reportIssue = (msg) => {
		if (strictPartB) failures.push(msg);
		else warnings.push(msg);
	};

	if (!codexExtensionOrderOk) {
		reportIssue(
			"pi-openai-long-context must appear before pi-openai-codex-compat in settings.json packages so long context initializes before Codex compaction hooks",
		);
	}

	if (codexCompanionConfigs?.longContext?.parseError) {
		reportIssue(`openai-long-context.json is invalid: ${codexCompanionConfigs.longContext.parseError}`);
	}
	if (codexCompanionConfigs?.codexCompat?.parseError) {
		reportIssue(`openai-codex-compat.json is invalid: ${codexCompanionConfigs.codexCompat.parseError}`);
	}

	if (expectCodexCompat) {
		if (isVersionBelow(piVersion, "1.10.0")) {
			failures.push(`pi-openai-codex-compat requires Pi 1.10.0+ (detected Pi ${piVersion})`);
		}
		if (!longContextLoaded) failures.push("pi-openai-long-context did not load");
		if (!codexCompatLoaded) failures.push("pi-openai-codex-compat did not load");

		if (resolvedCodexChild) {
			const childNormalized = (resolvedCodexChild.args || [])
				.filter((arg) => arg !== "-e")
				.map((arg) => String(arg || "").replace(/\\/g, "/"));
			const childLongCtxIdx = childNormalized.findIndex((p) => /(?:^|\/)pi-openai-long-context(?:\/|$)/.test(p));
			const childCompatIdx = childNormalized.findIndex((p) => /(?:^|\/)pi-openai-codex-compat(?:\/|$)/.test(p));
			if (childLongCtxIdx === -1) {
				failures.push("installed subagent-companion.ts did not resolve pi-openai-long-context for openai-codex/gpt-6.3-astra");
			}
			if (childCompatIdx === -1) {
				failures.push("installed subagent-companion.ts did not resolve pi-openai-codex-compat for openai-codex/gpt-6.3-astra");
			}
			if (childLongCtxIdx !== -1 && childCompatIdx !== -1 && childCompatIdx < childLongCtxIdx) {
				failures.push("installed subagent-companion.ts resolved pi-openai-codex-compat before pi-openai-long-context");
			}
			const childTools = Array.isArray(resolvedCodexChild.tools) ? resolvedCodexChild.tools : [];
			if (!childTools.includes("apply_patch") || !childTools.includes("exec_command")) {
				failures.push(
					"installed subagent-companion.ts did not expand Codex replacement tools (apply_patch, exec_command) for the codex subagent",
				);
			}
		} else if (resolvedCodexChildError) {
			warnings.push(`could not inspect installed subagent-companion.ts child wiring: ${resolvedCodexChildError}`);
		} else {
			failures.push("installed extensions/subagent/subagent-companion.ts is missing; codex subagents will not receive Codex companion extensions");
		}
		if (installedSubagentHasToolsWiring === false) {
			failures.push(
				"installed extensions/subagent/index.ts does not pass expanded childExtensions.tools to --tools; codex subagents would lose edit/write/bash tools under pi-openai-codex-compat",
			);
		}
	} else if (expectCompanion && (!longContextLoaded || !codexCompatLoaded)) {
		const missing = [
			...(!longContextLoaded ? ["pi-openai-long-context"] : []),
			...(!codexCompatLoaded ? ["pi-openai-codex-compat"] : []),
		];
		const missingCapabilities = [
			...(!codexCompatLoaded ? ["Codex Fast and native compaction"] : []),
			...(!longContextLoaded ? ["872k long context"] : []),
		].join(" plus ");
		if (isVersionBelow(piVersion, "1.10.0") && !codexCompatLoaded) {
			warnings.push(
				`${missing.join(" and ")} not loaded (Pi ${piVersion} is older than 1.10.0; run \`pi update\` and re-run SETUP_PI.md Part B for ${missingCapabilities})`,
			);
		} else {
			warnings.push(`${missing.join(" and ")} not loaded; re-run SETUP_PI.md Part B for ${missingCapabilities}`);
		}
	}

	if (strictPartB && (longContextLoaded || expectCodexCompat) && codexCompanionConfigs?.longContext && !codexCompanionConfigs.longContext.parseError) {
		const lc = codexCompanionConfigs.longContext;
		if (!lc.exists) {
			warnings.push(
				'openai-long-context.json is missing; automatic 872k context is off (set {"autoEnable": true} or use /long-context)',
			);
		} else if (lc.autoEnable !== true) {
			warnings.push(
				`openai-long-context.json has autoEnable=${JSON.stringify(lc.autoEnable)}; automatic 872k long context is off`,
			);
		}
	}

	if (strictPartB && (codexCompatLoaded || expectCodexCompat) && codexCompanionConfigs?.codexCompat && !codexCompanionConfigs.codexCompat.parseError) {
		const cc = codexCompanionConfigs.codexCompat;
		if (!cc.exists) {
			warnings.push(
				'openai-codex-compat.json is missing; Codex requests default to speed="standard" without autoCompactAtPercent',
			);
		} else {
			const modelSpecificSpeed =
				typeof cc.speedByModel?.["gpt-6.3-astra"] === "string"
					? cc.speedByModel["gpt-6.3-astra"]
					: typeof cc.speedByModel?.["openai-codex/gpt-6.3-astra"] === "string"
						? cc.speedByModel["openai-codex/gpt-6.3-astra"]
						: null;
			const effectiveAstraSpeed = modelSpecificSpeed ?? cc.speed ?? "standard";
			if (effectiveAstraSpeed !== "fast" && effectiveAstraSpeed !== "ultrafast") {
				warnings.push(
					`openai-codex-compat.json configures speed=${JSON.stringify(effectiveAstraSpeed)} for gpt-6.3-astra (Fast mode is off)`,
				);
			}
			if (typeof cc.autoCompactAtPercent !== "number") {
				warnings.push(
					"openai-codex-compat.json does not set autoCompactAtPercent (using Pi's reserveTokens compaction threshold)",
				);
			}
		}
		if (codexCompanionConfigs.compactionEnabled === false) {
			warnings.push(
				"Pi auto-compaction is disabled (compaction.enabled=false in settings.json); pi-openai-codex-compat's autoCompactAtPercent and automatic native compaction will not run until enabled",
			);
		}
	}

	return {
		longContextLoaded,
		codexCompatLoaded,
		codexExtensionOrderOk,
		failures,
		warnings,
	};
}

async function main() {
	const parsed = parseArgs(process.argv.slice(2));
	if (!parsed.ok) {
		console.error(JSON.stringify({ ok: false, error: parsed.error }));
		process.exit(2);
	}
	const opts = parsed.opts;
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
	const codexCompatErrors = extRes.errors.filter((e) =>
		/(?:^|\/|:)(?:pi-openai-codex-compat|pi-openai-long-context)(?:\/|@|$)/.test(
			String(e.path || "").replace(/\\/g, "/"),
		),
	);
	const failures = [];
	const warnings = [];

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

	const companionDrift = inspectCompanionDrift({
		agentDir: opts.agentDir,
		repoDir: opts.repoDir,
		piPackageDir: opts.piPackage,
	});
	const driftEval = evaluateCompanionDriftChecks({
		companionDrift,
		modelRuntime: session.modelRuntime,
		expectCompanion: opts.expectCompanion,
		expectMythos: opts.expectMythos,
	});
	failures.push(...driftEval.failures);
	warnings.push(...driftEval.warnings);

	const compactionEnabled =
		typeof settingsManager.getCompactionEnabled === "function" ? settingsManager.getCompactionEnabled() : null;
	const codexCompanionConfigs = inspectCodexCompanionConfigs(opts.agentDir, { compactionEnabled });

	const readInstalledPkgVersion = (pkgName) => {
		const res = readJsonObjectFile(path.join(opts.agentDir, "npm", "node_modules", pkgName, "package.json"));
		return typeof res.value?.version === "string" ? res.value.version : null;
	};
	const codexCompanionVersions = {
		longContext: readInstalledPkgVersion("pi-openai-long-context"),
		codexCompat: readInstalledPkgVersion("pi-openai-codex-compat"),
	};

	const installedSubagentIndex = path.join(opts.agentDir, "extensions", "subagent", "index.ts");
	let installedSubagentHasToolsWiring = null;
	if (fs.existsSync(installedSubagentIndex)) {
		try {
			const idxText = fs.readFileSync(installedSubagentIndex, "utf8");
			installedSubagentHasToolsWiring = idxText.includes("childExtensions.tools");
		} catch {
			installedSubagentHasToolsWiring = false;
		}
	}

	let resolvedCodexChild = null;
	let resolvedCodexChildError = null;
	const installedCompanion = path.join(opts.agentDir, "extensions", "subagent", "subagent-companion.ts");
	if (fs.existsSync(installedCompanion)) {
		try {
			const mod = await import(pathToFileURL(installedCompanion).href);
			if (typeof mod.resolveChildExtensions === "function") {
				const resolved = mod.resolveChildExtensions("openai-codex/gpt-6.3-astra:medium", {
					agentDir: opts.agentDir,
					piVersion: companionDrift.piVersion ?? undefined,
					tools: ["read", "bash", "edit", "write", "grep", "find", "ls"],
				});
				resolvedCodexChild = {
					source: installedCompanion,
					args: resolved.args,
					tools: resolved.tools ?? null,
					envKeys: resolved.env
						? Object.keys(resolved.env).filter(
								(k) => k.startsWith("PONYTAIL_") || k.startsWith("PI_OPENAI_CODEX_COMPAT_"),
							)
						: [],
				};
			} else {
				resolvedCodexChildError = "installed subagent-companion.ts does not export resolveChildExtensions";
			}
		} catch (error) {
			resolvedCodexChildError = error instanceof Error ? error.message : String(error);
		}
	}

	const codexCompanionEval = evaluateCodexCompanionChecks({
		loadedExtPaths,
		codexCompanionConfigs,
		piVersion: companionDrift.piVersion,
		expectCompanion: opts.expectCompanion,
		expectCodexCompat: opts.expectCodexCompat,
		resolvedCodexChild,
		resolvedCodexChildError,
		installedSubagentHasToolsWiring,
	});
	failures.push(...codexCompanionEval.failures);
	warnings.push(...codexCompanionEval.warnings);

	await session.dispose();

	const report = {
		ok: failures.length === 0,
		agentDir: opts.agentDir,
		extensionErrors: extRes.errors,
		subagentErrors,
		codexCompatErrors,
		pingExpertRegistered: Boolean(extRes.runtime.mcpServers.get("ping-expert")),
		anthropicAuthLoaded,
		subagentLoaded,
		longContextLoaded: codexCompanionEval.longContextLoaded,
		codexCompatLoaded: codexCompanionEval.codexCompatLoaded,
		codexExtensionOrderOk: codexCompanionEval.codexExtensionOrderOk,
		codexCompanionVersions,
		codexCompanionConfigs,
		resolvedCodexChild,
		resolvedCodexChildError,
		installedSubagentHasToolsWiring,
		ponytailExtLoaded,
		ponytailSkillsLoaded,
		sectionKeys: Object.keys(sections),
		modelsError: modelsError ?? null,
		hasFable,
		hasMythos,
		hasAstra63,
		hasOtherCodexModel,
		agentModels: driftEval.agentModels,
		companionDrift: {
			detected: companionDrift.detected,
			subagent: {
				status: companionDrift.subagent.status,
				managed: companionDrift.subagent.managed,
				patchDrifted: companionDrift.subagent.patchDrifted,
				companionDrifted: companionDrift.subagent.companionDrifted,
				upstreamIndexDrifted: companionDrift.subagent.upstreamIndexDrifted,
				upstreamAgentsDrifted: companionDrift.subagent.upstreamAgentsDrifted,
				upstreamOtherDrifted: companionDrift.subagent.upstreamOtherDrifted,
				installedModifiedFiles: companionDrift.subagent.installedModifiedFiles,
				piVersionDiffers: companionDrift.subagent.piVersionDiffers,
				installedPiVersion: companionDrift.subagent.installedPiVersion,
				currentPiVersion: companionDrift.subagent.currentPiVersion,
				untestedBase: companionDrift.subagent.untestedBase,
			},
			retiredAgents: Object.fromEntries(
				Object.entries(companionDrift.retiredAgents || {}).map(([k, v]) => [k, v.status]),
			),
			models: Object.fromEntries(
				Object.entries(companionDrift.models.entries).map(([k, v]) => [k, v.status]),
			),
		},
		warnings,
		failures,
	};

	console.log(JSON.stringify(report, null, 2));
	process.exit(report.ok ? 0 : 1);
}

function isExecutedAsMain() {
	if (!process.argv[1]) return false;
	try {
		return fs.realpathSync(process.argv[1]) === fs.realpathSync(fileURLToPath(import.meta.url));
	} catch {
		return path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));
	}
}

if (isExecutedAsMain()) {
	await main();
}
