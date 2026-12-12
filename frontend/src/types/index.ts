export type WorkflowMode =
  | "legal_position"
  | "doc_review"
  | "doc_draft"
  | "case_law"
  | "ad_compliance"
  | "case_analysis"
  | "revision_diff"
  | "smart_folder_qa";

export interface SmartFolder {
  id: string;
  name: string;
  description: string;
  tags: string[];
  notes_markdown: string;
  doc_count?: number;
  documents?: DocumentRecord[];
  share_links?: ShareLinkRecord[];
  created_at: string;
  updated_at: string;
}

export interface DocumentRecord {
  id: string;
  folder_id: string | null;
  session_id: string | null;
  title: string;
  source_type: "file" | "web_url" | "video_url";
  mime_type: string;
  original_path?: string | null;
  source_url?: string | null;
  is_template: boolean;
  status: "queued" | "processing" | "ready" | "error";
  error_message?: string | null;
  metadata?: Record<string, unknown>;
  created_at: string;
}

export interface ShareLinkRecord {
  id: string;
  folder_id: string;
  access_level: "read" | "qa";
  allow_file_download: boolean;
  expires_at: string | null;
  revoked_at: string | null;
  created_at: string;
  raw_token?: string;
  share_path?: string;
}

export interface CitationItem {
  id: string;
  title: string;
  locator: string;
  quote: string;
  origin: "local_doc" | "web_search" | "web_url" | "video_url" | "builtin_reference" | string;
  document_id?: string | null;
  url?: string | null;
  verified: boolean;
  warning?: string | null;
  source_deleted?: boolean;
}

export interface UnverifiedClaim {
  label: string;
  reason: string;
  kind: string;
}

export interface VerificationData {
  citations: CitationItem[];
  unverified_claims: UnverifiedClaim[];
  grounded_ratio: number;
  web_queries?: string[];
  reindex_required?: boolean;
}

export interface RedlineEditItem {
  id: string;
  anchor_id: string;
  target_quote: string;
  replacement_text: string;
  comment: string;
  risk_level: "high" | "medium" | "low" | string;
  legal_basis: string;
  citations: string[];
  comment_only: boolean;
}

export interface DiffWordToken {
  op: "equal" | "delete" | "insert";
  text: string;
}

export interface DiffChangeItem {
  id: string;
  block_v1: number | null;
  block_v2: number | null;
  change_type: "replaced" | "added" | "removed";
  old_text: string;
  new_text: string;
  word_diff: DiffWordToken[];
  heuristic_risk: "high" | "medium" | "low";
  risk_reasons: string[];
}

export interface RevisionDiffPayload {
  summary: {
    total_blocks_v1: number;
    total_blocks_v2: number;
    unchanged_blocks: number;
    changed_blocks: number;
    high_risk_changes: number;
    medium_risk_changes: number;
    low_risk_changes: number;
  };
  warnings: string[];
  changes: DiffChangeItem[];
}

export interface SessionMessage {
  id: string;
  session_id: string;
  role: "user" | "assistant";
  content_markdown: string;
  request_payload?: Record<string, unknown>;
  structured_result?: Record<string, unknown> | null;
  citations: CitationItem[];
  verification?: VerificationData | null;
  web_queries?: string[];
  model_name?: string;
  created_at: string;
}

export interface SessionSummary {
  id: string;
  mode: WorkflowMode;
  title: string;
  folder_ids: string[];
  model_name: string;
  web_search_enabled: boolean;
  created_at: string;
  updated_at: string;
  messages?: SessionMessage[];
  documents?: DocumentRecord[];
}

export interface ModelPreset {
  id: string;
  label: string;
  model: string;
  num_ctx: number;
  vram_estimate_gb: number;
  ram_estimate_gb: number;
  description: string;
}

export interface AppSettingsPayload {
  settings: {
    active_preset: string;
    default_model: string;
    embedding_model: string;
    vision_model: string;
    whisper_model: string;
    whisper_device: string;
    default_num_ctx: number;
    offline_mode: boolean;
    lan_enabled: boolean;
    ollama_url: string;
    searxng_url: string;
  };
  presets: Record<string, ModelPreset>;
  lan_ips: string[];
  port: number;
  bound_host: string;
  reindex_required: boolean;
  mismatched_chunks: number;
  is_reindexing: boolean;
}

export interface OllamaModelInfo {
  name: string;
  size?: number;
  modified_at?: string;
  capabilities?: string[];
  details?: {
    family?: string;
    parameter_size?: string;
    quantization_level?: string;
  };
}

export interface ModelsStatusPayload {
  health: {
    reachable: boolean;
    version: string | null;
    url?: string | null;
    error: string | null;
  };
  ollama_url?: string;
  installed: OllamaModelInfo[];
  presets: Record<string, ModelPreset>;
}

export interface TestOllamaResult {
  reachable: boolean;
  version: string | null;
  error: string | null;
  latency_ms: number;
  ollama_url: string;
  installed: OllamaModelInfo[];
}
