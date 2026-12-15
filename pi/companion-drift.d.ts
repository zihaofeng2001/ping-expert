export const SUBAGENT_MARKER_FILENAME: string;
export const SETUP_STATE_FILENAME: string;
export const AGENT_MANAGED_MARKER: string;
export const THINKING_LEVELS: Set<string>;

export interface AgentManifestEntry {
	name: string;
	file: string;
	required: boolean;
	currentSha256: string;
	historySha256s: string[];
	currentModel: string;
	historicalModels: string[];
}

export interface RetiredAgentManifestEntry {
	name: string;
	file: string;
	sha256s: string[];
	reason: string;
}

export interface ModelManifestEntry {
	key: string;
	provider: string;
	id: string;
	file: string;
	required: boolean;
	currentCanonicalSha256: string;
	historyCanonicalSha256s: string[];
}

export interface CompanionManifest {
	testedUpstreamIndexSha256: string;
	testedUpstreamAgentsSha256: string;
	patchFile: string;
	patchSha256: string;
	companionFile: string;
	companionSha256: string;
	agents: Record<string, AgentManifestEntry>;
	retiredAgents: Record<string, RetiredAgentManifestEntry>;
	models: Record<string, ModelManifestEntry>;
}

export const COMPANION_MANIFEST: CompanionManifest;

export interface ParsedModelSpec {
	valid: boolean;
	raw: string;
	provider: string | null;
	exactId: string | null;
	strippedId: string | null;
	thinkingLevel: string | null;
	canonicalBase: string | null;
}

export interface PiPackageInfo {
	dir: string;
	version: string | null;
	subagentExampleDir: string;
}

export interface SubagentInspection {
	dir: string;
	status: "missing" | "symlink" | "unmanaged" | "invalid-marker" | "up-to-date" | "drifted" | "customized";
	managed: boolean;
	marker: Record<string, unknown> | null;
	markerError: string | null;
	patchDrifted: boolean;
	companionDrifted: boolean;
	upstreamIndexDrifted: boolean;
	upstreamAgentsDrifted: boolean;
	upstreamOtherDrifted: string[];
	upstreamIndexSha256: string | null;
	expectedPatchSha256: string;
	upstreamUnknown: boolean;
	installedModifiedFiles: string[];
	missingRequiredFiles: string[];
	piVersionDiffers: boolean;
	installedPiVersion: string | null;
	currentPiVersion: string | null;
	untestedBase: boolean;
	reasons: string[];
}

export interface AgentInspection {
	name: string;
	file: string;
	path: string;
	required: boolean;
	exists: boolean;
	isSymlink: boolean;
	brokenSymlink: boolean;
	status: "missing" | "symlink" | "unreadable" | "up-to-date" | "stale-official" | "customized";
	hasManagedMarker: boolean;
	sha256: string | null;
	expectedSha256: string;
	frontmatterValid: boolean;
	frontmatterError: string | null;
	modelSpec: string | null;
	parsedModel: ParsedModelSpec | null;
	templateModel: string;
	deprecatedModel: string | null;
	modelDiffersFromTemplate: boolean;
}

export interface RetiredAgentInspection {
	name: string;
	file: string;
	path: string;
	exists: boolean;
	isSymlink: boolean;
	brokenSymlink: boolean;
	parentSymlink: boolean;
	status: "absent" | "symlink" | "unreadable" | "retired-official" | "customized";
	hasManagedMarker: boolean;
	sha256: string | null;
	reason: string;
	error: string | null;
}

export interface ModelEntryInspection {
	key: string;
	provider: string;
	id: string;
	file: string;
	required: boolean;
	status: "absent" | "unknown" | "up-to-date" | "stale-official" | "customized";
	canonicalSha256: string | null;
	expectedCanonicalSha256: string;
}

export interface CompanionDriftReport {
	detected: boolean;
	agentDir: string;
	repoDir: string;
	docsAvailable: boolean;
	piPackageDir: string | null;
	piVersion: string | null;
	setupState: { exists: boolean; error: string | null; path: string };
	subagent: SubagentInspection;
	agents: Record<string, AgentInspection>;
	retiredAgents: Record<string, RetiredAgentInspection>;
	models: {
		path: string;
		exists: boolean;
		isSymlink: boolean;
		brokenSymlink: boolean;
		parseError: string | null;
		entries: Record<string, ModelEntryInspection>;
	};
	suppressedFailedPatch: boolean;
	hasAutoSyncableDrift: boolean;
	actionableIssues: string[];
}

export function expandTilde(rawPath: string): string;
export function defaultRepoDir(): string;
export function normalizeText(text: string): string;
export function sha256Text(text: string): string;
export function sha256FileNormalized(filePath: string): string | null;
export function canonicalizeJsonValue(value: unknown): unknown;
export function canonicalJsonStringify(value: unknown): string;
export function sha256CanonicalJson(value: unknown): string;
export function parseFrontmatterModel(markdown: string): { valid: boolean; model: string | null; reason: string | null };
export function splitModelSpec(rawModel: string): ParsedModelSpec;
export function readSetupState(agentDir: string): {
	exists: boolean;
	state: Record<string, unknown> | null;
	error: string | null;
	path: string;
};
export function resolvePiPackageInfo(options?: {
	agentDir?: string;
	processEnv?: NodeJS.ProcessEnv;
	argv1?: string;
	piPackageDir?: string;
	allowPathFallback?: boolean;
}): PiPackageInfo | null;
export function listUpstreamSubagentTsFiles(subagentExampleDir: string): string[];
export function inspectCompanionDrift(options: {
	agentDir: string;
	repoDir?: string;
	piPackageDir?: string;
	processEnv?: NodeJS.ProcessEnv;
	argv1?: string;
	allowPathFallback?: boolean;
}): CompanionDriftReport;
export function formatDriftWarning(report: CompanionDriftReport | null | undefined, repoDir?: string): string | null;
