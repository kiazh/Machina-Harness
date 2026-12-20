// Wire types for the narrow mobile/hosted facade (/api/v1/mobile/*).
// Mirrors packages/contracts/src/mobile.ts plus the hosted extensions.

export type MobileScope =
  | "chat"
  | "approve"
  | "resident:read"
  | "resident:write"
  | "events"
  | "sandbox";

export type ExecutionMode = "ask" | "workspace" | "sandbox" | "full";

export interface MobileSession {
  id: string;
  title: string;
  kind: "resident" | "harness";
  agent: string;
  status: string;
  model: string;
  provider: string;
  lastActivity: string | null;
  parentSessionId: string | null;
  isFork: boolean;
  executionMode: string;
  workspaceRoot?: string;
  harnessPlatform?: string;
  running: boolean;
  activeTurnId: string | null;
  pendingApprovals: number;
  lastEventSeq: number;
  queuedSteering: number;
}

export interface MobileSessionList {
  sessions: MobileSession[];
  residentSessionId: string | null;
}

export interface HistoryEntry {
  role: string;
  content: string;
  tool?: string;
  internal?: boolean;
}

export interface MobileSessionHistory {
  session: MobileSession;
  history: HistoryEntry[];
  cursor: number;
}

export interface MobileTurnAccepted {
  sessionId: string;
  turnId: string;
  cursor: number;
}

export interface MobileTurnEvent {
  sessionId: string;
  seq: number;
  turnId: string;
  type: string;
  payload: Record<string, unknown>;
  createdAt: string | null;
}

export interface ApprovalProposal {
  version?: number;
  workspace_root?: string;
  operation?: string;
  tool?: string;
  argv?: string[];
  shell?: string;
  cwd?: string;
  backend?: string;
  mode?: string;
  targets?: string[];
  capabilities?: string[];
  network?: string[];
  timeout?: number;
  content_digest?: string;
  content_length?: number;
  digest?: string;
}

export interface MobileApproval {
  request_id: string;
  session_id: string;
  turn_id: string | null;
  agent_id: string;
  principal?: string;
  operation: string;
  target: string;
  digest: string;
  status: string;
  consumed?: boolean;
  created_at: number | string;
  proposal_complete?: boolean;
  proposal?: ApprovalProposal | null;
  display?: string | null;
  content_preview?: string;
  durable?: boolean;
}

export interface MobileApprovalResolveResult {
  approval: { requestId: string; status: string };
  event?: Record<string, unknown>;
  continuation?: string | null;
  mobileContinuation?: string;
}

export interface SandboxStatus {
  ready: boolean;
  backend: string;
  state: string;
  reason: string;
  isolation: string;
}

export interface MobileDeviceInfo {
  id: string;
  principal: string;
  label: string;
  scopes: string[];
  createdAt: string | null;
  lastUsedAt: string | null;
  revokedAt: string | null;
  expiresAt?: string | null;
}

export interface MobileMcpServer {
  id: string;
  displayName: string;
  kind: string;
  enabled: boolean;
  transport: string;
  state: string;
  serverName: string;
  error: string;
}

export interface MobileMeta {
  version: string;
  principal: string | null;
  authMethod: string;
  operator: boolean;
  scopes: string[];
  device: MobileDeviceInfo | null;
  modes: { allowed: string[]; default: string };
  sandbox: SandboxStatus;
  workspace: { root: string };
  model: { provider: string; model: string };
  mcp: MobileMcpServer[];
}

export interface MobileResidentStatus {
  sessionId: string;
  name: string | null;
  paused: boolean;
  autonomyMode: string | null;
  sharedMemory: boolean;
  executionMode: string;
  model: string | null;
  provider: string | null;
  pendingApprovals: number;
  turnRunning: boolean;
}

export interface SteerItem {
  id: string;
  text: string;
  retained?: boolean;
}

export interface MobileContextChunk {
  id: string;
  type: string;
  agent: string;
  tokens: number;
  createdAt: string | null;
  preview: string;
}

export interface MobileContextView {
  session: MobileSession;
  chunks: MobileContextChunk[];
  totalTokens: number;
  budget: number;
  goal: string;
}

export interface ArtifactMeta {
  artifact_id: string;
  kind: string;
  status: string;
  session_id: string;
  agent_id: string;
  source_version?: string;
  content_revision?: string;
  summary: string;
  content_bytes: number;
  token_estimate: number;
  complete: boolean;
  upstream_truncated?: boolean;
  stored_truncated?: boolean;
  record_count?: number | null;
  created_at: string | null;
  expires_at?: string | null;
  access_count?: number;
}

export interface PairResult {
  device: MobileDeviceInfo;
  token: string;
}
