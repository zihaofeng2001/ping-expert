import * as crypto from "node:crypto";
import * as fs from "node:fs";
import { createRequire } from "node:module";
import * as os from "node:os";
import * as path from "node:path";
import { fileURLToPath } from "node:url";

export const SUBAGENT_MARKER_FILENAME = ".managed-by-ping-expert-setup";
export const SETUP_STATE_FILENAME = ".ping-expert-pi-setup.json";
export const AGENT_MANAGED_MARKER = "managed-by: ping-expert SETUP_PI.md";

export const THINKING_LEVELS = new Set(["off", "minimal", "low", "medium", "high", "xhigh", "max"]);

/**
 * Authoritative manifest of shipped Pi companion assets and their historical official hashes.
 *
 * Whenever a template under `docs/pi-setup/` changes in a PR, rotate its previous `current*`
 * SHA-256 into `history*` (and any retired default model into `historicalModels`) so existing
 * unmodified installs are recognized as `stale-official` and upgraded safely while user
 * customizations remain untouched. `tests/test_pi_extension.ts` enforces that every `current*`
 * hash matches the live file in `docs/pi-setup/`.
 */
export const COMPANION_MANIFEST = {
	testedUpstreamIndexSha256: "530aeb84f0d5de60716c50b267bbe53a3b28824fab9534964f339b19b74ecfa0",
	testedUpstreamAgentsSha256: "cc85ecd33b89aa575bea3d2a9a9da7654a6305da4de02e5041aa5342a1de29b4",
	patchFile: "subagent-1.9.0.patch",
	patchSha256: "504225ba30896c42c348823ce62a30e9e2c607ad22679e3e41a15a96bc689eba",
	companionFile: "subagent-companion.ts",
	companionSha256: "65e8be76b5ad7b837e47a400b27b27e216e84117033d2ad4d85ea4c0f587fc74",
	agents: {
		"codex.md": {
			name: "codex",
			file: "codex.md",
			required: true,
			currentSha256: "97fa686a218f158ce58e1d4e421625dcdefc60aada507ebe0dbe9bde5da452cb",
			historySha256s: [
				// 0.7.x template (commit 187235d): openai-codex/gpt-6.2-astra:medium
				"4e50886a15b329168c0462d7919f0a4ae50d895ac1cb40d342ac6ed01ca6f459",
			],
			currentModel: "openai-codex/gpt-6.3-astra:medium",
			historicalModels: ["openai-codex/gpt-6.2-astra"],
		},
	},
	retiredAgents: {
		"fable.md": {
			name: "fable",
			file: "fable.md",
			sha256s: [
				// 0.7.x-0.9.x template (commit 187235d): anthropic/claude-fable-5-2:xhigh
				"ce932532de34826a05dff86522cd4a61337e923a83ef26fc766c2ace56320eff",
			],
			reason: "Claude Fable is a read-only expert advisor only; GPT-6.3-Astra (codex) is the sole coding subagent",
		},
		"mythos.md": {
			name: "mythos",
			file: "mythos.md",
			sha256s: [
				// 0.7.x-0.9.x opt-in template (commit 187235d): anthropic/claude-mythos-5-2:xhigh
				"265464ba481a181fd7b0e0b3b47ff05d9e2bbbb42bb0e3535290a41e8fd349ff",
			],
			reason: "Claude Mythos is not shipped as a coding subagent; GPT-6.3-Astra (codex) is the sole coding subagent",
		},
	},
	models: {
		"openai-codex/gpt-6.3-astra": {
			key: "openai-codex/gpt-6.3-astra",
			provider: "openai-codex",
			id: "gpt-6.3-astra",
			file: "models.astra63.json",
			required: true,
			currentCanonicalSha256: "b8b7d7334b5891b42c50619736066024d473cd69ab30d934903550f5f9f638ca",
			historyCanonicalSha256s: [],
		},
		"anthropic/claude-mythos-5-2": {
			key: "anthropic/claude-mythos-5-2",
			provider: "anthropic",
			id: "claude-mythos-5-2",
			file: "models.mythos.json",
			required: false,
			currentCanonicalSha256: "f6a7e17c65670b8b08f7ec565696d5d5905ae36418d3c0e641c86ab9b3cad494",
			historyCanonicalSha256s: [],
		},
	},
};

export function expandTilde(rawPath) {
	if (rawPath === "~") return os.homedir();
	if (rawPath.startsWith("~/") || rawPath.startsWith("~\\")) {
		return path.join(os.homedir(), rawPath.slice(2));
	}
	return rawPath;
}

export function defaultRepoDir() {
	return path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
}

export function normalizeText(text) {
	return String(text).replace(/^\uFEFF/, "").replace(/\r\n/g, "\n");
}

export function sha256Text(text) {
	return crypto.createHash("sha256").update(normalizeText(text), "utf8").digest("hex");
}

export function sha256FileNormalized(filePath) {
	try {
		return sha256Text(fs.readFileSync(filePath, "utf8"));
	} catch {
		return null;
	}
}

export function canonicalizeJsonValue(value) {
	if (value === null || typeof value !== "object") {
		return Object.is(value, -0) ? 0 : value;
	}
	if (Array.isArray(value)) {
		return value.map((item) => (item === undefined ? null : canonicalizeJsonValue(item)));
	}
	const out = {};
	for (const key of Object.keys(value).sort()) {
		if (value[key] !== undefined) {
			out[key] = canonicalizeJsonValue(value[key]);
		}
	}
	return out;
}

export function canonicalJsonStringify(value) {
	return JSON.stringify(canonicalizeJsonValue(value));
}

export function sha256CanonicalJson(value) {
	return crypto.createHash("sha256").update(canonicalJsonStringify(value), "utf8").digest("hex");
}

function isPlainObject(value) {
	return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

function parseYamlScalar(raw) {
	const trimmed = raw.trim();
	if (!trimmed || trimmed.startsWith("#")) return { valid: true, value: null };
	if (trimmed.startsWith('"')) {
		let value = "";
		let closed = false;
		for (let i = 1; i < trimmed.length; i += 1) {
			const ch = trimmed[i];
			if (ch === "\\" && i + 1 < trimmed.length) {
				const next = trimmed[i + 1];
				value += next === "n" ? "\n" : next === "t" ? "\t" : next;
				i += 1;
				continue;
			}
			if (ch === '"') {
				const trailing = trimmed.slice(i + 1).trim();
				if (trailing && !trailing.startsWith("#")) {
					return { valid: false, value: null };
				}
				closed = true;
				break;
			}
			value += ch;
		}
		if (!closed) return { valid: false, value: null };
		const cleaned = value.trim();
		if (cleaned && /\s/.test(cleaned)) return { valid: false, value: null };
		return { valid: true, value: cleaned || null };
	}
	if (trimmed.startsWith("'")) {
		let value = "";
		let closed = false;
		for (let i = 1; i < trimmed.length; i += 1) {
			if (trimmed[i] === "'") {
				if (trimmed[i + 1] === "'") {
					value += "'";
					i += 1;
					continue;
				}
				const trailing = trimmed.slice(i + 1).trim();
				if (trailing && !trailing.startsWith("#")) {
					return { valid: false, value: null };
				}
				closed = true;
				break;
			}
			value += trimmed[i];
		}
		if (!closed) return { valid: false, value: null };
		const cleaned = value.trim();
		if (cleaned && /\s/.test(cleaned)) return { valid: false, value: null };
		return { valid: true, value: cleaned || null };
	}
	// Reject unquoted YAML flow collections (e.g. [unterminated or {a: 1})
	if (trimmed.startsWith("[") || trimmed.startsWith("{")) {
		return { valid: false, value: null };
	}
	const commentIdx = trimmed.search(/\s+#/);
	const unquoted = (commentIdx === -1 ? trimmed : trimmed.slice(0, commentIdx)).trim();
	if (!unquoted || unquoted === "~" || unquoted.toLowerCase() === "null") {
		return { valid: true, value: null };
	}
	if (/\s/.test(unquoted)) {
		return { valid: false, value: null };
	}
	return { valid: true, value: unquoted };
}

export function parseFrontmatterModel(markdown) {
	const text = normalizeText(markdown);
	const lines = text.split("\n");
	if (lines.length === 0 || lines[0].trim() !== "---") {
		return { valid: false, model: null, reason: "missing YAML frontmatter opening delimiter" };
	}
	let closeIdx = -1;
	for (let i = 1; i < lines.length; i += 1) {
		if (lines[i].trim() === "---") {
			closeIdx = i;
			break;
		}
	}
	if (closeIdx === -1) {
		return { valid: false, model: null, reason: "unterminated YAML frontmatter" };
	}
	let found = false;
	let modelValue = null;
	for (let i = 1; i < closeIdx; i += 1) {
		const match = /^(?:model|"model"|'model')\s*:\s*(.*)$/.exec(lines[i]);
		if (!match) continue;
		if (found) {
			return { valid: false, model: null, reason: "duplicate frontmatter model key" };
		}
		found = true;
		const parsed = parseYamlScalar(match[1]);
		if (!parsed.valid) {
			return { valid: false, model: null, reason: "malformed frontmatter model value" };
		}
		modelValue = parsed.value;
	}
	return { valid: true, model: modelValue, reason: null };
}

export function splitModelSpec(rawModel) {
	const raw = typeof rawModel === "string" ? rawModel.trim() : "";
	if (!raw || /\s/.test(raw)) {
		return {
			valid: false,
			raw,
			provider: null,
			exactId: null,
			strippedId: null,
			thinkingLevel: null,
			canonicalBase: null,
		};
	}
	const slashIdx = raw.indexOf("/");
	let provider = null;
	let rest = raw;
	if (slashIdx !== -1) {
		provider = raw.slice(0, slashIdx).trim();
		rest = raw.slice(slashIdx + 1).trim();
		if (!provider || !rest) {
			return {
				valid: false,
				raw,
				provider: null,
				exactId: null,
				strippedId: null,
				thinkingLevel: null,
				canonicalBase: null,
			};
		}
	}
	const exactId = rest;
	let strippedId = rest;
	let thinkingLevel = null;
	const colonIdx = rest.lastIndexOf(":");
	if (colonIdx > 0) {
		const suffix = rest.slice(colonIdx + 1).toLowerCase();
		if (THINKING_LEVELS.has(suffix)) {
			strippedId = rest.slice(0, colonIdx);
			thinkingLevel = suffix;
		}
	}
	const canonicalBase = provider
		? `${provider.toLowerCase()}/${strippedId.toLowerCase()}`
		: strippedId.toLowerCase();
	return {
		valid: true,
		raw,
		provider,
		exactId,
		strippedId,
		thinkingLevel,
		canonicalBase,
	};
}

function readJsonFileSafe(filePath) {
	try {
		const raw = fs.readFileSync(filePath, "utf8").replace(/^\uFEFF/, "");
		return { exists: true, value: JSON.parse(raw), error: null };
	} catch (error) {
		if (error && error.code === "ENOENT") {
			return { exists: false, value: null, error: null };
		}
		return { exists: true, value: null, error: error instanceof Error ? error.message : String(error) };
	}
}

export function readSetupState(agentDir) {
	const statePath = path.join(agentDir, SETUP_STATE_FILENAME);
	const res = readJsonFileSafe(statePath);
	if (!res.exists) return { exists: false, state: null, error: null, path: statePath };
	if (res.error || !isPlainObject(res.value)) {
		return { exists: true, state: null, error: res.error || "setup state must be a JSON object", path: statePath };
	}
	if (res.value.version !== 1) {
		return {
			exists: true,
			state: null,
			error: `unsupported setup state version: ${JSON.stringify(res.value.version)}`,
			path: statePath,
		};
	}
	if (res.value.agent_templates !== undefined && !isPlainObject(res.value.agent_templates)) {
		return { exists: true, state: null, error: "setup state agent_templates must be a JSON object", path: statePath };
	}
	if (res.value.model_entries !== undefined && !isPlainObject(res.value.model_entries)) {
		return { exists: true, state: null, error: "setup state model_entries must be a JSON object", path: statePath };
	}
	return { exists: true, state: res.value, error: null, path: statePath };
}

function validatePiPackageDir(candidateDir) {
	try {
		const pkgJsonPath = path.join(candidateDir, "package.json");
		const parsed = JSON.parse(fs.readFileSync(pkgJsonPath, "utf8").replace(/^\uFEFF/, ""));
		if (!parsed || parsed.name !== "@earendil-works/pi-coding-agent") return null;
		const subagentExampleDir = path.join(candidateDir, "examples", "extensions", "subagent");
		if (!fs.existsSync(path.join(subagentExampleDir, "index.ts"))) return null;
		return {
			dir: candidateDir,
			version: typeof parsed.version === "string" ? parsed.version : null,
			subagentExampleDir,
		};
	} catch {
		return null;
	}
}

function walkUpForPiPackage(startPath, maxDepth = 10) {
	if (!startPath) return null;
	let current;
	try {
		const real = fs.realpathSync(startPath);
		const stat = fs.statSync(real);
		current = stat.isDirectory() ? real : path.dirname(real);
	} catch {
		return null;
	}
	for (let depth = 0; depth <= maxDepth; depth += 1) {
		const valid = validatePiPackageDir(current);
		if (valid) return valid;
		const parent = path.dirname(current);
		if (parent === current) break;
		current = parent;
	}
	return null;
}

export function resolvePiPackageInfo(options = {}) {
	const processEnv = options.processEnv ?? process.env;
	const agentDir = options.agentDir;
	const explicitDir = options.piPackageDir;
	const allowPathFallback = options.allowPathFallback !== false;

	if (explicitDir !== undefined) {
		if (!explicitDir) return null;
		return validatePiPackageDir(path.resolve(expandTilde(explicitDir)));
	}

	const argv1 = options.argv1 !== undefined ? options.argv1 : process.argv[1];
	if (argv1) {
		const fromArgv = walkUpForPiPackage(argv1);
		if (fromArgv) return fromArgv;
		try {
			const realArgv = fs.realpathSync(argv1);
			const req = createRequire(realArgv);
			const resolvedEntry = req.resolve("@earendil-works/pi-coding-agent");
			const fromRequire = walkUpForPiPackage(resolvedEntry);
			if (fromRequire) return fromRequire;
		} catch {
			// Not running from a Pi wrapper; continue.
		}
	}

	if (agentDir) {
		try {
			const installRootRaw = processEnv.PI_MANAGED_INSTALL_ROOT?.trim();
			const installRoot = installRootRaw ? path.resolve(expandTilde(installRootRaw)) : path.join(agentDir, "install");
			const ver = fs.readFileSync(path.join(installRoot, "current-version"), "utf8").trim();
			if (ver) {
				const managedPkg = path.join(installRoot, "releases", ver, "node_modules", "@earendil-works", "pi-coding-agent");
				const fromManaged = validatePiPackageDir(managedPkg);
				if (fromManaged) return fromManaged;
			}
		} catch {
			// Managed installer layout not present; continue.
		}
	}

	const pathEnv = allowPathFallback ? processEnv.PATH : null;
	if (pathEnv) {
		const binNames = process.platform === "win32" ? ["pi.cmd", "pi.exe", "pi"] : ["pi"];
		for (const segment of pathEnv.split(path.delimiter)) {
			if (!segment) continue;
			for (const binName of binNames) {
				const candidate = path.join(segment, binName);
				if (!fs.existsSync(candidate)) continue;
				const fromPath = walkUpForPiPackage(candidate);
				if (fromPath) return fromPath;
				if (process.platform === "win32") {
					const winGlobalPkg = path.join(segment, "node_modules", "@earendil-works", "pi-coding-agent");
					const fromWinGlobal = validatePiPackageDir(winGlobalPkg);
					if (fromWinGlobal) return fromWinGlobal;
				}
			}
		}
	}

	return null;
}

export function listUpstreamSubagentTsFiles(subagentExampleDir) {
	try {
		return fs
			.readdirSync(subagentExampleDir, { withFileTypes: true })
			.filter(
				(entry) =>
					(entry.isFile() || entry.isSymbolicLink()) &&
					entry.name.endsWith(".ts") &&
					entry.name !== COMPANION_MANIFEST.companionFile,
			)
			.map((entry) => entry.name)
			.sort();
	} catch {
		return [];
	}
}

function readLiveSubagentRepoHashes(docsPiSetupDir) {
	const available = fs.existsSync(docsPiSetupDir);
	const patchSha =
		(available ? sha256FileNormalized(path.join(docsPiSetupDir, COMPANION_MANIFEST.patchFile)) : null) ??
		COMPANION_MANIFEST.patchSha256;
	const companionSha =
		(available ? sha256FileNormalized(path.join(docsPiSetupDir, COMPANION_MANIFEST.companionFile)) : null) ??
		COMPANION_MANIFEST.companionSha256;
	return { available, patchSha, companionSha };
}

function listInstalledSubagentEntries(subagentDir) {
	try {
		return fs
			.readdirSync(subagentDir)
			.filter((name) => name !== SUBAGENT_MARKER_FILENAME)
			.sort();
	} catch {
		return [];
	}
}

function inspectSubagentExtension(agentDir, liveSubagentRepo, piPkg) {
	const subagentDir = path.join(agentDir, "extensions", "subagent");
	const base = {
		dir: subagentDir,
		status: "missing",
		managed: false,
		marker: null,
		markerError: null,
		patchDrifted: false,
		companionDrifted: false,
		upstreamIndexDrifted: false,
		upstreamAgentsDrifted: false,
		upstreamOtherDrifted: [],
		upstreamIndexSha256: null,
		expectedPatchSha256: liveSubagentRepo.patchSha,
		upstreamUnknown: piPkg === null,
		installedModifiedFiles: [],
		missingRequiredFiles: [],
		piVersionDiffers: false,
		installedPiVersion: null,
		currentPiVersion: piPkg?.version ?? null,
		untestedBase: false,
		reasons: [],
	};

	let stat;
	try {
		stat = fs.lstatSync(subagentDir);
	} catch (error) {
		if (error && error.code === "ENOENT") return base;
		return { ...base, status: "unmanaged" };
	}
	if (stat.isSymbolicLink()) {
		return { ...base, status: "symlink" };
	}
	if (!stat.isDirectory()) {
		return { ...base, status: "unmanaged" };
	}

	const markerPath = path.join(subagentDir, SUBAGENT_MARKER_FILENAME);
	const markerRes = readJsonFileSafe(markerPath);
	if (!markerRes.exists) {
		return { ...base, status: "unmanaged" };
	}
	base.managed = true;
	if (markerRes.error || !isPlainObject(markerRes.value)) {
		base.status = "invalid-marker";
		base.markerError = markerRes.error || "marker must be a JSON object";
		base.reasons.push(`invalid ${SUBAGENT_MARKER_FILENAME}`);
		return base;
	}

	const marker = markerRes.value;
	base.marker = marker;
	base.installedPiVersion = typeof marker.pi_version === "string" ? marker.pi_version : null;
	base.untestedBase = Boolean(marker.untested_base);
	base.piVersionDiffers = Boolean(
		base.currentPiVersion && base.installedPiVersion && base.currentPiVersion !== base.installedPiVersion,
	);

	// Check required installed files
	for (const requiredFile of ["index.ts", "agents.ts", COMPANION_MANIFEST.companionFile]) {
		if (!fs.existsSync(path.join(subagentDir, requiredFile))) {
			base.missingRequiredFiles.push(requiredFile);
		}
	}

	const actualEntries = listInstalledSubagentEntries(subagentDir);
	const upstreamFiles = piPkg ? listUpstreamSubagentTsFiles(piPkg.subagentExampleDir) : [];
	const upstreamAgentsSha = piPkg
		? sha256FileNormalized(path.join(piPkg.subagentExampleDir, "agents.ts"))
		: null;
	base.upstreamIndexSha256 = piPkg
		? sha256FileNormalized(path.join(piPkg.subagentExampleDir, "index.ts"))
		: null;

	// Detect local hand-edits and unknown extra files in extensions/subagent/
	if (isPlainObject(marker.installed_files)) {
		const recordedSet = new Set(Object.keys(marker.installed_files));
		for (const [fileName, expectedInstalledSha] of Object.entries(marker.installed_files)) {
			if (typeof expectedInstalledSha !== "string") continue;
			const actualSha = sha256FileNormalized(path.join(subagentDir, fileName));
			if (actualSha === null) {
				if (!base.missingRequiredFiles.includes(fileName)) {
					base.missingRequiredFiles.push(fileName);
				}
			} else if (actualSha !== expectedInstalledSha) {
				base.installedModifiedFiles.push(fileName);
			}
		}
		for (const entryName of actualEntries) {
			if (!recordedSet.has(entryName)) {
				base.installedModifiedFiles.push(entryName);
			}
		}
	} else {
		// Legacy 0.7-0.9 marker without installed_files: check companion, agents.ts, and extra files
		const expectedLegacyFiles = new Set(["index.ts", "agents.ts", COMPANION_MANIFEST.companionFile]);
		for (const entryName of actualEntries) {
			if (!expectedLegacyFiles.has(entryName)) {
				base.installedModifiedFiles.push(entryName);
			}
		}
		const actualCompanion = sha256FileNormalized(path.join(subagentDir, COMPANION_MANIFEST.companionFile));
		if (
			actualCompanion &&
			typeof marker.companion_sha256 === "string" &&
			actualCompanion !== marker.companion_sha256 &&
			actualCompanion !== liveSubagentRepo.companionSha
		) {
			base.installedModifiedFiles.push(COMPANION_MANIFEST.companionFile);
		}
		const actualAgents = sha256FileNormalized(path.join(subagentDir, "agents.ts"));
		if (
			actualAgents &&
			actualAgents !== COMPANION_MANIFEST.testedUpstreamAgentsSha256 &&
			(!upstreamAgentsSha || actualAgents !== upstreamAgentsSha)
		) {
			base.installedModifiedFiles.push("agents.ts");
		}
	}

	// Check patch & companion drift against current repo
	if (marker.patch_sha256 !== liveSubagentRepo.patchSha) {
		base.patchDrifted = true;
		base.reasons.push("subagent patch updated");
	}
	if (marker.companion_sha256 !== liveSubagentRepo.companionSha) {
		base.companionDrifted = true;
		base.reasons.push("subagent-companion.ts updated");
	}

	// Check upstream Pi bundled example files when Pi package is resolvable
	if (piPkg) {
		const recordedUpstreamFiles = isPlainObject(marker.upstream_files) ? marker.upstream_files : null;
		const upstreamSet = new Set(upstreamFiles);
		for (const fileName of upstreamFiles) {
			const upstreamSha = sha256FileNormalized(path.join(piPkg.subagentExampleDir, fileName));
			if (!upstreamSha) continue;
			if (fileName === "index.ts") {
				const recorded = recordedUpstreamFiles?.["index.ts"] ?? marker.upstream_index_sha256;
				if (recorded !== upstreamSha) {
					base.upstreamIndexDrifted = true;
					base.reasons.push("Pi upstream subagent/index.ts changed");
				}
			} else if (fileName === "agents.ts") {
				const recorded =
					recordedUpstreamFiles?.["agents.ts"] ??
					marker.upstream_agents_sha256 ??
					sha256FileNormalized(path.join(subagentDir, "agents.ts"));
				if (recorded !== upstreamSha) {
					base.upstreamAgentsDrifted = true;
					base.reasons.push("Pi upstream subagent/agents.ts changed");
				}
			} else {
				const recorded =
					recordedUpstreamFiles?.[fileName] ?? sha256FileNormalized(path.join(subagentDir, fileName));
				if (recorded !== upstreamSha) {
					base.upstreamOtherDrifted.push(fileName);
					base.reasons.push(`Pi upstream subagent/${fileName} changed`);
				}
			}
		}
		if (recordedUpstreamFiles) {
			for (const oldFile of Object.keys(recordedUpstreamFiles)) {
				if (!upstreamSet.has(oldFile)) {
					base.upstreamOtherDrifted.push(oldFile);
					base.reasons.push(`Pi upstream subagent/${oldFile} removed`);
				}
			}
		}
	}

	if (base.missingRequiredFiles.length > 0) {
		base.reasons.push(`missing ${base.missingRequiredFiles.join(", ")}`);
	}
	if (base.installedModifiedFiles.length > 0) {
		base.reasons.push(`locally modified ${base.installedModifiedFiles.join(", ")}`);
	}

	const hasContentDrift =
		base.patchDrifted ||
		base.companionDrifted ||
		base.upstreamIndexDrifted ||
		base.upstreamAgentsDrifted ||
		base.upstreamOtherDrifted.length > 0 ||
		base.missingRequiredFiles.length > 0;

	if (base.installedModifiedFiles.length > 0) {
		base.status = "customized";
	} else if (hasContentDrift) {
		base.status = "drifted";
	} else {
		base.status = "up-to-date";
	}
	return base;
}

function inspectAgents(agentDir, setupState) {
	const results = {};
	const recordedAgents = isPlainObject(setupState?.agent_templates) ? setupState.agent_templates : {};

	for (const [file, info] of Object.entries(COMPANION_MANIFEST.agents)) {
		const targetPath = path.join(agentDir, "agents", file);
		// Always classify against COMPANION_MANIFEST authoritative hashes (never an unverified checkout edit).
		const currentSha = info.currentSha256;
		const historySet = new Set(info.historySha256s);
		const recordedSha = recordedAgents[file];
		if (typeof recordedSha === "string" && recordedSha && recordedSha !== currentSha) {
			historySet.add(recordedSha);
		}
		const templateSpec = splitModelSpec(info.currentModel);
		const historicalModelSet = new Set(info.historicalModels.map((m) => m.toLowerCase()));

		let lstat;
		try {
			lstat = fs.lstatSync(targetPath);
		} catch (error) {
			if (error && error.code === "ENOENT") {
				results[file] = {
					name: info.name,
					file,
					path: targetPath,
					required: info.required,
					exists: false,
					isSymlink: false,
					brokenSymlink: false,
					status: "missing",
					hasManagedMarker: false,
					sha256: null,
					expectedSha256: currentSha,
					frontmatterValid: true,
					frontmatterError: null,
					modelSpec: null,
					parsedModel: null,
					templateModel: info.currentModel,
					deprecatedModel: null,
					modelDiffersFromTemplate: false,
				};
				continue;
			}
			results[file] = {
				name: info.name,
				file,
				path: targetPath,
				required: info.required,
				exists: true,
				isSymlink: false,
				brokenSymlink: false,
				status: "unreadable",
				hasManagedMarker: false,
				sha256: null,
				expectedSha256: currentSha,
				frontmatterValid: false,
				frontmatterError: error instanceof Error ? error.message : String(error),
				modelSpec: null,
				parsedModel: null,
				templateModel: info.currentModel,
				deprecatedModel: null,
				modelDiffersFromTemplate: false,
			};
			continue;
		}

		const isSymlink = lstat.isSymbolicLink();
		let raw;
		try {
			raw = fs.readFileSync(targetPath, "utf8");
		} catch (error) {
			const brokenSymlink = Boolean(isSymlink && error && error.code === "ENOENT");
			results[file] = {
				name: info.name,
				file,
				path: targetPath,
				required: info.required,
				exists: true,
				isSymlink,
				brokenSymlink,
				status: isSymlink ? "symlink" : "unreadable",
				hasManagedMarker: false,
				sha256: null,
				expectedSha256: currentSha,
				frontmatterValid: false,
				frontmatterError: brokenSymlink
					? "broken symlink"
					: error instanceof Error
						? error.message
						: String(error),
				modelSpec: null,
				parsedModel: null,
				templateModel: info.currentModel,
				deprecatedModel: null,
				modelDiffersFromTemplate: false,
			};
			continue;
		}

		const sha256 = sha256Text(raw);
		const hasManagedMarker = raw.includes(AGENT_MANAGED_MARKER);
		const fm = parseFrontmatterModel(raw);
		const parsedModel = fm.valid && fm.model ? splitModelSpec(fm.model) : null;

		let status;
		if (isSymlink) {
			status = "symlink";
		} else if (sha256 === currentSha) {
			status = "up-to-date";
		} else if (historySet.has(sha256)) {
			status = "stale-official";
		} else {
			status = "customized";
		}

		const deprecatedModel =
			parsedModel?.valid && parsedModel.canonicalBase && historicalModelSet.has(parsedModel.canonicalBase)
				? parsedModel.raw
				: null;
		const modelDiffersFromTemplate = Boolean(
			parsedModel?.valid &&
				templateSpec.valid &&
				parsedModel.canonicalBase !== templateSpec.canonicalBase,
		);

		results[file] = {
			name: info.name,
			file,
			path: targetPath,
			required: info.required,
			exists: true,
			isSymlink,
			brokenSymlink: false,
			status,
			hasManagedMarker,
			sha256,
			expectedSha256: currentSha,
			frontmatterValid: fm.valid && (!fm.model || Boolean(parsedModel?.valid)),
			frontmatterError: fm.valid
				? fm.model && !parsedModel?.valid
					? `invalid frontmatter model spec: ${fm.model}`
					: null
				: fm.reason,
			modelSpec: fm.model,
			parsedModel,
			templateModel: info.currentModel,
			deprecatedModel,
			modelDiffersFromTemplate,
		};
	}
	return results;
}

function inspectRetiredAgents(agentDir) {
	const results = {};
	const agentsDir = path.join(agentDir, "agents");
	let parentSymlink = false;
	try {
		parentSymlink = fs.lstatSync(agentsDir).isSymbolicLink();
	} catch {
		parentSymlink = false;
	}

	for (const [file, info] of Object.entries(COMPANION_MANIFEST.retiredAgents)) {
		const targetPath = path.join(agentsDir, file);
		// Only authoritative hashes shipped by ping-expert qualify for automated deletion.
		const officialSet = new Set(info.sha256s);

		let lstat;
		try {
			lstat = fs.lstatSync(targetPath);
		} catch (error) {
			if (error && error.code === "ENOENT") {
				results[file] = {
					name: info.name,
					file,
					path: targetPath,
					exists: false,
					isSymlink: false,
					brokenSymlink: false,
					parentSymlink,
					status: "absent",
					hasManagedMarker: false,
					sha256: null,
					reason: info.reason,
					error: null,
				};
				continue;
			}
			results[file] = {
				name: info.name,
				file,
				path: targetPath,
				exists: true,
				isSymlink: false,
				brokenSymlink: false,
				parentSymlink,
				status: "unreadable",
				hasManagedMarker: false,
				sha256: null,
				reason: info.reason,
				error: error instanceof Error ? error.message : String(error),
			};
			continue;
		}

		const isSymlink = lstat.isSymbolicLink();
		if (parentSymlink || isSymlink) {
			let brokenSymlink = false;
			if (isSymlink) {
				try {
					fs.statSync(targetPath);
				} catch (error) {
					brokenSymlink = Boolean(error && error.code === "ENOENT");
				}
			}
			results[file] = {
				name: info.name,
				file,
				path: targetPath,
				exists: true,
				isSymlink,
				brokenSymlink,
				parentSymlink,
				status: "symlink",
				hasManagedMarker: false,
				sha256: null,
				reason: info.reason,
				error: brokenSymlink ? "broken symlink" : null,
			};
			continue;
		}

		if (!lstat.isFile()) {
			results[file] = {
				name: info.name,
				file,
				path: targetPath,
				exists: true,
				isSymlink: false,
				brokenSymlink: false,
				parentSymlink: false,
				status: "customized",
				hasManagedMarker: false,
				sha256: null,
				reason: info.reason,
				error: "not a regular file",
			};
			continue;
		}

		let raw;
		try {
			raw = fs.readFileSync(targetPath, "utf8");
		} catch (error) {
			results[file] = {
				name: info.name,
				file,
				path: targetPath,
				exists: true,
				isSymlink: false,
				brokenSymlink: false,
				parentSymlink: false,
				status: "unreadable",
				hasManagedMarker: false,
				sha256: null,
				reason: info.reason,
				error: error instanceof Error ? error.message : String(error),
			};
			continue;
		}

		const sha256 = sha256Text(raw);
		const hasManagedMarker = raw.includes(AGENT_MANAGED_MARKER);
		const status = officialSet.has(sha256) ? "retired-official" : "customized";

		results[file] = {
			name: info.name,
			file,
			path: targetPath,
			exists: true,
			isSymlink: false,
			brokenSymlink: false,
			parentSymlink: false,
			status,
			hasManagedMarker,
			sha256,
			reason: info.reason,
			error: null,
		};
	}

	return results;
}

function inspectModels(agentDir, setupState) {
	const modelsPath = path.join(agentDir, "models.json");
	const recordedModels = isPlainObject(setupState?.model_entries) ? setupState.model_entries : {};

	let exists = false;
	let isSymlink = false;
	let brokenSymlink = false;
	let parseError = null;
	let parsed = null;

	try {
		const lstat = fs.lstatSync(modelsPath);
		exists = true;
		isSymlink = lstat.isSymbolicLink();
	} catch (error) {
		if (!error || error.code !== "ENOENT") {
			exists = true;
			parseError = error instanceof Error ? error.message : String(error);
		}
	}

	if (exists && !parseError) {
		const res = readJsonFileSafe(modelsPath);
		if (!res.exists && isSymlink) {
			brokenSymlink = true;
			parseError = "models.json is a broken symlink";
		} else if (res.error) {
			parseError = res.error;
		} else if (!isPlainObject(res.value)) {
			parseError = "models.json must be a JSON object";
		} else {
			parsed = res.value;
		}
	}

	const entries = {};
	for (const [key, info] of Object.entries(COMPANION_MANIFEST.models)) {
		const currentSha = info.currentCanonicalSha256;
		const historySet = new Set(info.historyCanonicalSha256s);
		const recordedSha = recordedModels[key];
		if (typeof recordedSha === "string" && recordedSha && recordedSha !== currentSha) {
			historySet.add(recordedSha);
		}

		if (parseError) {
			entries[key] = {
				key,
				provider: info.provider,
				id: info.id,
				file: info.file,
				required: info.required,
				status: "unknown",
				canonicalSha256: null,
				expectedCanonicalSha256: currentSha,
			};
			continue;
		}

		const providerModels = parsed?.providers?.[info.provider]?.models;
		const found = Array.isArray(providerModels)
			? providerModels.find((m) => isPlainObject(m) && m.id === info.id)
			: null;

		if (!found) {
			entries[key] = {
				key,
				provider: info.provider,
				id: info.id,
				file: info.file,
				required: info.required,
				status: "absent",
				canonicalSha256: null,
				expectedCanonicalSha256: currentSha,
			};
			continue;
		}

		const canonicalSha256 = sha256CanonicalJson(found);
		let status;
		if (canonicalSha256 === currentSha) {
			status = "up-to-date";
		} else if (historySet.has(canonicalSha256)) {
			status = "stale-official";
		} else {
			status = "customized";
		}
		entries[key] = {
			key,
			provider: info.provider,
			id: info.id,
			file: info.file,
			required: info.required,
			status,
			canonicalSha256,
			expectedCanonicalSha256: currentSha,
		};
	}

	return { path: modelsPath, exists, isSymlink, brokenSymlink, parseError, entries };
}

export function inspectCompanionDrift(options) {
	const processEnv = options.processEnv ?? process.env;
	const agentDir = options.agentDir;
	const repoDir = options.repoDir ?? defaultRepoDir();
	const docsPiSetupDir = path.join(repoDir, "docs", "pi-setup");
	const liveSubagentRepo = readLiveSubagentRepoHashes(docsPiSetupDir);
	const stateInfo = readSetupState(agentDir);
	const piPkg = resolvePiPackageInfo({
		agentDir,
		processEnv,
		argv1: options.argv1,
		piPackageDir: options.piPackageDir,
		allowPathFallback: options.allowPathFallback,
	});

	const subagent = inspectSubagentExtension(agentDir, liveSubagentRepo, piPkg);
	const agents = inspectAgents(agentDir, stateInfo.state);
	const retiredAgents = inspectRetiredAgents(agentDir);
	const models = inspectModels(agentDir, stateInfo.state);

	const hasManagedAgent = Object.values(agents).some(
		(a) => a.exists && (a.hasManagedMarker || a.status === "up-to-date" || a.status === "stale-official"),
	);
	const hasRetiredManagedAgent = Object.values(retiredAgents).some(
		(a) => a.exists && (a.status === "retired-official" || a.hasManagedMarker),
	);
	const detected = Boolean(stateInfo.exists || subagent.managed || hasManagedAgent || hasRetiredManagedAgent);

	// Suppress repeated nagging for an upstream/patch pair that already failed git apply --check.
	const failedPatch = isPlainObject(stateInfo.state?.failed_patch) ? stateInfo.state.failed_patch : null;
	const suppressedFailedPatch = Boolean(
		failedPatch &&
			subagent.status === "drifted" &&
			subagent.upstreamIndexSha256 &&
			failedPatch.upstream_index_sha256 === subagent.upstreamIndexSha256 &&
			failedPatch.patch_sha256 === subagent.expectedPatchSha256,
	);

	const actionableIssues = [];
	let hasAutoSyncableDrift = false;
	if (detected) {
		if (subagent.status === "drifted" && !suppressedFailedPatch) {
			hasAutoSyncableDrift = true;
			actionableIssues.push(`extensions/subagent (${subagent.reasons.join("; ")})`);
		} else if (subagent.status === "invalid-marker") {
			actionableIssues.push(`extensions/subagent (${subagent.reasons.join("; ")})`);
		}

		for (const agent of Object.values(agents)) {
			if (agent.status === "stale-official") {
				hasAutoSyncableDrift = true;
				const modelHint =
					agent.modelSpec && agent.modelSpec !== agent.templateModel
						? `: ${agent.modelSpec} -> ${agent.templateModel}`
						: "";
				actionableIssues.push(`agents/${agent.file} (outdated template${modelHint})`);
			} else if ((agent.status === "customized" || agent.status === "symlink") && agent.deprecatedModel) {
				actionableIssues.push(
					`agents/${agent.file} (${agent.status}, still uses deprecated ${agent.deprecatedModel}; template uses ${agent.templateModel})`,
				);
			}
		}

		for (const retired of Object.values(retiredAgents)) {
			if (retired.status === "retired-official") {
				hasAutoSyncableDrift = true;
				actionableIssues.push(`agents/${retired.file} (retired official coding subagent; will be backed up and removed)`);
			}
		}

		if (!models.isSymlink) {
			for (const model of Object.values(models.entries)) {
				if (model.status === "stale-official") {
					hasAutoSyncableDrift = true;
					actionableIssues.push(`models.json (${model.key} outdated official entry)`);
				}
			}
		}
	}

	return {
		detected,
		agentDir,
		repoDir,
		docsAvailable: liveSubagentRepo.available,
		piPackageDir: piPkg?.dir ?? null,
		piVersion: piPkg?.version ?? null,
		setupState: { exists: stateInfo.exists, error: stateInfo.error, path: stateInfo.path },
		subagent,
		agents,
		retiredAgents,
		models,
		suppressedFailedPatch,
		hasAutoSyncableDrift,
		actionableIssues,
	};
}

export function formatDriftWarning(report, repoDir = report?.repoDir ?? defaultRepoDir()) {
	if (!report?.detected || !Array.isArray(report.actionableIssues) || report.actionableIssues.length === 0) {
		return null;
	}
	const items = report.actionableIssues.join("; ");
	const retiredOfficialCount = Object.values(report.retiredAgents || {}).filter(
		(a) => a && a.status === "retired-official",
	).length;
	const actionPhrase =
		retiredOfficialCount > 0
			? retiredOfficialCount === report.actionableIssues.length
				? "to back up and remove retired agent(s)"
				: "to sync (retired agent(s) will be backed up and removed)"
			: "to update";
	if (report.hasAutoSyncableDrift) {
		const syncScript = path.join(repoDir, "docs", "pi-setup", "sync-pi-setup.mjs");
		if (fs.existsSync(syncScript)) {
			const parts = [`node "${syncScript}"`];
			if (report.agentDir) parts.push(`--agent-dir "${report.agentDir}"`);
			if (report.piPackageDir) parts.push(`--pi-package "${report.piPackageDir}"`);
			parts.push("--upgrade-only", "--apply");
			return `ping-expert Pi companion drift: ${items}. Run \`${parts.join(" ")}\` (or re-run SETUP_PI.md) ${actionPhrase}.`;
		}
		return `ping-expert Pi companion drift: ${items}. Re-run SETUP_PI.md ${actionPhrase}.`;
	}
	return `ping-expert Pi companion warning: ${items}. Edit the file(s) directly (or remove and re-run sync-pi-setup.mjs --apply).`;
}
