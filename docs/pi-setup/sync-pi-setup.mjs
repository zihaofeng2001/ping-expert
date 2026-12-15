#!/usr/bin/env node
/**
 * Deterministic companion sync for SETUP_PI.md Steps 7-9.
 *
 * Default mode is a read-only dry-run (--check) that prints a JSON plan without
 * modifying any file. Pass --apply to back up and apply safe updates:
 * - Step 7: stages and patches Pi's bundled examples/extensions/subagent/ into
 *   $AGENT_DIR/extensions/subagent/, skipping symlinks, unmanaged extensions,
 *   invalid markers, and locally hand-edited managed copies.
 * - Step 8: installs or upgrades the sole official coding subagent template
 *   (codex.md for GPT-6.3-Astra medium) and safely backs up and removes unmodified
 *   retired official templates (fable.md, mythos.md), never overwriting or deleting
 *   user-customized or symlinked agent files.
 * - Step 9: inspects existing $AGENT_DIR/models.json entries first (upgrading
 *   unmodified stale official entries in place, preserving customized entries
 *   and skipping symlinked models.json), and installs missing entries unless
 *   skipped because Pi already provides them or --upgrade-only is set.
 *   (--include-mythos registers anthropic/claude-mythos-5-2 in models.json for
 *   main Pi sessions only; it never installs a coding subagent.)
 *
 * Usage:
 *   node docs/pi-setup/sync-pi-setup.mjs \
 *     [--agent-dir /path/to/.pi/agent] \
 *     [--pi-package /path/to/@earendil-works/pi-coding-agent] \
 *     [--include-mythos] \
 *     [--skip-astra-model] \
 *     [--skip-mythos-model] \
 *     [--upgrade-only] \
 *     [--check | --apply]
 */

import { spawnSync } from "node:child_process";
import * as crypto from "node:crypto";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { fileURLToPath } from "node:url";
import {
	COMPANION_MANIFEST,
	SETUP_STATE_FILENAME,
	SUBAGENT_MARKER_FILENAME,
	canonicalJsonStringify,
	defaultRepoDir,
	expandTilde,
	inspectCompanionDrift,
	listUpstreamSubagentTsFiles,
	normalizeText,
	readSetupState,
	resolvePiPackageInfo,
	sha256CanonicalJson,
	sha256FileNormalized,
	sha256Text,
} from "../../pi/companion-drift.mjs";

function formatTimestamp(date = new Date()) {
	const pad = (n) => String(n).padStart(2, "0");
	return (
		`${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}-` +
		`${pad(date.getHours())}${pad(date.getMinutes())}${pad(date.getSeconds())}`
	);
}

function isPlainObject(value) {
	return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

function atomicWriteFile(targetPath, content) {
	const dir = path.dirname(targetPath);
	fs.mkdirSync(dir, { recursive: true });
	let existingMode = null;
	try {
		const stat = fs.lstatSync(targetPath);
		if (stat.isSymbolicLink()) {
			throw new Error(`Refusing to overwrite symlink at ${targetPath}`);
		}
		existingMode = stat.mode & 0o777;
	} catch (error) {
		if (!error || error.code !== "ENOENT") throw error;
	}
	// Temp file lives beside target (same filesystem) with a dot prefix and .part suffix
	// so Pi never auto-discovers it as a .md agent or .ts/.js extension.
	const tmpPath = path.join(
		dir,
		`.tmp-ping-expert-${process.pid}-${crypto.randomBytes(6).toString("hex")}.part`,
	);
	try {
		fs.writeFileSync(tmpPath, content, {
			encoding: "utf8",
			...(existingMode !== null ? { mode: existingMode } : {}),
		});
		if (existingMode !== null) {
			fs.chmodSync(tmpPath, existingMode);
		}
		fs.renameSync(tmpPath, targetPath);
	} catch (error) {
		try {
			fs.unlinkSync(tmpPath);
		} catch {
			// Ignore cleanup errors.
		}
		throw error;
	}
}

function copyDirToBackup(srcDir, backupPath) {
	fs.mkdirSync(path.dirname(backupPath), { recursive: true });
	try {
		fs.renameSync(srcDir, backupPath);
		return "renamed";
	} catch (error) {
		if (!error || error.code !== "EXDEV") throw error;
	}
	fs.cpSync(srcDir, backupPath, { recursive: true });
	fs.rmSync(srcDir, { recursive: true, force: true });
	return "copied";
}

function restoreDirFromBackup(backupPath, targetDir) {
	try {
		fs.renameSync(backupPath, targetDir);
		return;
	} catch (error) {
		if (!error || error.code !== "EXDEV") throw error;
	}
	fs.cpSync(backupPath, targetDir, { recursive: true });
	fs.rmSync(backupPath, { recursive: true, force: true });
}

export function parseArgs(argv) {
	const opts = {
		agentDir: path.resolve(expandTilde(process.env.PI_CODING_AGENT_DIR || "~/.pi/agent")),
		piPackageDir: undefined,
		repoDir: defaultRepoDir(),
		includeMythos: false,
		skipAstraModel: false,
		skipMythosModel: false,
		skipSubagent: false,
		skipAgents: false,
		skipModels: false,
		upgradeOnly: false,
		apply: false,
	};
	const valueFlags = new Set(["--agent-dir", "--pi-package", "--repo-dir"]);
	const boolFlags = new Set([
		"--include-mythos",
		"--skip-astra-model",
		"--skip-mythos-model",
		"--skip-subagent",
		"--skip-agents",
		"--skip-models",
		"--upgrade-only",
		"--apply",
		"--check",
		"--dry-run",
	]);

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
				// Preserve empty string explicitly so invalid --pi-package "" fails instead of resolving cwd.
				opts.piPackageDir = value.trim() ? path.resolve(expandTilde(value)) : "";
			}
		} else if (boolFlags.has(flag)) {
			if (inlineValue !== undefined) {
				return { ok: false, error: `Flag ${flag} does not accept a value` };
			}
			if (flag === "--include-mythos") opts.includeMythos = true;
			else if (flag === "--skip-astra-model") opts.skipAstraModel = true;
			else if (flag === "--skip-mythos-model") opts.skipMythosModel = true;
			else if (flag === "--skip-subagent") opts.skipSubagent = true;
			else if (flag === "--skip-agents") opts.skipAgents = true;
			else if (flag === "--skip-models") opts.skipModels = true;
			else if (flag === "--upgrade-only") opts.upgradeOnly = true;
			else if (flag === "--apply") opts.apply = true;
			else if (flag === "--check" || flag === "--dry-run") opts.apply = false;
		} else {
			return { ok: false, error: `Unknown argument: ${rawArg}` };
		}
	}
	return { ok: true, opts };
}

function buildSanitizedGitEnv(stageDir) {
	const env = { ...process.env };
	delete env.GIT_DIR;
	delete env.GIT_WORK_TREE;
	delete env.GIT_INDEX_FILE;
	delete env.GIT_COMMON_DIR;
	env.GIT_CEILING_DIRECTORIES = path.dirname(stageDir);
	return env;
}

function syncSubagentStep(opts, drift, docsPiSetupDir, ensureBackupDir, nextState, warnings, errors) {
	const inspected = drift.subagent;
	if (opts.skipSubagent) {
		return { action: "skipped-by-flag", status: inspected.status };
	}
	if (inspected.status === "symlink") {
		warnings.push("extensions/subagent is a symlink; skipped Step 7 to avoid patching Pi's installation.");
		return { action: "skip-symlink", status: inspected.status };
	}
	if (inspected.status === "unmanaged") {
		warnings.push("extensions/subagent exists without .managed-by-ping-expert-setup; skipped Step 7.");
		return { action: "skip-unmanaged", status: inspected.status };
	}
	if (inspected.status === "invalid-marker") {
		const msg = `extensions/subagent has an invalid ${SUBAGENT_MARKER_FILENAME} (${inspected.markerError}); skipped to avoid overwriting unverified files. Inspect or move extensions/subagent manually.`;
		errors.push(msg);
		return { action: "error-invalid-marker", status: inspected.status, error: msg };
	}
	if (inspected.status === "customized") {
		warnings.push(
			`extensions/subagent has locally modified or extra file(s) (${inspected.installedModifiedFiles.join(", ")}); skipped Step 7 to preserve your edits.`,
		);
		return {
			action: "skip-customized",
			status: inspected.status,
			modifiedFiles: inspected.installedModifiedFiles,
			reasons: inspected.reasons,
		};
	}
	if (opts.upgradeOnly && inspected.status === "missing") {
		return { action: "skip-upgrade-only", status: inspected.status };
	}

	const piPkg = resolvePiPackageInfo({
		agentDir: opts.agentDir,
		piPackageDir: opts.piPackageDir,
	});
	if (!piPkg) {
		const msg =
			opts.piPackageDir !== undefined
				? `Invalid --pi-package path (${JSON.stringify(opts.piPackageDir)}): expected @earendil-works/pi-coding-agent with examples/extensions/subagent/index.ts.`
				: "Could not locate Pi's @earendil-works/pi-coding-agent examples/extensions/subagent; pass --pi-package.";
		errors.push(msg);
		return { action: "error-no-pi-package", status: inspected.status, error: msg };
	}

	if (inspected.status === "up-to-date" && !inspected.upstreamUnknown) {
		if (opts.apply) delete nextState.failed_patch;
		return {
			action: "up-to-date",
			status: inspected.status,
			piVersionDiffers: inspected.piVersionDiffers,
			installedPiVersion: inspected.installedPiVersion,
			currentPiVersion: inspected.currentPiVersion,
			untestedBase: inspected.untestedBase,
		};
	}

	const patchPath = path.join(docsPiSetupDir, COMPANION_MANIFEST.patchFile);
	const companionPath = path.join(docsPiSetupDir, COMPANION_MANIFEST.companionFile);
	if (!fs.existsSync(patchPath) || !fs.existsSync(companionPath)) {
		const msg = `Missing companion assets in ${docsPiSetupDir}.`;
		errors.push(msg);
		return { action: "error-missing-assets", status: inspected.status, error: msg };
	}

	const upstreamFileNames = listUpstreamSubagentTsFiles(piPkg.subagentExampleDir);
	if (!upstreamFileNames.includes("index.ts") || !upstreamFileNames.includes("agents.ts")) {
		const msg = `Pi package at ${piPkg.dir} lacks required examples/extensions/subagent/{index,agents}.ts.`;
		errors.push(msg);
		return { action: "error-no-pi-package", status: inspected.status, error: msg };
	}

	const stageDir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "ping-expert-subagent-")));
	const patchTemp = path.join(
		fs.realpathSync(os.tmpdir()),
		`ping-expert-patch-${process.pid}-${crypto.randomBytes(6).toString("hex")}.patch`,
	);
	let preparedOnDest = null;
	try {
		const upstreamFiles = {};
		for (const fileName of upstreamFileNames) {
			const src = path.join(piPkg.subagentExampleDir, fileName);
			const normalized = normalizeText(fs.readFileSync(src, "utf8"));
			upstreamFiles[fileName] = sha256Text(normalized);
			const dst = path.join(stageDir, fileName);
			fs.writeFileSync(dst, normalized, { encoding: "utf8", mode: 0o644 });
		}
		const companionNormalized = normalizeText(fs.readFileSync(companionPath, "utf8"));
		const companionSha = sha256Text(companionNormalized);
		fs.writeFileSync(path.join(stageDir, COMPANION_MANIFEST.companionFile), companionNormalized, {
			encoding: "utf8",
			mode: 0o644,
		});

		const patchNormalized = normalizeText(fs.readFileSync(patchPath, "utf8"));
		const patchSha = sha256Text(patchNormalized);
		fs.writeFileSync(patchTemp, patchNormalized, { encoding: "utf8", mode: 0o644 });

		const untestedBase =
			upstreamFiles["index.ts"] !== COMPANION_MANIFEST.testedUpstreamIndexSha256 ||
			upstreamFiles["agents.ts"] !== COMPANION_MANIFEST.testedUpstreamAgentsSha256;

		const gitEnv = buildSanitizedGitEnv(stageDir);
		const checkRes = spawnSync("git", ["apply", "--check", patchTemp], {
			cwd: stageDir,
			env: gitEnv,
			encoding: "utf8",
		});
		if (checkRes.error && checkRes.error.code === "ENOENT") {
			const msg = "git is required to apply the subagent patch but was not found on PATH.";
			errors.push(msg);
			return { action: "error-git-missing", status: inspected.status, error: msg };
		}
		if (checkRes.status !== 0) {
			const detail = (checkRes.stderr || checkRes.stdout || checkRes.error?.message || "git apply --check failed").trim();
			const msg = `Patch ${COMPANION_MANIFEST.patchFile} does not apply cleanly to Pi ${piPkg.version || "unknown"}: ${detail}`;
			errors.push(msg);
			if (opts.apply) {
				nextState.failed_patch = {
					upstream_index_sha256: upstreamFiles["index.ts"],
					patch_sha256: patchSha,
				};
			}
			return {
				action: "error-patch-failed",
				status: inspected.status,
				piVersion: piPkg.version,
				untestedBase,
				error: msg,
			};
		}

		const action = inspected.status === "missing" ? "install" : "upgrade";
		if (!opts.apply) {
			if (untestedBase) {
				warnings.push(
					`Pi ${piPkg.version || "unknown"} bundled subagent differs from the tested 1.9.0 / 1.10.0 base (untested_base=true), though the patch applies cleanly.`,
				);
			}
			return {
				action,
				applied: false,
				status: inspected.status,
				reasons: inspected.reasons,
				piVersion: piPkg.version,
				untestedBase,
			};
		}

		const applyRes = spawnSync("git", ["apply", patchTemp], {
			cwd: stageDir,
			env: gitEnv,
			encoding: "utf8",
		});
		if (applyRes.status !== 0) {
			const detail = (applyRes.stderr || applyRes.stdout || applyRes.error?.message || "git apply failed").trim();
			const msg = `git apply failed for ${COMPANION_MANIFEST.patchFile}: ${detail}`;
			errors.push(msg);
			return { action: "error-patch-failed", status: inspected.status, error: msg };
		}

		const patchedIndex = fs.readFileSync(path.join(stageDir, "index.ts"), "utf8");
		if (!patchedIndex.includes("subagent-companion")) {
			const msg = "Patched index.ts does not reference subagent-companion; aborting.";
			errors.push(msg);
			return { action: "error-patch-failed", status: inspected.status, error: msg };
		}

		const installedFiles = {};
		for (const fileName of [...upstreamFileNames, COMPANION_MANIFEST.companionFile].sort()) {
			const fileSha = sha256FileNormalized(path.join(stageDir, fileName));
			if (fileSha) installedFiles[fileName] = fileSha;
		}

		const marker = {
			pi_version: piPkg.version || "unknown",
			upstream_index_sha256: upstreamFiles["index.ts"],
			upstream_agents_sha256: upstreamFiles["agents.ts"],
			upstream_files: upstreamFiles,
			installed_files: installedFiles,
			untested_base: untestedBase,
			patch_file: COMPANION_MANIFEST.patchFile,
			patch_sha256: patchSha,
			companion_sha256: companionSha,
		};
		fs.writeFileSync(
			path.join(stageDir, SUBAGENT_MARKER_FILENAME),
			`${JSON.stringify(marker, null, 2)}\n`,
			{ encoding: "utf8", mode: 0o644 },
		);

		const targetDir = inspected.dir;
		const extensionsParent = path.dirname(targetDir);
		fs.mkdirSync(opts.agentDir, { recursive: true });
		fs.mkdirSync(extensionsParent, { recursive: true });

		// Verify $AGENT_DIR and $AGENT_DIR/extensions share one filesystem before mutating anything,
		// then copy into $AGENT_DIR root (outside extensions/) FIRST while live subagent stays intact.
		const agentStat = fs.statSync(opts.agentDir);
		const extParentStat = fs.statSync(extensionsParent);
		if (agentStat.dev !== extParentStat.dev) {
			const msg = `extensions/ (${extensionsParent}) is on a different filesystem from ${opts.agentDir}; refusing unsafe cross-device swap.`;
			errors.push(msg);
			return { action: "error-cross-device", status: inspected.status, error: msg };
		}

		preparedOnDest = path.join(
			opts.agentDir,
			`.tmp-ping-expert-subagent-${process.pid}-${crypto.randomBytes(6).toString("hex")}`,
		);
		fs.cpSync(stageDir, preparedOnDest, { recursive: true });

		let backupPath = null;
		if (fs.existsSync(targetDir)) {
			const backupDir = ensureBackupDir();
			backupPath = path.join(backupDir, "subagent");
			copyDirToBackup(targetDir, backupPath);
		}
		try {
			fs.renameSync(preparedOnDest, targetDir);
			preparedOnDest = null;
		} catch (swapError) {
			if (backupPath && fs.existsSync(backupPath) && !fs.existsSync(targetDir)) {
				try {
					restoreDirFromBackup(backupPath, targetDir);
				} catch {
					// Best-effort restore.
				}
			}
			throw swapError;
		}

		delete nextState.failed_patch;

		if (untestedBase) {
			warnings.push(
				`Pi ${piPkg.version || "unknown"} bundled subagent differs from the tested 1.9.0 / 1.10.0 base (untested_base=true); verify with verify-pi-setup.mjs.`,
			);
		}
		return {
			action,
			applied: true,
			status: "up-to-date",
			reasons: inspected.reasons,
			piVersion: piPkg.version,
			untestedBase,
			backupPath,
		};
	} finally {
		if (preparedOnDest) {
			try {
				fs.rmSync(preparedOnDest, { recursive: true, force: true });
			} catch {
				// Ignore cleanup errors.
			}
		}
		try {
			fs.rmSync(stageDir, { recursive: true, force: true });
		} catch {
			// Ignore cleanup errors.
		}
		try {
			fs.unlinkSync(patchTemp);
		} catch {
			// Ignore cleanup errors.
		}
	}
}

function restoreStagedWithoutClobber(stagedPath, targetPath) {
	try {
		fs.linkSync(stagedPath, targetPath);
		try {
			fs.unlinkSync(stagedPath);
		} catch {
			// Target is restored even if removing the duplicate link fails.
		}
		return { restored: true, existsConflict: false };
	} catch (error) {
		if (error && error.code === "EEXIST") {
			return { restored: false, existsConflict: true };
		}
		return { restored: false, existsConflict: false, error };
	}
}

function syncAgentsStep(opts, drift, docsPiSetupDir, ensureBackupDir, nextState, warnings, errors) {
	if (opts.skipAgents) {
		return { action: "skipped-by-flag", items: {}, retired: {} };
	}
	const items = {};
	const retired = {};
	for (const [file, info] of Object.entries(COMPANION_MANIFEST.agents)) {
		const inspected = drift.agents[file];
		const templatePath = path.join(docsPiSetupDir, "agents", file);
		if (!fs.existsSync(templatePath)) {
			const msg = `Missing agent template: ${templatePath}`;
			errors.push(msg);
			items[file] = { action: "error-missing-template", error: msg };
			continue;
		}
		const templateRaw = normalizeText(fs.readFileSync(templatePath, "utf8"));
		const templateSha = sha256Text(templateRaw);
		const isOfficialTemplate = templateSha === info.currentSha256;

		if (inspected.status === "symlink") {
			warnings.push(
				inspected.brokenSymlink
					? `agents/${file} is a broken symlink; left untouched.`
					: inspected.deprecatedModel
						? `agents/${file} is a symlink and still uses deprecated model ${inspected.deprecatedModel} (template uses ${info.currentModel}); left untouched.`
						: `agents/${file} is a symlink; left untouched.`,
			);
			items[file] = {
				action: "skip-symlink",
				applied: false,
				brokenSymlink: inspected.brokenSymlink,
				model: inspected.modelSpec,
				deprecatedModel: inspected.deprecatedModel,
			};
			continue;
		}

		if (!info.required && !opts.includeMythos && !inspected.exists) {
			items[file] = { action: "skip-opt-in", status: "missing" };
			continue;
		}

		if (inspected.status === "missing") {
			if (opts.upgradeOnly) {
				items[file] = { action: "skip-upgrade-only", applied: false, status: "missing" };
				continue;
			}
			if (opts.apply) {
				atomicWriteFile(inspected.path, templateRaw);
				if (isOfficialTemplate) nextState.agent_templates[file] = templateSha;
			}
			items[file] = { action: "install", applied: opts.apply, model: info.currentModel };
		} else if (inspected.status === "up-to-date") {
			if (opts.apply && isOfficialTemplate) {
				nextState.agent_templates[file] = templateSha;
			}
			items[file] = { action: "up-to-date", applied: false, model: info.currentModel };
		} else if (inspected.status === "stale-official") {
			let backupPath = null;
			if (opts.apply) {
				const backupDir = ensureBackupDir();
				backupPath = path.join(backupDir, "agents", file);
				fs.mkdirSync(path.dirname(backupPath), { recursive: true });
				fs.copyFileSync(inspected.path, backupPath);
				atomicWriteFile(inspected.path, templateRaw);
				if (isOfficialTemplate) nextState.agent_templates[file] = templateSha;
			}
			items[file] = {
				action: "upgrade",
				applied: opts.apply,
				fromModel: inspected.modelSpec,
				toModel: info.currentModel,
				backupPath,
			};
		} else if (inspected.status === "customized") {
			if (opts.apply) {
				delete nextState.agent_templates[file];
			}
			if (inspected.deprecatedModel) {
				warnings.push(
					`agents/${file} is customized and still uses deprecated model ${inspected.deprecatedModel} (current template uses ${info.currentModel}); left untouched.`,
				);
			} else if (inspected.modelDiffersFromTemplate) {
				warnings.push(
					`agents/${file} is customized (uses ${inspected.modelSpec}; template uses ${info.currentModel}); left untouched.`,
				);
			} else {
				warnings.push(`agents/${file} is customized; left untouched.`);
			}
			items[file] = {
				action: "skip-customized",
				applied: false,
				model: inspected.modelSpec,
				templateModel: info.currentModel,
				deprecatedModel: inspected.deprecatedModel,
			};
		} else {
			const msg = `Could not read agents/${file}: ${inspected.frontmatterError || "unreadable"}`;
			errors.push(msg);
			items[file] = { action: "error-unreadable", error: msg };
		}
	}

	for (const [file, info] of Object.entries(COMPANION_MANIFEST.retiredAgents)) {
		const inspected = drift.retiredAgents[file];
		if (!inspected || !inspected.exists) {
			if (opts.apply) {
				delete nextState.agent_templates[file];
			}
			retired[file] = { action: "absent", applied: false };
			continue;
		}
		if (inspected.status === "symlink") {
			warnings.push(
				inspected.brokenSymlink
					? `agents/${file} is a broken symlink (retired coding subagent); left untouched. Remove manually if unwanted.`
					: inspected.parentSymlink
						? `agents/ is a symlink; left retired agents/${file} untouched. Remove manually if unwanted.`
						: `agents/${file} is a symlink (retired coding subagent); left untouched. Remove manually if unwanted.`,
			);
			retired[file] = {
				action: "skip-symlink",
				applied: false,
				brokenSymlink: inspected.brokenSymlink,
				parentSymlink: inspected.parentSymlink,
			};
			continue;
		}
		if (inspected.status === "customized") {
			if (opts.apply) {
				delete nextState.agent_templates[file];
			}
			warnings.push(
				`agents/${file} is customized (retired official coding subagent); left untouched. Remove manually if you only want Astra (codex).`,
			);
			retired[file] = { action: "skip-customized", applied: false, reason: info.reason };
			continue;
		}
		if (inspected.status === "retired-official") {
			if (!opts.apply) {
				retired[file] = { action: "remove-retired", applied: false, reason: info.reason };
				continue;
			}
			const officialSet = new Set(info.sha256s);
			let stagedPath = null;
			try {
				const agentsDir = path.dirname(inspected.path);
				const parentStat = fs.lstatSync(agentsDir);
				if (parentStat.isSymbolicLink() || !parentStat.isDirectory()) {
					warnings.push(`agents/ is not a regular directory; left retired agents/${file} untouched.`);
					retired[file] = { action: "skip-symlink", applied: false, parentSymlink: parentStat.isSymbolicLink() };
					continue;
				}
				const targetStat = fs.lstatSync(inspected.path);
				if (targetStat.isSymbolicLink() || !targetStat.isFile()) {
					warnings.push(`agents/${file} is no longer a regular file; left untouched.`);
					retired[file] = { action: "skip-symlink", applied: false, isSymlink: targetStat.isSymbolicLink() };
					continue;
				}
				const preSha = sha256Text(fs.readFileSync(inspected.path, "utf8"));
				if (!officialSet.has(preSha)) {
					warnings.push(`agents/${file} changed before removal and no longer matches an official retired template; left untouched.`);
					retired[file] = { action: "skip-customized", applied: false, reason: info.reason };
					continue;
				}
				// Atomically stage on the same filesystem BEFORE copying to backup so a concurrent
				// replacement at agents/<file> can never be unlinked after verification.
				const candidateStage = path.join(
					agentsDir,
					`.tmp-ping-expert-retire-${process.pid}-${crypto.randomBytes(6).toString("hex")}.part`,
				);
				fs.renameSync(inspected.path, candidateStage);
				stagedPath = candidateStage;

				const stagedStat = fs.lstatSync(stagedPath);
				if (stagedStat.isSymbolicLink() || !stagedStat.isFile()) {
					const restore = restoreStagedWithoutClobber(stagedPath, inspected.path);
					if (restore.restored) {
						stagedPath = null;
					}
					warnings.push(
						stagedPath && fs.existsSync(stagedPath)
							? `agents/${file} is no longer a regular file; staged copy preserved at ${stagedPath}.`
							: `agents/${file} is no longer a regular file; left untouched.`,
					);
					retired[file] = { action: "skip-symlink", applied: false, isSymlink: stagedStat.isSymbolicLink() };
					continue;
				}
				const stagedRaw = fs.readFileSync(stagedPath, "utf8");
				const stagedSha = sha256Text(stagedRaw);
				if (!officialSet.has(stagedSha)) {
					const restore = restoreStagedWithoutClobber(stagedPath, inspected.path);
					if (restore.restored) {
						stagedPath = null;
						warnings.push(`agents/${file} changed before removal and no longer matches an official retired template; restored untouched.`);
					} else {
						const backupDir = ensureBackupDir();
						const preservedPath = path.join(backupDir, "agents", `${file}.concurrent-edit`);
						fs.mkdirSync(path.dirname(preservedPath), { recursive: true });
						fs.writeFileSync(preservedPath, stagedRaw, {
							encoding: "utf8",
							mode: stagedStat.mode & 0o777,
							flag: "wx",
						});
						fs.unlinkSync(stagedPath);
						stagedPath = null;
						warnings.push(`agents/${file} changed concurrently during removal; preserved prior edit at ${preservedPath}.`);
					}
					retired[file] = { action: "skip-customized", applied: false, reason: info.reason };
					continue;
				}

				const backupDir = ensureBackupDir();
				const backupPath = path.join(backupDir, "agents", file);
				fs.mkdirSync(path.dirname(backupPath), { recursive: true });
				fs.writeFileSync(backupPath, stagedRaw, {
					encoding: "utf8",
					mode: stagedStat.mode & 0o777,
					flag: "wx",
				});
				const verifiedBackupSha = sha256FileNormalized(backupPath);
				if (verifiedBackupSha !== stagedSha) {
					throw new Error(`Backup verification failed for retired agents/${file}`);
				}
				fs.unlinkSync(stagedPath);
				stagedPath = null;
				delete nextState.agent_templates[file];
				retired[file] = { action: "remove-retired", applied: true, backupPath, reason: info.reason };
			} catch (error) {
				if (stagedPath && fs.existsSync(stagedPath)) {
					const restore = restoreStagedWithoutClobber(stagedPath, inspected.path);
					if (restore.restored) {
						stagedPath = null;
					}
				}
				const stagedNote =
					stagedPath && fs.existsSync(stagedPath) ? ` (staged copy preserved at ${stagedPath})` : "";
				const msg = `Failed to back up and remove retired agents/${file}: ${error instanceof Error ? error.message : String(error)}${stagedNote}`;
				errors.push(msg);
				retired[file] = { action: "error-remove-retired", applied: false, error: msg };
			}
			continue;
		}
		const msg = `Could not inspect retired agents/${file}: ${inspected.error || "unreadable"}`;
		errors.push(msg);
		retired[file] = { action: "error-unreadable", applied: false, error: msg };
	}

	const agentsDir = path.join(opts.agentDir, "agents");
	try {
		const dirStat = fs.lstatSync(agentsDir);
		if (!dirStat.isSymbolicLink() && dirStat.isDirectory()) {
			const orphans = fs
				.readdirSync(agentsDir)
				.filter((name) => name.startsWith(".tmp-ping-expert-retire-") && name.endsWith(".part"))
				.sort();
			if (orphans.length > 0) {
				warnings.push(
					`Found leftover retired-agent staging file(s) in agents/ (${orphans.join(", ")}); inspect or remove manually.`,
				);
			}
		}
	} catch {
		// agents/ does not exist or is unreadable; nothing to warn.
	}

	return { items, retired };
}

function syncModelsStep(opts, drift, docsPiSetupDir, ensureBackupDir, nextState, warnings, errors) {
	if (opts.skipModels) {
		return { action: "skipped-by-flag", items: {} };
	}
	const modelsPath = drift.models.path;
	if (drift.models.isSymlink) {
		warnings.push(
			drift.models.brokenSymlink
				? "models.json is a broken symlink; left untouched."
				: "models.json is a symlink; left untouched.",
		);
		return {
			action: "skip-symlink",
			path: modelsPath,
			mutated: false,
			applied: false,
			brokenSymlink: drift.models.brokenSymlink,
			items: {},
		};
	}
	if (drift.models.parseError) {
		const msg = `models.json is malformed (${drift.models.parseError}); left untouched.`;
		errors.push(msg);
		return { action: "error-malformed-json", error: msg, items: {} };
	}

	let doc;
	const existedBefore = drift.models.exists;
	if (existedBefore) {
		doc = JSON.parse(fs.readFileSync(modelsPath, "utf8").replace(/^\uFEFF/, ""));
	} else {
		doc = {
			$schema: "https://pi.dev/schemas/models.schema.json",
			providers: {},
		};
	}

	const items = {};
	const pendingStateSet = {};
	const pendingStateDelete = [];
	const pendingAppliedKeys = [];
	let mutated = false;
	let structureError = null;

	for (const [key, info] of Object.entries(COMPANION_MANIFEST.models)) {
		const inspected = drift.models.entries[key];
		const templatePath = path.join(docsPiSetupDir, info.file);
		if (!fs.existsSync(templatePath)) {
			const msg = `Missing model template: ${templatePath}`;
			errors.push(msg);
			items[key] = { action: "error-missing-template", error: msg };
			continue;
		}
		const templateObj = JSON.parse(fs.readFileSync(templatePath, "utf8").replace(/^\uFEFF/, ""));
		const templateSha = sha256CanonicalJson(templateObj);
		const isOfficialTemplate = templateSha === info.currentCanonicalSha256;
		const isAstra = key === "openai-codex/gpt-6.3-astra";
		const isMythos = key === "anthropic/claude-mythos-5-2";

		// Inspect existing entry FIRST so stale official entries are upgraded even when
		// pi --list-models includes the model via the existing models.json entry.
		if (inspected.status === "up-to-date") {
			if (isOfficialTemplate) pendingStateSet[key] = templateSha;
			items[key] = { action: "up-to-date", applied: false };
			continue;
		}
		if (inspected.status === "customized") {
			pendingStateDelete.push(key);
			warnings.push(`models.json entry ${key} is customized; left untouched.`);
			items[key] = { action: "skip-customized", applied: false };
			continue;
		}
		if (inspected.status === "stale-official") {
			const list = doc.providers?.[info.provider]?.models;
			const idx = Array.isArray(list)
				? list.findIndex((m) => isPlainObject(m) && m.id === info.id)
				: -1;
			if (idx === -1) {
				structureError = `Could not locate existing ${key} entry in models.json for upgrade.`;
				errors.push(structureError);
				items[key] = { action: "error-structure", error: structureError };
				continue;
			}
			list[idx] = templateObj;
			mutated = true;
			if (isOfficialTemplate) pendingStateSet[key] = templateSha;
			pendingAppliedKeys.push(key);
			items[key] = { action: "upgrade", applied: false };
			continue;
		}

		// Entry is absent from models.json
		if (opts.upgradeOnly) {
			items[key] = { action: "skip-upgrade-only", applied: false };
			continue;
		}
		if (isMythos && !opts.includeMythos) {
			items[key] = { action: "skip-opt-in", applied: false };
			continue;
		}
		if ((isAstra && opts.skipAstraModel) || (isMythos && opts.skipMythosModel)) {
			items[key] = { action: "skip-builtin", applied: false };
			continue;
		}

		if (doc.providers === undefined) {
			doc.providers = {};
		}
		if (!isPlainObject(doc.providers)) {
			structureError = "models.json providers field is not a JSON object.";
			errors.push(structureError);
			items[key] = { action: "error-structure", error: structureError };
			continue;
		}
		if (doc.providers[info.provider] === undefined) {
			// Minimal provider entry: never add baseUrl/api/apiKey so Pi merges into built-in catalog.
			doc.providers[info.provider] = { models: [] };
		}
		const prov = doc.providers[info.provider];
		if (!isPlainObject(prov)) {
			structureError = `models.json providers["${info.provider}"] is not a JSON object.`;
			errors.push(structureError);
			items[key] = { action: "error-structure", error: structureError };
			continue;
		}
		if (prov.models === undefined) {
			prov.models = [];
		}
		if (!Array.isArray(prov.models)) {
			structureError = `models.json providers["${info.provider}"].models is not a JSON array.`;
			errors.push(structureError);
			items[key] = { action: "error-structure", error: structureError };
			continue;
		}
		prov.models.push(templateObj);
		mutated = true;
		if (isOfficialTemplate) pendingStateSet[key] = templateSha;
		pendingAppliedKeys.push(key);
		items[key] = { action: "install", applied: false };
	}

	let backupPath = null;
	let applied = false;
	if (!structureError && opts.apply) {
		if (mutated) {
			if (existedBefore) {
				const backupDir = ensureBackupDir();
				backupPath = path.join(backupDir, "models.json");
				fs.copyFileSync(modelsPath, backupPath);
			}
			const serialized = `${JSON.stringify(doc, null, 2)}\n`;
			atomicWriteFile(modelsPath, serialized);
			// Re-parse written file to confirm valid JSON before recording state.
			JSON.parse(fs.readFileSync(modelsPath, "utf8"));
			applied = true;
			for (const key of pendingAppliedKeys) {
				items[key].applied = true;
			}
		}
		for (const [key, sha] of Object.entries(pendingStateSet)) {
			nextState.model_entries[key] = sha;
		}
		for (const key of pendingStateDelete) {
			delete nextState.model_entries[key];
		}
	}

	return {
		path: modelsPath,
		mutated: mutated && !structureError,
		applied,
		backupPath,
		items,
	};
}

export function runSync(rawOptions = {}) {
	const opts = {
		agentDir: path.resolve(expandTilde(rawOptions.agentDir || process.env.PI_CODING_AGENT_DIR || "~/.pi/agent")),
		piPackageDir:
			rawOptions.piPackageDir === undefined
				? undefined
				: rawOptions.piPackageDir
					? path.resolve(expandTilde(rawOptions.piPackageDir))
					: "",
		repoDir: rawOptions.repoDir ? path.resolve(expandTilde(rawOptions.repoDir)) : defaultRepoDir(),
		includeMythos: Boolean(rawOptions.includeMythos),
		skipAstraModel: Boolean(rawOptions.skipAstraModel),
		skipMythosModel: Boolean(rawOptions.skipMythosModel),
		skipSubagent: Boolean(rawOptions.skipSubagent),
		skipAgents: Boolean(rawOptions.skipAgents),
		skipModels: Boolean(rawOptions.skipModels),
		upgradeOnly: Boolean(rawOptions.upgradeOnly),
		apply: Boolean(rawOptions.apply),
	};

	const docsPiSetupDir = path.join(opts.repoDir, "docs", "pi-setup");
	const drift = inspectCompanionDrift({
		agentDir: opts.agentDir,
		repoDir: opts.repoDir,
		piPackageDir: opts.piPackageDir,
	});

	const stateInfo = readSetupState(opts.agentDir);
	const warnings = [];
	const errors = [];

	if (stateInfo.error) {
		warnings.push(`${SETUP_STATE_FILENAME} is invalid or unsupported (${stateInfo.error}); leaving state file untouched.`);
	}

	const existingState = stateInfo.state || {};
	const nextState = {
		version: 1,
		agent_templates: {
			...(isPlainObject(existingState.agent_templates) ? existingState.agent_templates : {}),
		},
		model_entries: {
			...(isPlainObject(existingState.model_entries) ? existingState.model_entries : {}),
		},
		...(isPlainObject(existingState.failed_patch) ? { failed_patch: existingState.failed_patch } : {}),
	};

	let backupDir = null;
	const ensureBackupDir = () => {
		if (!backupDir) {
			const base = path.join(opts.agentDir, "backups", `ping-expert-setup-${formatTimestamp()}`);
			let candidate = base;
			let suffix = 1;
			while (fs.existsSync(candidate)) {
				candidate = `${base}-${suffix++}`;
			}
			backupDir = candidate;
			fs.mkdirSync(backupDir, { recursive: true });
		}
		return backupDir;
	};

	let subagent;
	try {
		subagent = syncSubagentStep(opts, drift, docsPiSetupDir, ensureBackupDir, nextState, warnings, errors);
	} catch (error) {
		const msg = `Step 7 (subagent) failed: ${error instanceof Error ? error.message : String(error)}`;
		errors.push(msg);
		subagent = { action: "error-exception", error: msg };
	}

	let agents;
	try {
		agents = syncAgentsStep(opts, drift, docsPiSetupDir, ensureBackupDir, nextState, warnings, errors);
	} catch (error) {
		const msg = `Step 8 (agents) failed: ${error instanceof Error ? error.message : String(error)}`;
		errors.push(msg);
		agents = { action: "error-exception", error: msg, items: {} };
	}

	let models;
	try {
		models = syncModelsStep(opts, drift, docsPiSetupDir, ensureBackupDir, nextState, warnings, errors);
	} catch (error) {
		const msg = `Step 9 (models) failed: ${error instanceof Error ? error.message : String(error)}`;
		errors.push(msg);
		models = { action: "error-exception", error: msg, items: {} };
	}

	let stateWritten = false;
	if (opts.apply && !stateInfo.error) {
		const hasRecordedEntries =
			Object.keys(nextState.agent_templates).length > 0 ||
			Object.keys(nextState.model_entries).length > 0 ||
			Boolean(nextState.failed_patch);
		const statePath = path.join(opts.agentDir, SETUP_STATE_FILENAME);
		const prevCanonical = stateInfo.exists && stateInfo.state ? canonicalJsonStringify(stateInfo.state) : "";
		const nextCanonical = canonicalJsonStringify(nextState);
		if ((hasRecordedEntries || stateInfo.exists) && prevCanonical !== nextCanonical) {
			try {
				atomicWriteFile(statePath, `${JSON.stringify(nextState, null, 2)}\n`);
				stateWritten = true;
			} catch (error) {
				errors.push(
					`Failed to write ${SETUP_STATE_FILENAME}: ${error instanceof Error ? error.message : String(error)}`,
				);
			}
		}
	}

	return {
		ok: errors.length === 0,
		mode: opts.apply ? "apply" : "check",
		upgradeOnly: opts.upgradeOnly,
		agentDir: opts.agentDir,
		repoDir: opts.repoDir,
		backupDir,
		stateWritten,
		subagent,
		agents,
		models,
		warnings,
		errors,
	};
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
	const parsed = parseArgs(process.argv.slice(2));
	if (!parsed.ok) {
		console.error(JSON.stringify({ ok: false, error: parsed.error }));
		process.exit(2);
	}
	const report = runSync(parsed.opts);
	console.log(JSON.stringify(report, null, 2));
	process.exit(report.ok ? 0 : 1);
}
