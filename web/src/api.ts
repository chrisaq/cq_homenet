import type { DevicePlacement } from './siteplan/schema.ts';

export type RecordItem = {
  id: string; kind: string; name: string; data: Record<string, unknown>; refs: Record<string, string>;
};

export type Entry = RecordItem & { dataset: string; updated_at: string; location_id: string | null; placement?: DevicePlacement | null; alternatives: RecordItem[] };
export type Source = { id: string; status: string; attempted_at: string | null; collected_at: string | null; detail: string | null; coverage: string | null };
export type Link = { id: string; source: string; target: string; relation: string; status: string; record_id: string };
export type Evidence = { dataset: string; method: string; ip: string | null; name: string | null; attachment: string | null; vlan: number | null; last_seen: string; active: boolean };
export type Sighting = {
  id: string;
  mac: string;
  vendor?: string | null;
  locally_administered?: boolean;
  host_id: string | null;
  candidates: string[];
  last_seen: string;
  evidence: Evidence[];
};
export type OuiLookup = {
  query: string;
  prefix: string;
  mac: string | null;
  vendor: string | null;
  locally_administered: boolean;
  multicast: boolean;
};
export type PushSwitchCapability = {
  device: string;
  record_id: string;
  driver: string;
  dataset: string;
  supports_tagged_only: boolean;
};
export type PushCapabilities = {
  opnsense_dnsmasq: boolean;
  default_domain: string;
  switches: PushSwitchCapability[];
  pusher_configured: boolean;
  pusher_error: string | null;
};
export type PushWarning = {
  severity: 'info' | 'warn' | 'danger';
  code: string;
  message: string;
};
export type PushDiffLine = {
  field: string;
  before: unknown;
  after: unknown;
};
export type PushPlan = {
  id: string;
  target_kind: 'opnsense:dnsmasq_host' | 'switch:port_vlan';
  target_id: string;
  action: 'create' | 'update' | 'delete' | 'set_vlan';
  status: string;
  actor: string;
  created_at: string;
  applied_at: string | null;
  fingerprint: string;
  desired: Record<string, unknown>;
  before: Record<string, unknown>;
  after: Record<string, unknown> | null;
  diff: PushDiffLine[];
  warnings: PushWarning[];
  error: string | null;
};
export type NextIpSuggestion = {
  network_id: string;
  cidr: string;
  suggested_ip: string | null;
  in_dhcp_pool: boolean;
  pools: Array<{ start: string; end: string }>;
  used_count: number;
};
export type Snapshot = { as_of: string; records: Entry[]; sources: Source[]; sightings: Sighting[]; topology: { nodes: Entry[]; edges: Link[] } };
export type Viewer = { username: string; role: 'admin' | 'viewer' };
export type Sort = { column: number; descending: boolean } | null;

export const PHYSICAL_KINDS = ['device', 'host', 'panel', 'port', 'jack'] as const;
export const EDITABLE_KINDS = ['location', 'device', 'panel', 'port', 'jack', 'cable', 'host', 'network', 'vlan', 'egress'] as const;

export class ApiError extends Error {
  constructor(message: string, readonly status: number) { super(message); }
}

export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const headers: Record<string, string> = {};
  if (method !== 'GET') headers['X-Homenet-Write'] = '1';
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch('/api/v1' + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    const detail = payload?.detail;
    throw new ApiError(typeof detail === 'string' ? detail : Array.isArray(detail) ? detail.map((issue) => issue.msg).join(', ') : response.statusText, response.status);
  }
  return response.json();
}

export function display(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—';
  if (Array.isArray(value)) return value.map(display).join(', ') || '—';
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
}

export function date(value: string | null): string {
  return value ? new Date(value).toLocaleString() : '—';
}

export function title(value: string): string {
  return value.replaceAll('_', ' ').replace(/^./, letter => letter.toUpperCase());
}

export function slugKey(value: string): string {
  const cleaned = value.toLowerCase().trim()
    .replace(/[^a-z0-9._:/-]+/g, '-')
    .replace(/^[^a-z0-9]+/, '')
    .replace(/-+$/, '');
  return cleaned.slice(0, 191) || 'unknown';
}

export function labelOf(byId: Map<string, Entry>, id: string): string {
  const item = byId.get(id);
  if (!item) return id;
  const owner = byId.get(item.refs.device || item.refs.panel);
  const side = item.data.side ? ` ${item.data.side}` : '';
  const tag = item.refs.panel && item.data.label ? ` (${item.data.label})` : '';
  return owner ? `${owner.name} · ${item.name}${side}${tag}` : `${item.name}${side}`;
}

export function statusTone(status: string): 'ok' | 'warn' | 'error' | 'neutral' {
  const normalized = status.toLowerCase();
  if (['ok', 'applied', 'complete', 'up', 'link up', 'online', 'connected', 'resolved', 'documented'].includes(normalized)) return 'ok';
  if (['stale', 'partial', 'pending', 'planned', 'unresolved', 'multiple', 'snapshot'].includes(normalized)) return 'warn';
  if (['error', 'failed', 'unsupported', 'down', 'link down', 'offline', 'disabled'].includes(normalized)) return 'error';
  return 'neutral';
}

export function nodeCategory(item: Entry): string {
  if (item.kind === 'device') {
    const role = String(item.data.role || '').toLowerCase();
    if (['router', 'switch', 'ap', 'modem', 'external'].includes(role)) return role;
    return 'device';
  }
  return item.kind;
}

export function recordSearchText(item: Entry, byId: Map<string, Entry>): string {
  const parts: string[] = [item.id, item.name, item.kind, item.dataset];
  if (item.placement?.location_path) parts.push(item.placement.location_path);
  if (item.placement?.mount) parts.push(item.placement.mount);
  for (const value of Object.values(item.data)) {
    if (value !== null && value !== undefined) parts.push(display(value));
  }
  for (const refId of Object.values(item.refs)) {
    parts.push(refId);
    const target = byId.get(refId);
    if (target) parts.push(target.name);
  }
  return parts.join(' ').toLowerCase();
}
