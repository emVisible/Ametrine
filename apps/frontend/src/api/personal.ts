import { API_BASE } from "./base";
import { apiClient } from "./client";
import useAuthStore from "../stores/useAuthStore";
import type { MemoryPreferences } from "./amy";
import type { E2eeDevice, E2eeSyncItem, E2eeSyncResult } from "../utils/e2eeVault";

export interface PersonalMemoryItem {
  event_id: string;
  phase: "barred" | "labile" | "stable" | "dormant" | "retired";
  strength: number;
  holds: boolean;
  reasons: string[];
  age: number | null;
  actor: string;
  date: string;
  excerpt: string;
}

export interface PersonalMemoryClosed {
  event_id: string;
  status: "retracted" | "expired";
  actor: string;
  date: string;
  excerpt: string;
  closed_at: string;
  reason: string;
}

export interface PersonalMemory {
  today: string;
  counts: Record<string, number>;
  holding: number;
  meter: { unit: string; count: number };
  items: PersonalMemoryItem[];
  closed: PersonalMemoryClosed[];
}

export interface PersonalPeriodDetail extends PersonalPeriod {
  catalog: {
    date: string;
    session: string;
    actor: string;
    kind: string;
    id: string;
    first_line: string;
  }[];
  source_ids: string[];
}

export interface PersonalTrace {
  id: string;
  kind: string;
  actor: string;
  at: string;
  target: string | null;
  reason: string;
}

export interface PersonalAlias {
  alias: string;
  actor: string;
  kind: string;
  evidence_event: string;
  quote: string;
}

export interface PersonalGroup {
  name: string;
  members: string[];
  evidence_event: string;
  quote: string;
}

export interface PersonalOntology {
  counts: { entities: number; relations: number; states: number; events: number };
  entities: { id: string; type: string; label: string; evidence: string[] }[];
  relations: unknown[];
  states: unknown[];
  built_from: Record<string, unknown>;
}

export interface PersonalAliases {
  aliases: PersonalAlias[];
  groups: PersonalGroup[];
  actors: string[];
}

export interface PersonalResolved {
  status: "resolved" | "unresolved" | "scanned";
  text?: string;
  phrases: {
    phrase: string;
    status: string;
    kind?: string;
    labels?: string[];
    reason?: string;
    span?: { start: number; end: number };
  }[];
  resolved: number;
  refused: number;
}

export interface PersonalDecision {
  event_id: string;
  seq: number;
  actor: string;
  at: string;
  marker: string;
  excerpt: string;
  status: "active" | "expired";
}

export interface PersonalBrief {
  text: string;
  words: number;
  limit: number;
  truncated: boolean;
  digest: string;
  verdict: string;
}

export interface PersonalUtteranceResult {
  row: PersonalLedgerRow;
  resolution: { phrases: { phrase: string; status: string; labels?: string[] }[] };
  brief: PersonalBrief;
}

export interface PersonalArchive {
  total: number;
  limit: number;
  offset: number;
  items: PersonalLedgerRow[];
}

export interface PersonalAudit {
  total: number;
  items: PersonalTrace[];
  verdict: string;
  tail: string;
  errors: string[];
}

export interface PersonalNow {
  last_turn: unknown | null;
  last_utterance: {
    event_id: string; seq: number; actor: string; kind: string;
    text: string; at: string;
  } | null;
  standing: { event_id: string; actor: string; marker: string; excerpt: string; at: string }[];
  gap: { days: number | null; hours: number | null; minutes: number | null; label: string };
  note: string;
}

export interface PersonalDay {
  exists: boolean;
  read_only: boolean;
  private_db_opened: boolean;
  day: string;
  is_today: boolean;
  from: string;
  to: string;
  current: string | null;
  total: number;
  segments: {
    key: string;
    label: string;
    anchor: boolean;
    current: boolean;
    count: number;
    items: { seq: number; event_id: string; at: string; actor: string; kind: string; text: string }[];
  }[];
  cards: { id: number; who: string; summary: string; feeling: string }[];
  crystals: { id: number; who: string; kind: string; content: string }[];
  notes: string[];
}

export interface PersonalDigest {
  level: string;
  key: string;
  start: string;
  end: string;
  count: number;
  days: number;
  actors: { who: string; n: number }[];
  first_of_day: {
    date: string; event_id: string; actor: string; kind: string;
    source: string; full_chars: number; text: string;
  }[];
  decisions: { event_id: string; actor: string; marker: string; excerpt: string; at: string }[];
  expired: { event_id: string; at: string }[];
  empty: boolean;
  digest: string;
}

export interface PersonalHouseEvent {
  seq: number;
  occurred_at: string;
  actor: string;
  kind: string;
  text: string;
  meta?: string | null;
}

export interface PersonalHouseOverview {
  counts: Record<string, number>;
  latest: { seq: number; occurred_at: string; actor: string; kind: string; text: string }[];
  people: { who: string; doing?: string; next?: string; waiting?: string; crystals: number }[];
  presence: { discussion_id: number; person: string; present: string; topic?: string }[];
  discussions: { id: number; topic: string; status: string; summary?: string }[];
  kinds: { kind: string; n: number }[];
}

export interface PersonalHousePerson {
  who: string;
  doing?: string;
  confirmed?: string;
  next?: string;
  waiting?: string;
  updated_at?: string;
  crystals: { id: number; who: string; kind: string; content: string; status: string }[];
  cards: { id: number; who: string; summary: string; feeling: string; status: string }[];
}

export interface PersonalHouseRoom {
  id: number;
  topic: string;
  status: string;
  started_at?: string;
  ended_at?: string;
  summary?: string;
  turns: number;
  votes: number;
  agreed: number;
  presence: number;
}

export interface PersonalAdminRow {
  tenant_id: number;
  tenant: string;
  user: { id: number; name: string; email: string | null; is_active: boolean } | null;
  ledger_rows: number;
  speech_rows: number;
  last_at: string | null;
  usage: {
    daily: number;
    monthly: number;
    total: number;
    daily_limit: number;
    monthly_limit: number;
    daily_unlimited: boolean;
    monthly_unlimited: boolean;
  } | null;
}

export interface PersonalSettings {
  actor: string;
  timezone: string;
}

export type PersonalCharterScope = "pa:agent" | "build:context" | "build:project";

export interface PersonalCharterPolicy {
  delegation_enabled: boolean;
  allowed_scopes: PersonalCharterScope[];
  max_delegation_ttl_seconds: number;
  max_active_delegations_per_agent: number;
  require_delegation_reason: boolean;
}

export interface PersonalCharterEntry {
  revision: number;
  sha256: string;
  note: string;
  policy?: PersonalCharterPolicy;
  is_active: boolean;
  created_by: number | null;
  created_at: string | null;
  content?: string;
}

export interface PersonalCharterView {
  charter: (PersonalCharterEntry & { content: string }) | null;
  versions: PersonalCharterEntry[];
}

export interface PersonalCharterInput {
  content: string;
  note: string;
  base_revision: number;
  policy?: PersonalCharterPolicy;
}

export interface BundleSectionAction {
  action: string;
  reason?: string;
}

export interface InstanceMergePlan {
  ledger: BundleSectionAction & { rows: number };
  memory: {
    action: string;
    candidates: number;
    duplicates: number;
    existing: number;
  };
  charter: BundleSectionAction & { versions: number };
  companions: { action: string; add: string[]; skip: string[] };
  preferences: { action: string; fill: string[]; skip: string[] };
  settings: BundleSectionAction;
}

export interface InstanceBundleSummary {
  dry_run: boolean;
  mode?: "restore" | "merge";
  valid: boolean;
  applicable: boolean;
  conflicts: string[];
  errors: string[];
  counts: {
    ledger: number;
    memory: number;
    charter_versions: number;
    companions: number;
  };
  merge_plan?: InstanceMergePlan | null;
  imported?: {
    ledger: number;
    memory: number;
    charter_versions: number;
    companions: number;
    preferences?: number;
  };
}

export interface PersonalPassage {
  type: "passage";
  id: string;
  document_id: string;
  title: string;
  collection: string;
  database: string;
  text: string;
  excerpt: string;
}

export interface PersonalPeriod {
  level: string;
  period_key: string;
  start_date: string;
  end_date: string;
  item_count: number;
  content_digest: string;
  parent_keys: string[];
}

export interface PersonalLedgerRow {
  seq: number;
  id: string;
  occurred_at: string;
  actor: string;
  source: string;
  kind: string;
  text: string;
  provenance: Record<string, unknown>;
}

export interface MemoryCard {
  id: string;
  space: string;
  memory_type: string;
  status: string;
  review_status: string;
  origin: string;
  trust_level?: string;
  tainted?: boolean;
  title: string;
  text: string;
  summary: string;
  entity_key?: string | null;
  evidence: Array<{
    source_kind: string;
    source_id: string;
    quote: string;
    quote_hash?: string;
    task_id?: string;
    report_id?: string;
    message_id?: string;
    conversation_id?: string;
  }>;
  valid_from?: string | null;
  valid_until?: string | null;
  observed_at?: string | null;
  recorded_at?: string | null;
  confidence: number;
  importance: number;
  decay_class: string;
  use_count: number;
  cited_count: number;
  last_used_at?: string | null;
  pinned: boolean;
  certified: boolean;
  certified_at?: string | null;
  supersedes_id?: string | null;
  superseded_by_id?: string | null;
  conflict_group?: string | null;
  conflict_note?: string | null;
  due_at?: string | null;
  review_due_at?: string | null;
  auto_accept_at?: string | null;
  version: number;
  created_at?: string | null;
  updated_at?: string | null;
  feedback?: Array<{ id: number; signal: string; note: string; source_kind: string; source_id: string; created_at?: string | null }>;
}

export interface MemorySyncEvent {
  seq: number;
  op: string;
  memory_id: string | null;
}

export interface MemorySyncResult {
  cursor: string;
  full: boolean;
  resync_required: boolean;
  has_more: boolean;
  truncated: boolean;
  items: MemoryCard[];
  deleted: string[];
  events: MemorySyncEvent[];
  head_seq: number;
  server_time?: string | null;
}

export interface MemoryDigest {
  items: MemoryCard[];
  prompt: string;
  references: Array<Record<string, unknown>>;
  event_ids: string[];
  version: string;
  chars: number;
}

export interface MemoryHealth {
  status: string;
  counts: Record<string, number>;
  total: number;
  candidate_due: number;
  jobs: Record<string, number>;
  last_job?: Record<string, unknown> | null;
  llm?: {
    enabled: boolean;
    daily_limit: number;
    used_today: number;
    remaining: number;
    day: string;
  } | null;
}

export interface MemoryJob {
  id: string;
  job_type: string;
  source_kind: string;
  source_id: string;
  status: string;
  attempts: number;
  run_after?: string | null;
  created_at?: string | null;
  finished_at?: string | null;
  last_error?: string | null;
  result_summary: Record<string, unknown>;
}

export interface MemoryConflict {
  id: string;
  items: MemoryCard[];
}

export interface PersonalCompanion {
  id: string;
  name: string;
  tagline: string;
  color: string;
  space: string;
  is_default: boolean;
  archived: boolean;
  archived_at?: string | null;
  created_at?: string | null;
}

export interface MemoryImportSummary {
  dry_run: boolean;
  valid: number;
  imported: number;
  rejected: number;
  errors: string[];
}

export const personalAPI = {
  e2eeListDevices: () =>
    apiClient<{ items: E2eeDevice[]; total: number }>("/personal/e2ee/devices"),
  e2eeRegisterDevice: (body: {
    label: string;
    algorithm: "ECDH-P256";
    public_key_jwk: Record<string, unknown>;
  }) =>
    apiClient<E2eeDevice>("/personal/e2ee/devices", {
      method: "POST",
      body,
    }),
  e2eeRevokeDevice: (deviceId: string) =>
    apiClient<E2eeDevice>(
      `/personal/e2ee/devices/${encodeURIComponent(deviceId)}/revoke`,
      { method: "POST" },
    ),
  e2eePutWrap: (
    deviceId: string,
    body: {
      key_version: number;
      algorithm: "ECDH-P256+HKDF-SHA256+A256GCM";
      wrapped_key: string;
    },
  ) =>
    apiClient<{
      device_id: string;
      key_version: number;
      algorithm: string;
      wrapped_key: string;
    }>(`/personal/e2ee/devices/${encodeURIComponent(deviceId)}/wraps`, {
      method: "PUT",
      body,
    }),
  e2eeSyncMemory: (cursor?: string | null, limit = 200) => {
    const query = new URLSearchParams();
    if (cursor) query.set("cursor", cursor);
    if (limit !== 200) query.set("limit", String(limit));
    const suffix = query.toString();
    return apiClient<E2eeSyncResult>(
      `/personal/e2ee/memory/sync${suffix ? `?${suffix}` : ""}`,
    );
  },
  e2eePutMemoryItem: (
    itemId: string,
    body: {
      key_version: number;
      alg: "AES-256-GCM";
      nonce: string;
      ciphertext: string;
      deleted?: boolean;
    },
  ) =>
    apiClient<E2eeSyncItem>(
      `/personal/e2ee/memory/items/${encodeURIComponent(itemId)}`,
      { method: "PUT", body },
    ),
  e2eeDeleteMemoryItem: (itemId: string) =>
    apiClient<E2eeSyncItem>(
      `/personal/e2ee/memory/items/${encodeURIComponent(itemId)}`,
      { method: "DELETE" },
    ),
  e2eeMigratePlaintext: (body: {
    source_memory_id: string;
    vault_item_id: string;
    confirm: boolean;
  }) =>
    apiClient<{
      ok: boolean;
      source_memory_id: string;
      vault_item_id: string;
      backup_name?: string | null;
      erased_traces: number;
    }>("/personal/e2ee/memory/migrate", { method: "POST", body }),
  e2eeDeleteWrap: (deviceId: string, keyVersion: number) =>
    apiClient<{ ok: boolean; device_id: string; key_version: number }>(
      `/personal/e2ee/devices/${encodeURIComponent(deviceId)}/wraps/${keyVersion}`,
      { method: "DELETE" },
    ),
  e2eeSyncAll: async (limit = 500) => {
    const items: E2eeSyncItem[] = [];
    let cursor: string | null = null;
    for (let page = 0; page < 20; page += 1) {
      const query = new URLSearchParams();
      if (cursor) query.set("cursor", cursor);
      query.set("limit", String(limit));
      const res = await apiClient<E2eeSyncResult>(
        `/personal/e2ee/memory/sync?${query.toString()}`,
      );
      items.push(...res.items);
      if (!res.has_more || !res.cursor || res.cursor === cursor) break;
      cursor = res.cursor;
    }
    return items;
  },
  bootstrap: () =>
    apiClient<{ created: boolean; tenant_id: number; mode: string }>(
      "/personal/bootstrap",
      { method: "POST" },
    ),
  adminOverview: () => apiClient<PersonalAdminRow[]>("/personal/admin/overview"),
  updateQuota: (userId: number, daily: number, monthly: number) =>
    apiClient<{
      user_id: number;
      daily_token_limit: number;
      monthly_token_limit: number;
      daily_unlimited: boolean;
      monthly_unlimited: boolean;
    }>(`/personal/admin/quotas/${userId}`, {
      method: "PATCH",
      body: { daily_token_limit: daily, monthly_token_limit: monthly },
    }),
  settings: () => apiClient<PersonalSettings>("/personal/settings"),
  updateSettings: (body: PersonalSettings) =>
    apiClient<PersonalSettings>("/personal/settings", {
      method: "PATCH",
      body,
    }),
  charter: () => apiClient<PersonalCharterView>("/personal/charter"),
  saveCharter: (body: PersonalCharterInput) =>
    apiClient<PersonalCharterEntry & { content: string }>("/personal/charter", {
      method: "PUT",
      body,
    }),
  instanceManifest: () =>
    apiClient<Record<string, unknown>>("/personal/instance/manifest"),
  exportInstanceBundle: () =>
    apiClient<Record<string, unknown>>("/personal/instance/bundle"),
  importInstanceBundle: (
    data: Record<string, unknown>,
    options: {
      dryRun: boolean;
      confirm: boolean;
      mode?: "restore" | "merge";
    },
  ) =>
    apiClient<InstanceBundleSummary>("/personal/instance/import", {
      method: "POST",
      body: {
        data,
        dry_run: options.dryRun,
        confirm: options.confirm,
        mode: options.mode ?? "restore",
      },
    }),
  exportLedger: async (): Promise<Blob> => {
    const token = useAuthStore.getState().token;
    const response = await fetch(`${API_BASE}/personal/ledger/export`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!response.ok) throw new Error(`导出失败：${response.status}`);
    return response.blob();
  },
  archive: (q: string, actor: string, limit: number, offset: number) =>
    apiClient<PersonalArchive>(
      `/personal/archive?q=${encodeURIComponent(q)}&actor=${encodeURIComponent(actor)}&limit=${limit}&offset=${offset}`,
    ),
  now: () => apiClient<PersonalNow>("/personal/now"),
  day: (date?: string) =>
    apiClient<PersonalDay>(`/personal/day${date ? `?date=${date}` : ""}`),
  digest: (level: string, key: string) =>
    apiClient<PersonalDigest>(
      `/personal/digest?level=${level}&key=${encodeURIComponent(key)}`,
    ),
  digestSpan: (q: string) =>
    apiClient<PersonalDigest>(`/personal/digest/span?q=${encodeURIComponent(q)}`),
  houseOverview: () => apiClient<PersonalHouseOverview>("/personal/house/overview"),
  housePersons: () => apiClient<PersonalHousePerson[]>("/personal/house/persons"),
  houseRooms: () => apiClient<PersonalHouseRoom[]>("/personal/house/rooms"),
  houseEvents: (q: string, actor: string, limit: number, offset: number) =>
    apiClient<{ total: number; limit: number; offset: number; items: PersonalHouseEvent[] }>(
      `/personal/house/events?q=${encodeURIComponent(q)}&actor=${encodeURIComponent(actor)}&limit=${limit}&offset=${offset}`,
    ),
  append: (text: string) =>
    apiClient<PersonalUtteranceResult>("/personal/utterances", {
      method: "POST",
      body: { text },
    }),
  memory: () => apiClient<PersonalMemory>("/personal/memory"),
  ledger: (limit = 20) =>
    apiClient<PersonalLedgerRow[]>(`/personal/ledger?limit=${limit}`),
  ledgerOne: (eventId: string) =>
    apiClient<PersonalLedgerRow>(`/personal/ledger/${encodeURIComponent(eventId)}`),
  search: (q: string, limit = 20) =>
    apiClient<PersonalLedgerRow[]>(
      `/personal/search?q=${encodeURIComponent(q)}&limit=${limit}`,
    ),
  audit: (limit = 100) =>
    apiClient<PersonalAudit>(`/personal/audit?limit=${limit}`),
  traces: (limit = 100) =>
    apiClient<PersonalTrace[]>(`/personal/traces?limit=${limit}`),
  vectorSearch: (q: string, limit = 20) =>
    apiClient<{ documents: PersonalPassage[]; degraded: boolean; reason: string | null }>(
      `/personal/vector-search?q=${encodeURIComponent(q)}&limit=${limit}`,
    ),
  scopeSearch: (q: string, limit = 20) =>
    apiClient<{ personal: PersonalLedgerRow[]; documents: PersonalPassage[] }>(
      `/personal/scope-search?q=${encodeURIComponent(q)}&limit=${limit}`,
    ),
  periods: (level = "week") =>
    apiClient<PersonalPeriod[]>(`/personal/periods?level=${level}`),
  period: (level: string, key: string) =>
    apiClient<PersonalPeriodDetail>(
      `/personal/periods/${level}/${encodeURIComponent(key)}`,
    ),
  decisions: () => apiClient<PersonalDecision[]>("/personal/decisions"),
  ontology: () => apiClient<PersonalOntology>("/personal/ontology"),
  aliases: () => apiClient<PersonalAliases>("/personal/aliases"),
  resolve: (text: string) =>
    apiClient<PersonalResolved>("/personal/resolve", {
      method: "POST",
      body: { text, actor: "哥哥" },
    }),
  retract: (eventId: string, reason: string) =>
    apiClient<{ ok: boolean; event_id: string; trace?: string }>(
      "/personal/retract",
      { method: "POST", body: { event_id: eventId, reason } },
    ),
  expire: (eventId: string, reason: string) =>
    apiClient<{ ok: boolean; event_id: string; trace?: string }>(
      "/personal/expire",
      { method: "POST", body: { event_id: eventId, reason } },
    ),
  keep: (eventId: string) =>
    apiClient<{ kept: boolean; event_id: string; trace?: string }>(
      "/personal/keep",
      { method: "POST", body: { event_id: eventId } },
    ),
  memorySync: (cursor?: string | null, limit = 200) => {
    const query = new URLSearchParams();
    if (cursor) query.set("cursor", cursor);
    if (limit !== 200) query.set("limit", String(limit));
    const suffix = query.toString();
    return apiClient<MemorySyncResult>(
      `/personal/memory/sync${suffix ? `?${suffix}` : ""}`,
    );
  },
  memoryDigest: (companion?: string) =>
    apiClient<MemoryDigest>(
      `/personal/memory/digest${companion ? `?companion=${encodeURIComponent(companion)}` : ""}`,
    ),
  companions: () =>
    apiClient<{ items: PersonalCompanion[]; colors: string[]; default_id: string }>(
      "/personal/memory/companions",
    ),
  createCompanion: (body: {
    id?: string;
    name: string;
    tagline?: string;
    color?: string;
  }) =>
    apiClient<{ item: PersonalCompanion }>("/personal/memory/companions", {
      method: "POST",
      body,
    }),
  updateCompanion: (
    id: string,
    body: { name?: string; tagline?: string; color?: string; archived?: boolean },
  ) =>
    apiClient<{ item: PersonalCompanion }>(
      `/personal/memory/companions/${encodeURIComponent(id)}`,
      { method: "PATCH", body },
    ),
  memoryTimeline: (params: { space?: string; limit?: number } = {}) => {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== "") query.set(key, String(value));
    }
    const suffix = query.toString();
    return apiClient<{ items: MemoryCard[]; total: number }>(
      `/personal/memory/timeline${suffix ? `?${suffix}` : ""}`,
    );
  },
  memoryItems: (params: {
    status?: string;
    space?: string;
    memory_type?: string;
    q?: string;
    limit?: number;
    offset?: number;
  } = {}) => {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== "") query.set(key, String(value));
    }
    const suffix = query.toString();
    return apiClient<{ items: MemoryCard[]; total: number }>(
      `/personal/memory/items${suffix ? `?${suffix}` : ""}`,
    );
  },
  memoryItem: (id: string) =>
    apiClient<MemoryCard>(`/personal/memory/items/${encodeURIComponent(id)}`),
  rememberMemory: (body: {
    text: string;
    memory_type?: string;
    space?: string;
    title?: string;
    summary?: string;
    pinned?: boolean;
    companion?: string;
  }) =>
    apiClient<{ item: MemoryCard; message: string }>("/personal/memory/items", {
      method: "POST",
      body,
    }),
  updateMemory: (
    id: string,
    body: {
      text?: string;
      title?: string;
      summary?: string;
      memory_type?: string;
      space?: string;
      importance?: number;
      pinned?: boolean;
      certified?: boolean;
      status?: string;
      conflict_note?: string;
    },
  ) =>
    apiClient<{ item: MemoryCard; message: string }>(
      `/personal/memory/items/${encodeURIComponent(id)}`,
      { method: "PATCH", body },
    ),
  forgetMemory: (id: string, reason = "用户忘记") =>
    apiClient<{ item: MemoryCard; message: string }>(
      `/personal/memory/items/${encodeURIComponent(id)}?reason=${encodeURIComponent(reason)}`,
      { method: "DELETE" },
    ),
  eraseMemory: (id: string, reason = "") =>
    apiClient<{
      ok: boolean;
      item_id: string;
      backup: { name: string; key_version: number; ciphertext_sha256: string };
      erased_traces: number;
      scrubbed_jobs: number;
      scrubbed_tasks: number;
      scrubbed_inputs: number;
      scrubbed_build_events: number;
      chain_rewritten_from: number;
    }>(`/personal/memory/items/${encodeURIComponent(id)}/erase`, {
      method: "POST",
      body: { confirm: true, reason },
    }),
  withholdMemory: (id: string) =>
    apiClient<{ item: MemoryCard; message: string }>(
      `/personal/memory/items/${encodeURIComponent(id)}/withhold`,
      { method: "POST" },
    ),
  restoreWithheldMemory: (id: string) =>
    apiClient<{ item: MemoryCard; message: string }>(
      `/personal/memory/items/${encodeURIComponent(id)}/restore-withheld`,
      { method: "POST" },
    ),
  restoreArchivedMemory: (id: string) =>
    apiClient<{ item: MemoryCard; message: string }>(
      `/personal/memory/items/${encodeURIComponent(id)}/restore-archived`,
      { method: "POST" },
    ),
  memoryFeedback: (id: string, signal: "helpful" | "stale" | "wrong" | "corrected", note = "") =>
    apiClient<{ item: MemoryCard; ok: boolean }>(
      `/personal/memory/items/${encodeURIComponent(id)}/feedback`,
      { method: "POST", body: { signal, note } },
    ),
  acceptMemoryCandidate: (id: string, text?: string) =>
    apiClient<{ item: MemoryCard; message: string }>(
      `/personal/memory/candidates/${encodeURIComponent(id)}/accept`,
      { method: "POST", body: text ? { text } : {} },
    ),
  rejectMemoryCandidate: (id: string) =>
    apiClient<{ item: MemoryCard; message: string }>(
      `/personal/memory/candidates/${encodeURIComponent(id)}/reject`,
      { method: "POST" },
    ),
  memoryConflicts: () =>
    apiClient<{ conflicts: MemoryConflict[] }>("/personal/memory/conflicts"),
  resolveMemoryConflict: (conflictId: string, action: string, note = "") =>
    apiClient<{ ok: boolean; active_ids: string[] }>(
      `/personal/memory/conflicts/${encodeURIComponent(conflictId)}/resolve`,
      { method: "POST", body: { action, note } },
    ),
  memoryRecall: (q: string, limit = 4) =>
    apiClient<{ items: Array<Record<string, unknown>>; count: number; chars: number }>(
      `/personal/memory/recall?q=${encodeURIComponent(q)}&limit=${limit}`,
    ),
  maintainMemory: () =>
    apiClient<{ job: MemoryJob }>("/personal/memory/maintain", { method: "POST" }),
  memoryHealth: () => apiClient<MemoryHealth>("/personal/memory/health"),
  memoryJobs: (limit = 20) =>
    apiClient<{ items: MemoryJob[] }>(`/personal/memory/jobs?limit=${limit}`),
  exportMemory: () => apiClient<Record<string, unknown>>("/personal/memory/export"),
  importMemory: (data: Record<string, unknown>, dryRun = true) =>
    apiClient<MemoryImportSummary>("/personal/memory/import", {
      method: "POST",
      body: { data, dry_run: dryRun },
    }),
  rollbackMaintenance: (jobId: string) =>
    apiClient<{
      ok: boolean;
      job_id: string;
      rolled_back: number;
      skipped: string[];
      rolled_back_at: string;
    }>(`/personal/memory/jobs/${encodeURIComponent(jobId)}/rollback`, {
      method: "POST",
    }),
  memorySettings: () => apiClient<MemoryPreferences>("/personal/memory/settings"),
  updateMemorySettings: (body: MemoryPreferences) =>
    apiClient<MemoryPreferences>("/personal/memory/settings", {
      method: "PATCH",
      body,
    }),
  rebuildMemory: () =>
    apiClient<{ items: number; traces: number; removed: number; remapped?: number }>(
      "/personal/memory/rebuild",
      { method: "POST" },
    ),
};
