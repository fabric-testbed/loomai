/** API client for the LoomAI backend. */

import type { SliceSummary, SliceData, SliceTopologyLayout, SiteInfo, SiteDetail, LinkInfo, BackbonePathsResult, ComponentModel, ConfigStatus, ProjectsResponse, ValidationResult, SiteMetrics, LinkMetrics, FileEntry, ProvisionRule, BootConfig, BootExecResult, SliceKeySet, VMTemplateSummary, VMTemplateDetail, VMTemplateVariantDetail, HostInfo, ProjectDetails, ToolFile, RecipeSummary, RecipeExecResult, UpdateInfo, IpHint, L3Config, FacilityPortInfo, LoomAISettings, ToolConfigStatus, HarnessConfigStatusResponse, HarnessConfigSyncResponse, HarnessConfigResetResponse, UsersResponse, CalendarData, NextAvailableResult, AlternativeResult, ExperimentVariable, FederatedSlice, FederatedMember, FederatedConnection, FederatedConnectionPlan, FailureExplanation } from '../types/fabric';

// When deployed on K8s behind the hub proxy at /user/{username}/,
// window.__LOOMAI_BASE_PATH is set by an injected env-config.js script.
// In standalone mode it defaults to '/api'.
declare global {
  interface Window {
    __LOOMAI_BASE_PATH?: string;
  }
}
const BASE = (typeof window !== 'undefined' && window.__LOOMAI_BASE_PATH)
  ? `${window.__LOOMAI_BASE_PATH}/api`
  : '/api';

/**
 * A non-2xx response from the backend.
 *
 * `message` is what a person should see: the backend's `detail.message`
 * (or `detail` when it is a string), never the raw JSON body. The structured
 * `detail`, its `code` and the HTTP `status` stay available for callers that
 * branch on them; `body` keeps the raw text for debugging.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;
  readonly code: string;
  readonly body: string;

  constructor(status: number, body: string) {
    const { message, detail, code } = ApiError.parse(status, body);
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
    this.code = code;
    this.body = body;
  }

  static parse(status: number, body: string): { message: string; detail: unknown; code: string } {
    let detail: unknown = undefined;
    try {
      const parsed = JSON.parse(body);
      detail = parsed && typeof parsed === 'object' && 'detail' in parsed ? (parsed as any).detail : parsed;
    } catch {
      detail = undefined;
    }
    let message = '';
    let code = '';
    if (typeof detail === 'string') {
      message = detail;
    } else if (Array.isArray(detail)) {
      // FastAPI validation errors: [{loc, msg, type}, ...]
      message = detail.map((e: any) => (e && typeof e.msg === 'string' ? e.msg : '')).filter(Boolean).join('; ');
    } else if (detail && typeof detail === 'object') {
      const d = detail as Record<string, unknown>;
      if (typeof d.message === 'string') message = d.message;
      else if (typeof d.msg === 'string') message = d.msg;
      if (typeof d.code === 'string') code = d.code;
      else if (typeof d.error === 'string') code = d.error;
    }
    if (!message) message = body.trim() || `Request failed with status ${status}`;
    return { message, detail, code };
  }
}

/** Build the error for a failed `fetch` Response (reads the body once). */
export async function apiError(res: Response): Promise<ApiError> {
  let body = '';
  try {
    body = await res.text();
  } catch {
    body = '';
  }
  return new ApiError(res.status, body);
}

// In-flight GET request deduplication — if the same GET URL is already
// pending, return the existing promise instead of firing a duplicate request.
const _inflight = new Map<string, Promise<any>>();

async function fetchJson<T>(url: string, options?: RequestInit): Promise<T> {
  const method = (options?.method || 'GET').toUpperCase();

  // Only deduplicate GET requests (mutations must always fire)
  if (method === 'GET') {
    const existing = _inflight.get(url);
    if (existing) return existing as Promise<T>;
    const promise = _doFetch<T>(url, options).finally(() => _inflight.delete(url));
    _inflight.set(url, promise);
    return promise;
  }
  return _doFetch<T>(url, options);
}

async function _doFetch<T>(url: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${url}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (res.status === 401) {
    // Session expired or not authenticated — notify App to show login
    window.dispatchEvent(new CustomEvent('loomai-auth-required'));
    throw new Error('Authentication required');
  }
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json();
}

// --- Persistent terminals (tmux-backed) ---

export interface TerminalSessionMeta {
  id: string;
  type: string;
  label: string;
  created: number;
  last_activity?: number;
  detached_at?: number;
  attached?: number;
  ticket?: string;
}

export function createTerminal(type = 'local'): Promise<TerminalSessionMeta> {
  return fetchJson('/terminals', { method: 'POST', body: JSON.stringify({ type }) });
}

export function createAiTerminal(tool: string, model = '', cwd = ''): Promise<TerminalSessionMeta> {
  return fetchJson('/terminals/ai', { method: 'POST', body: JSON.stringify({ tool, model, cwd }) });
}

export function createSshTerminal(sliceName: string, nodeName: string, managementIp = ''): Promise<TerminalSessionMeta> {
  return fetchJson('/terminals', {
    method: 'POST',
    body: JSON.stringify({ type: 'ssh', sliceName, nodeName, managementIp }),
  });
}

export function createChameleonTerminal(instanceId: string, site: string): Promise<TerminalSessionMeta> {
  return fetchJson('/terminals', {
    method: 'POST',
    body: JSON.stringify({ type: 'chameleon', chameleonInstanceId: instanceId, chameleonSite: site }),
  });
}

export function createSphereTerminal(
  experiment: string, realization: string, node: string, xdc: string, project?: string, label?: string,
): Promise<TerminalSessionMeta> {
  return fetchJson('/terminals', {
    method: 'POST',
    body: JSON.stringify({
      type: 'sphere', sphereExperiment: experiment, sphereRealization: realization,
      sphereNode: node, sphereXdc: xdc, sphereProject: project || null, label: label || node,
    }),
  });
}

export function listTerminals(): Promise<TerminalSessionMeta[]> {
  return fetchJson('/terminals');
}

export function mintTerminalTicket(id: string): Promise<{ id: string; ticket: string }> {
  return fetchJson(`/terminals/${encodeURIComponent(id)}/ticket`, { method: 'POST' });
}

export function deleteTerminal(id: string): Promise<{ ok: boolean }> {
  return fetchJson(`/terminals/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

// --- Slices ---

export function listSlices(maxAge?: number): Promise<SliceSummary[]> {
  const params = maxAge !== undefined ? `?max_age=${maxAge}` : '';
  return fetchJson(`/slices${params}`);
}

export function getSlice(name: string): Promise<SliceData> {
  return fetchJson(`/slices/${encodeURIComponent(name)}`);
}

export function createSlice(name: string): Promise<SliceData> {
  return fetchJson(`/slices?name=${encodeURIComponent(name)}`, { method: 'POST' });
}

/**
 * Submit a draft. ``lease_start`` (ISO, future) makes a FABRIC advance
 * reservation: FABRIC holds the resources and starts the slice then, for
 * ``lease_hours`` (default 24).
 */
export function submitSlice(name: string, opts?: { lease_start?: string; lease_hours?: number }): Promise<SliceData> {
  return fetchJson(`/slices/${encodeURIComponent(name)}/submit`, opts
    ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(opts) }
    : { method: 'POST' });
}

/**
 * Is the backend of this session still there? False when the request fails,
 * or when something else answers in its place (a hosted session that was shut
 * down answers with the hub's HTML login page, not JSON).
 */
export async function pingBackend(): Promise<boolean> {
  try {
    const res = await fetch(`${BASE}/health`, { cache: 'no-store' });
    if (!res.ok) return false;
    if (!(res.headers.get('content-type') || '').includes('json')) return false;
    const body = await res.json();
    return body?.status === 'ok';
  } catch {
    return false;
  }
}

// --- Saved topology layout ---

export function saveSliceLayout(
  sliceId: string, layout: SliceTopologyLayout,
): Promise<{ layout: SliceTopologyLayout }> {
  return fetchJson(`/slices/${encodeURIComponent(sliceId)}/layout`, {
    method: 'PUT',
    body: JSON.stringify(layout),
  });
}

export function deleteSliceLayout(sliceId: string): Promise<{ deleted: boolean }> {
  return fetchJson(`/slices/${encodeURIComponent(sliceId)}/layout`, { method: 'DELETE' });
}

export function refreshSlice(name: string): Promise<SliceData> {
  return fetchJson(`/slices/${encodeURIComponent(name)}/refresh`, { method: 'POST' });
}

export function getSliceState(name: string): Promise<{name: string; id: string; state: string; has_errors: boolean}> {
  return fetchJson(`/slices/${encodeURIComponent(name)}/state`);
}

export interface SliverStateEntry {
  name: string;
  reservation_state: string;
  site: string;
  management_ip: string;
  state_bg?: string;
  state_color: string;
  state_bg_dark?: string;
  state_color_dark?: string;
  error_message: string;
}
export interface SliverStatesResponse {
  slice_name: string;
  slice_state: string;
  nodes: SliverStateEntry[];
}
export function getSliverStates(nameOrId: string, maxAge: number = 15): Promise<SliverStatesResponse> {
  return fetchJson(`/slices/${encodeURIComponent(nameOrId)}/slivers?max_age=${maxAge}`);
}

export function validateSlice(name: string): Promise<ValidationResult> {
  return fetchJson(`/slices/${encodeURIComponent(name)}/validate`);
}

export function deleteSlice(name: string): Promise<{ status: string }> {
  return fetchJson(`/slices/${encodeURIComponent(name)}`, { method: 'DELETE' });
}

export function archiveSlice(name: string): Promise<{ status: string; name: string }> {
  return fetchJson(`/slices/${encodeURIComponent(name)}/archive`, { method: 'POST' });
}

export function archiveAllTerminal(): Promise<{ archived: string[]; count: number }> {
  return fetchJson('/slices/archive-terminal', { method: 'POST' });
}

export function reconcileProjects(): Promise<{ tagged: number; projects_scanned: number; slices_found: number }> {
  return fetchJson('/slices/reconcile-projects', { method: 'POST' });
}

export function renewLease(name: string, endDate: string): Promise<SliceData> {
  return fetchJson(`/slices/${encodeURIComponent(name)}/renew`, {
    method: 'POST',
    body: JSON.stringify({ end_date: endDate }),
  });
}

export function cloneSlice(name: string, newName: string): Promise<SliceData> {
  return fetchJson(`/slices/${encodeURIComponent(name)}/clone?new_name=${encodeURIComponent(newName)}`, { method: 'POST' });
}

// --- Nodes ---

export function addNode(
  sliceName: string,
  node: {
    name: string; site?: string; cores?: number; ram?: number; disk?: number; image?: string;
    host?: string; image_type?: string; username?: string; instance_type?: string;
    components?: Array<{ name: string; model: string }>;
  }
): Promise<SliceData> {
  return fetchJson(`/slices/${encodeURIComponent(sliceName)}/nodes`, {
    method: 'POST',
    body: JSON.stringify(node),
  });
}

export function removeNode(sliceName: string, nodeName: string): Promise<SliceData> {
  return fetchJson(
    `/slices/${encodeURIComponent(sliceName)}/nodes/${encodeURIComponent(nodeName)}`,
    { method: 'DELETE' }
  );
}

export function updateNode(
  sliceName: string,
  nodeName: string,
  updates: {
    site?: string;
    host?: string;
    cores?: number;
    ram?: number;
    disk?: number;
    image?: string;
    image_type?: string;
    username?: string;
    instance_type?: string;
  }
): Promise<SliceData> {
  return fetchJson(
    `/slices/${encodeURIComponent(sliceName)}/nodes/${encodeURIComponent(nodeName)}`,
    { method: 'PUT', body: JSON.stringify(updates) }
  );
}

export function addFabnetToNode(sliceName: string, nodeName: string, netType: 'IPv4' | 'IPv6' = 'IPv4'): Promise<SliceData> {
  return fetchJson(
    `/slices/${encodeURIComponent(sliceName)}/nodes/${encodeURIComponent(nodeName)}/fabnet`,
    { method: 'POST', body: JSON.stringify({ net_type: netType }) }
  );
}

// --- Components ---

export function addComponent(
  sliceName: string,
  nodeName: string,
  comp: { name: string; model: string }
): Promise<SliceData> {
  return fetchJson(
    `/slices/${encodeURIComponent(sliceName)}/nodes/${encodeURIComponent(nodeName)}/components`,
    { method: 'POST', body: JSON.stringify(comp) }
  );
}

export function removeComponent(
  sliceName: string,
  nodeName: string,
  compName: string
): Promise<SliceData> {
  return fetchJson(
    `/slices/${encodeURIComponent(sliceName)}/nodes/${encodeURIComponent(nodeName)}/components/${encodeURIComponent(compName)}`,
    { method: 'DELETE' }
  );
}

// --- Facility Ports ---

export function addFacilityPort(
  sliceName: string,
  data: { name: string; site: string; vlan?: string; bandwidth?: number }
): Promise<SliceData> {
  return fetchJson(`/slices/${encodeURIComponent(sliceName)}/facility-ports`, {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export function removeFacilityPort(sliceName: string, fpName: string): Promise<SliceData> {
  return fetchJson(
    `/slices/${encodeURIComponent(sliceName)}/facility-ports/${encodeURIComponent(fpName)}`,
    { method: 'DELETE' }
  );
}

export function updateFacilityPort(
  sliceName: string,
  fpName: string,
  data: { site?: string; vlan?: string; bandwidth?: number }
): Promise<SliceData> {
  return fetchJson(
    `/slices/${encodeURIComponent(sliceName)}/facility-ports/${encodeURIComponent(fpName)}`,
    { method: 'PUT', body: JSON.stringify(data) }
  );
}

// --- Port Mirrors ---

export function addPortMirror(
  sliceName: string,
  data: { name: string; mirror_interface_name: string; receive_interface_name: string; mirror_direction?: string }
): Promise<SliceData> {
  return fetchJson(`/slices/${encodeURIComponent(sliceName)}/port-mirrors`, {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export function removePortMirror(sliceName: string, pmName: string): Promise<SliceData> {
  return fetchJson(
    `/slices/${encodeURIComponent(sliceName)}/port-mirrors/${encodeURIComponent(pmName)}`,
    { method: 'DELETE' }
  );
}

export function updatePortMirror(
  sliceName: string,
  pmName: string,
  data: { mirror_interface_name: string; receive_interface_name: string; mirror_direction?: string }
): Promise<SliceData> {
  return fetchJson(
    `/slices/${encodeURIComponent(sliceName)}/port-mirrors/${encodeURIComponent(pmName)}`,
    { method: 'PUT', body: JSON.stringify(data) }
  );
}

// --- Networks ---

export function addNetwork(
  sliceName: string,
  net: {
    name: string;
    type?: string;
    interfaces?: string[];
    subnet?: string;
    gateway?: string;
    ip_mode?: string;
    interface_ips?: Record<string, string>;
    vlan?: string;
    bandwidth?: number;
    route_hops?: string[];
  }
): Promise<SliceData> {
  return fetchJson(`/slices/${encodeURIComponent(sliceName)}/networks`, {
    method: 'POST',
    body: JSON.stringify(net),
  });
}

export function updateNetwork(
  sliceName: string,
  netName: string,
  update: {
    subnet?: string;
    gateway?: string;
    ip_mode?: string;
    interface_ips?: Record<string, string>;
    interfaces?: string[];
    vlan?: string;
    bandwidth?: number;
    route_hops?: string[];
  }
): Promise<SliceData> {
  return fetchJson(
    `/slices/${encodeURIComponent(sliceName)}/networks/${encodeURIComponent(netName)}`,
    { method: 'PUT', body: JSON.stringify(update) }
  );
}

export function removeNetwork(sliceName: string, netName: string): Promise<SliceData> {
  return fetchJson(
    `/slices/${encodeURIComponent(sliceName)}/networks/${encodeURIComponent(netName)}`,
    { method: 'DELETE' }
  );
}

// --- IP Hints (L3 networks) ---

export function getIpHints(sliceName: string, netName: string): Promise<{ network: string; hints: Record<string, IpHint> }> {
  return fetchJson(`/slices/${encodeURIComponent(sliceName)}/networks/${encodeURIComponent(netName)}/ip-hints`);
}

export function setIpHints(sliceName: string, netName: string, hints: Record<string, IpHint>): Promise<{ network: string; hints: Record<string, IpHint>; status: string }> {
  return fetchJson(`/slices/${encodeURIComponent(sliceName)}/networks/${encodeURIComponent(netName)}/ip-hints`, {
    method: 'PUT',
    body: JSON.stringify({ hints }),
  });
}

export function applyIpHints(sliceName: string, netName: string): Promise<{ network: string; assignments: Record<string, string>; status: string }> {
  return fetchJson(`/slices/${encodeURIComponent(sliceName)}/networks/${encodeURIComponent(netName)}/apply-ip-hints`, {
    method: 'POST',
  });
}

// --- L3 Config ---

export function getL3Config(sliceName: string, netName: string): Promise<{ network: string; l3_config: L3Config }> {
  return fetchJson(`/slices/${encodeURIComponent(sliceName)}/networks/${encodeURIComponent(netName)}/l3-config`);
}

export function setL3Config(sliceName: string, netName: string, config: L3Config): Promise<{ network: string; l3_config: L3Config; status: string }> {
  return fetchJson(`/slices/${encodeURIComponent(sliceName)}/networks/${encodeURIComponent(netName)}/l3-config`, {
    method: 'PUT',
    body: JSON.stringify(config),
  });
}

// --- Post-boot config ---

export function setPostBootConfig(
  sliceName: string,
  nodeName: string,
  script: string
): Promise<SliceData> {
  return fetchJson(
    `/slices/${encodeURIComponent(sliceName)}/nodes/${encodeURIComponent(nodeName)}/post-boot`,
    { method: 'PUT', body: JSON.stringify({ script }) }
  );
}

// --- FABlib post_boot_config ---

export function runPostBootConfig(sliceName: string): Promise<SliceData> {
  return fetchJson(`/slices/${encodeURIComponent(sliceName)}/post-boot-config`, { method: 'POST' });
}

export function autoConfigureNetworks(sliceName: string): Promise<{ configured: number; nodes: Record<string, number>; details: Record<string, any[]> }> {
  return fetchJson(`/slices/${encodeURIComponent(sliceName)}/auto-configure-networks`, { method: 'POST' });
}

// --- Public IPs on FABNetv4Ext / FABNetv6Ext ---

export interface PublicIpRequestResult {
  status: string;
  network: string;
  family: 'ipv4' | 'ipv6';
  /** Only the request: the granted addresses are on the slice once it is StableOK. */
  requested: string[];
}

export interface PublicIpConfigureResult {
  status: 'ok' | 'partial' | 'error';
  network: string;
  family: 'ipv4' | 'ipv6';
  subnet: string;
  gateway: string;
  public_ips: string[];
  assignments: Array<{
    node: string; interface: string; device: string; ip: string; prefixlen: number; ok: boolean; error: string;
    /** How the VM was configured: nmcli/netplan survive a reboot, ip does not. */
    backend?: 'nmcli' | 'netplan' | 'ip' | 'none';
    persistent?: boolean;
    /** The management default route went missing and was put back. */
    mgmt_restored?: boolean;
    /** Something on the VM needs a person's attention. */
    warning?: string;
  }>;
  routes: Array<{
    node: string; interface: string; device?: string; destination: string; gateway?: string; ok: boolean; error: string;
    /** Set when the default went into a policy-routing table (management default kept). */
    policy_table?: number;
    note?: string;
  }>;
  skipped: Array<{ node: string; interface: string; reason: string }>;
}

export function requestPublicIps(
  sliceId: string, networkName: string, body: { count?: number; addresses?: string[] },
): Promise<PublicIpRequestResult> {
  return fetchJson(`/slices/${encodeURIComponent(sliceId)}/networks/${encodeURIComponent(networkName)}/public-ips`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function configurePublicIps(
  sliceId: string, networkName: string, routes: string[],
): Promise<PublicIpConfigureResult> {
  return fetchJson(`/slices/${encodeURIComponent(sliceId)}/networks/${encodeURIComponent(networkName)}/public-ips/configure`, {
    method: 'POST',
    body: JSON.stringify({ routes }),
  });
}

// --- SSH key access to slice VMs ---

export interface SliverKeyInfo {
  name: string;
  type: string;
  fingerprint: string;
  description: string;
  expires_on: string;
}

export interface SshKeyUpdateResult {
  status: 'ok' | 'partial' | 'error';
  operation: 'add' | 'remove';
  results: Array<{ node: string; ok: boolean; error: string }>;
}

/** Sliver keys a user registered in the FABRIC portal (your own when email is empty). */
export function listSliverKeys(email = ''): Promise<{ keys: SliverKeyInfo[] }> {
  const q = email ? `?email=${encodeURIComponent(email)}` : '';
  return fetchJson(`/sliver-keys${q}`);
}

export function updateSliceSshKeys(
  sliceId: string,
  body: { nodes?: string[]; sliver_key_name?: string; email?: string; public_key?: string; remove?: boolean },
): Promise<SshKeyUpdateResult> {
  return fetchJson(`/slices/${encodeURIComponent(sliceId)}/ssh-keys`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

// --- Slice export/import ---

export async function exportSlice(name: string): Promise<void> {
  const res = await fetch(`${BASE}/slices/${encodeURIComponent(name)}/export`);
  if (!res.ok) {
    throw await apiError(res);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `${name}.fabric.json`;
  a.click();
  URL.revokeObjectURL(url);
}

export function exportSliceJson(name: string): Promise<SliceModel> {
  return fetchJson(`/slices/${encodeURIComponent(name)}/export`);
}

export function saveToStorage(name: string): Promise<{ status: string; path: string }> {
  return fetchJson(`/slices/${encodeURIComponent(name)}/save-to-storage`, { method: 'POST' });
}

export function listStorageFiles(): Promise<Array<{ name: string; size: number; modified: number }>> {
  return fetchJson('/slices/storage-files');
}

export function openFromStorage(filename: string): Promise<SliceData> {
  return fetchJson('/slices/open-from-storage', {
    method: 'POST',
    body: JSON.stringify({ filename }),
  });
}

export interface SliceModel {
  format: string;
  name: string;
  nodes: Array<{
    name: string;
    site: string;
    cores: number;
    ram: number;
    disk: number;
    image: string;
    post_boot_script?: string;
    components: Array<{ name: string; model: string }>;
  }>;
  networks: Array<{
    name: string;
    type: string;
    interfaces: string[];
    subnet?: string;
    gateway?: string;
    ip_mode?: string;
    interface_ips?: Record<string, string>;
    ip_hints?: Record<string, IpHint>;
  }>;
}

export function importSlice(model: SliceModel): Promise<SliceData> {
  return fetchJson('/slices/import', {
    method: 'POST',
    body: JSON.stringify(model),
  });
}

// --- Templates ---

export interface ScriptArg {
  name: string;
  label: string;
  type: 'string' | 'number' | 'boolean';
  required: boolean;
  default: string;
  description?: string;
  placeholder?: string;
}

export interface ScriptManifest {
  description?: string;
  args: ScriptArg[];
}

export interface TemplateSummary {
  name: string;
  description: string;
  description_short?: string;
  source_slice: string;
  created: string;
  dir_name: string;
  format?: string;
  has_template?: boolean;
  has_cleanup_script?: boolean;
  is_experiment?: boolean;
  weave_config?: { run_script: string; log_file: string; args?: ScriptArg[]; cleanup_script?: string };
}

export function listTemplates(): Promise<TemplateSummary[]> {
  return fetchJson('/templates');
}

export function saveTemplate(data: { name: string; description: string; slice_name: string }): Promise<TemplateSummary & { dir_name?: string; notebook?: string }> {
  return fetchJson('/templates', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export function createBlankArtifact(data: { name: string; description?: string; category?: string }): Promise<{ dir_name: string }> {
  return fetchJson('/templates/create-blank', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export function loadTemplate(name: string, sliceName?: string): Promise<SliceData> {
  return fetchJson(`/templates/${encodeURIComponent(name)}/load`, {
    method: 'POST',
    body: JSON.stringify({ slice_name: sliceName || '' }),
  });
}

export function deleteTemplate(name: string): Promise<{ status: string; name: string }> {
  return fetchJson(`/templates/${encodeURIComponent(name)}`, { method: 'DELETE' });
}

export function updateTemplate(name: string, data: { description: string }): Promise<TemplateSummary> {
  return fetchJson(`/templates/${encodeURIComponent(name)}`, {
    method: 'PUT',
    body: JSON.stringify(data),
  });
}

export function getTemplate(name: string): Promise<TemplateSummary & { model: any; tools: ToolFile[] }> {
  return fetchJson(`/templates/${encodeURIComponent(name)}`);
}

export function readTemplateTool(templateName: string, filename: string): Promise<{ filename: string; content: string }> {
  return fetchJson(`/templates/${encodeURIComponent(templateName)}/tools/${encodeURIComponent(filename)}`);
}

export function writeTemplateTool(templateName: string, filename: string, content: string): Promise<{ filename: string; status: string }> {
  return fetchJson(`/templates/${encodeURIComponent(templateName)}/tools/${encodeURIComponent(filename)}`, {
    method: 'PUT',
    body: JSON.stringify({ content }),
  });
}

export function deleteTemplateTool(templateName: string, filename: string): Promise<{ filename: string; status: string }> {
  return fetchJson(`/templates/${encodeURIComponent(templateName)}/tools/${encodeURIComponent(filename)}`, { method: 'DELETE' });
}

export function runWeaveScript(
  templateName: string,
  script: string,
  args: Record<string, string> | undefined,
  onMessage: (data: { type: string; message: string }) => void,
): AbortController {
  const controller = new AbortController();
  fetch(`${BASE}/templates/${encodeURIComponent(templateName)}/run-script/${script}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ args: args || {} }),
    signal: controller.signal,
  }).then(async (res) => {
    if (!res.ok) {
      const detail = await res.text();
      onMessage({ type: 'error', message: `API error ${res.status}: ${detail}` });
      return;
    }
    const reader = res.body?.getReader();
    if (!reader) return;
    const decoder = new TextDecoder();
    let buf = '';
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split('\n');
      buf = lines.pop() || '';
      for (const line of lines) {
        if (line.startsWith('data: ')) {
          try { onMessage(JSON.parse(line.slice(6))); } catch {}
        }
      }
    }
  }).catch((e) => {
    if (e.name !== 'AbortError') {
      onMessage({ type: 'error', message: e.message });
    }
  });
  return controller;
}

// --- Background Runs ---

export interface BackgroundRun {
  run_id: string;
  weave_dir_name: string;
  weave_name: string;
  script: string;
  slice_name: string;
  status: 'running' | 'done' | 'error' | 'interrupted' | 'unknown';
  started_at: string;
  finished_at: string | null;
  exit_code: number | null;
}

export function startBackgroundRun(
  templateName: string,
  script: string,
  args?: Record<string, string>,
): Promise<{ run_id: string; status: string }> {
  return fetchJson(`/templates/${encodeURIComponent(templateName)}/start-run/${script}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ args: args || {} }),
  });
}

export function listBackgroundRuns(): Promise<BackgroundRun[]> {
  return fetchJson('/templates/runs');
}

export function getBackgroundRun(runId: string): Promise<BackgroundRun> {
  return fetchJson(`/templates/runs/${encodeURIComponent(runId)}`);
}

export function getBackgroundRunOutput(
  runId: string,
  offset: number = 0,
): Promise<{ output: string; offset: number; status: string; explanation?: FailureExplanation }> {
  return fetchJson(`/templates/runs/${encodeURIComponent(runId)}/output?offset=${offset}`);
}

export function stopBackgroundRun(runId: string): Promise<{ status: string }> {
  return fetchJson(`/templates/runs/${encodeURIComponent(runId)}/stop`, { method: 'POST' });
}

export function deleteBackgroundRun(runId: string): Promise<{ status: string }> {
  return fetchJson(`/templates/runs/${encodeURIComponent(runId)}`, { method: 'DELETE' });
}

export function getWeaveLog(
  dirName: string,
  offset: number = 0,
): Promise<{ output: string; offset: number }> {
  return fetchJson(`/templates/${encodeURIComponent(dirName)}/weave-log?offset=${offset}`);
}

// --- VM Templates ---

export function listVmTemplates(): Promise<VMTemplateSummary[]> {
  return fetchJson('/vm-templates');
}

export function getVmTemplate(name: string): Promise<VMTemplateDetail> {
  return fetchJson(`/vm-templates/${encodeURIComponent(name)}`);
}

export function getVmTemplateVariant(name: string, image: string): Promise<VMTemplateVariantDetail> {
  return fetchJson(`/vm-templates/${encodeURIComponent(name)}/variant/${encodeURIComponent(image)}`);
}

export function saveVmTemplate(data: {
  name: string; description: string; image: string; boot_config: BootConfig;
  cores?: number; ram?: number; disk?: number; site?: string; host?: string;
  image_type?: string; username?: string; instance_type?: string;
  components?: Array<{ name: string; model: string }>;
}): Promise<VMTemplateDetail> {
  return fetchJson('/vm-templates', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export function updateVmTemplate(name: string, data: { description?: string; image?: string; boot_config?: BootConfig }): Promise<VMTemplateDetail> {
  return fetchJson(`/vm-templates/${encodeURIComponent(name)}`, {
    method: 'PUT',
    body: JSON.stringify(data),
  });
}

export function deleteVmTemplate(name: string): Promise<{ status: string; name: string }> {
  return fetchJson(`/vm-templates/${encodeURIComponent(name)}`, { method: 'DELETE' });
}

export function readVmTemplateTool(templateName: string, filename: string): Promise<{ filename: string; content: string }> {
  return fetchJson(`/vm-templates/${encodeURIComponent(templateName)}/tools/${encodeURIComponent(filename)}`);
}

export function writeVmTemplateTool(templateName: string, filename: string, content: string): Promise<{ filename: string; status: string }> {
  return fetchJson(`/vm-templates/${encodeURIComponent(templateName)}/tools/${encodeURIComponent(filename)}`, {
    method: 'PUT',
    body: JSON.stringify({ content }),
  });
}

export function deleteVmTemplateTool(templateName: string, filename: string): Promise<{ filename: string; status: string }> {
  return fetchJson(`/vm-templates/${encodeURIComponent(templateName)}/tools/${encodeURIComponent(filename)}`, { method: 'DELETE' });
}

// --- Resources ---

export function listSites(maxAge?: number): Promise<SiteInfo[]> {
  const params = maxAge !== undefined ? `?max_age=${maxAge}` : '';
  return fetchJson(`/sites${params}`);
}

export function listLinks(maxAge?: number): Promise<LinkInfo[]> {
  const params = maxAge !== undefined ? `?max_age=${maxAge}` : '';
  return fetchJson(`/links${params}`);
}

/** Backbone paths between two sites; pass `hops` to also evaluate that route. */
export function findLinkPaths(
  source: string,
  dest: string,
  opts: { bandwidth?: number; hops?: string[]; limit?: number } = {},
): Promise<BackbonePathsResult> {
  const params = new URLSearchParams({ source, dest });
  if (opts.bandwidth !== undefined) params.set('bandwidth', String(opts.bandwidth));
  if (opts.hops !== undefined) params.set('hops', opts.hops.join(','));
  if (opts.limit !== undefined) params.set('limit', String(opts.limit));
  return fetchJson(`/links/paths?${params.toString()}`);
}

export function listFacilityPorts(maxAge?: number): Promise<FacilityPortInfo[]> {
  const params = maxAge !== undefined ? `?max_age=${maxAge}` : '';
  return fetchJson(`/facility-ports${params}`);
}

export function getSiteDetail(name: string): Promise<SiteDetail> {
  return fetchJson(`/sites/${encodeURIComponent(name)}`);
}

export function listSiteHosts(siteName: string): Promise<HostInfo[]> {
  return fetchJson(`/sites/${encodeURIComponent(siteName)}/hosts`);
}

export function resolveSites(sliceName: string, overrides?: Record<string, string>, resolveAll?: boolean): Promise<SliceData> {
  return fetchJson(`/slices/${encodeURIComponent(sliceName)}/resolve-sites`, {
    method: 'POST',
    body: JSON.stringify({ group_overrides: overrides || {}, resolve_all: resolveAll || false }),
  });
}

export interface SliceAvailabilityResult {
  feasible_now: boolean;
  next_slot: { start: string } | null;
  slots: Array<{ start: string; end?: string }>;
  node_requirements: Array<{ name: string; cores: number; ram: number; disk: number; site?: string; components?: string[] }>;
  message: string;
}

/** Windows where the whole draft fits: ``duration_hours`` long, within the next ``days`` (defaults 24 h, 7 days). */
export function checkSliceAvailability(
  nameOrId: string,
  query?: { duration_hours?: number; days?: number; max_results?: number },
): Promise<SliceAvailabilityResult> {
  return fetchJson(`/slices/${encodeURIComponent(nameOrId)}/check-availability`, query
    ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(query) }
    : { method: 'POST' });
}

export function getSiteMetrics(name: string): Promise<SiteMetrics> {
  return fetchJson(`/metrics/site/${encodeURIComponent(name)}`);
}

export function getLinkMetrics(siteA: string, siteB: string): Promise<LinkMetrics> {
  return fetchJson(`/metrics/link/${encodeURIComponent(siteA)}/${encodeURIComponent(siteB)}`);
}

export function listImages(): Promise<string[]> {
  return fetchJson('/images');
}

export function listComponentModels(): Promise<ComponentModel[]> {
  return fetchJson('/component-models');
}

// --- Config ---

export function getConfig(): Promise<ConfigStatus> {
  return fetchJson('/config');
}

export function getAiTools(): Promise<Record<string, boolean>> {
  return fetchJson('/config/ai-tools');
}

export interface AIModelEntry {
  id: string;
  name: string;
  healthy?: boolean;
  model_type?: string;
  endpoint_style?: 'auto' | 'chat' | 'responses' | 'non-chat';
  context_length?: number;
  tier?: string;
  supports_tools?: boolean;
  warnings?: string[];
}
export interface AIModelsResponse {
  fabric: AIModelEntry[];
  nrp: AIModelEntry[];
  custom?: Record<string, AIModelEntry[]>;
  default: string;
  has_key: { fabric: boolean; nrp: boolean };
  models: string[];       // backward compat
  nrp_models: string[];   // backward compat
}
export function getAiModels(): Promise<AIModelsResponse> {
  return fetchJson('/ai/models');
}

export function getDefaultModel(): Promise<{ default: string; source: string }> {
  return fetchJson('/ai/models/default');
}

export function setDefaultModel(model: string, source?: string): Promise<{ default: string; source: string }> {
  return fetchJson('/ai/models/default', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model, source: source || '' }),
  });
}

export function refreshAiModels(): Promise<{ added: number; removed: number; updated: number; message: string }> {
  return fetchJson('/ai/models/refresh', { method: 'POST' });
}

export function testModelHealth(model: string, source?: string): Promise<{ healthy: boolean; latency_ms: number; error: string; model: string; source: string }> {
  return fetchJson('/ai/models/test', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model, source: source || 'fabric' }),
  });
}

export function refreshModelHealth(): Promise<AIModelsResponse> {
  return fetchJson('/ai/models/refresh', { method: 'POST' });
}

export interface AIModelCapabilities {
  model: string;
  id: string;
  provider: string;
  found: boolean;
  healthy?: boolean | null;
  model_type: string;
  endpoint_style: 'auto' | 'chat' | 'responses' | 'non-chat';
  context_length?: number;
  tier?: string;
  supports_tools: boolean;
  warnings: string[];
}

export function getModelCapabilities(model: string, source?: string): Promise<AIModelCapabilities> {
  const params = source ? `?source=${encodeURIComponent(source)}` : '';
  return fetchJson(`/ai/models/${encodeURIComponent(model)}/capabilities${params}`);
}

// --- Chameleon Cloud ---

import type { ChameleonSite, ChameleonLease, ChameleonInstance, ChameleonImage, ChameleonStatus, ChameleonTestResult, ChameleonNetwork, ChameleonNodeTypeDetail, ChameleonDraft, ChameleonSlice, ChameleonFacilityPortList } from '../types/chameleon';

function isLegacyChameleonLeaseRecord(value: unknown): boolean {
  const row = value as any;
  return Boolean(row && Array.isArray(row.reservations) && (row.start_date || row.end_date || row._site));
}

function chameleonSlicesOnly<T extends ChameleonDraft | ChameleonSlice>(items: T[]): T[] {
  return items.filter(item => !isLegacyChameleonLeaseRecord(item));
}

export function getChameleonStatus(): Promise<ChameleonStatus> {
  return fetchJson('/chameleon/status');
}

// --- SPHERE / MergeTB ---
export function getSphereStatus(): Promise<import('../types/sphere').SphereStatus> {
  return fetchJson('/sphere/status');
}

export function listSphereProjects(): Promise<string[]> {
  return fetchJson('/sphere/projects');
}

export function listSphereRealizations(params?: { project?: string; all?: boolean; summary?: boolean; state?: boolean }): Promise<import('../types/sphere').SphereRealization[]> {
  const q = new URLSearchParams();
  if (params?.project) q.set('project', params.project);
  if (params?.all) q.set('all', 'true');
  if (params?.summary) q.set('summary', 'true');
  if (params?.state) q.set('state', 'true');
  const qs = q.toString();
  return fetchJson(`/sphere/realizations${qs ? `?${qs}` : ''}`);
}

export function getSphereRealizationGraph(experiment: string, realization: string, project?: string): Promise<import('../types/sphere').SphereGraph> {
  const qs = project ? `?project=${encodeURIComponent(project)}` : '';
  return fetchJson(`/sphere/realizations/${encodeURIComponent(experiment)}/${encodeURIComponent(realization)}/graph${qs}`);
}

export async function uploadSphereFile(
  file: File, experiment: string, realization: string, node: string, xdc: string, project?: string, dest?: string,
): Promise<{ ok: boolean; node: string; path: string }> {
  const form = new FormData();
  form.append('file', file);
  form.append('experiment', experiment);
  form.append('realization', realization);
  form.append('node', node);
  form.append('xdc', xdc);
  if (project) form.append('project', project);
  if (dest) form.append('dest', dest);
  const res = await fetch(`${BASE}/sphere/upload`, { method: 'POST', body: form });
  if (!res.ok) throw await apiError(res);
  return res.json();
}

export interface SphereFileEntry { name: string; size: number; dir: boolean; symlink: boolean }

function sphereFileQuery(experiment: string, realization: string, node: string, xdc: string, path: string, project?: string): string {
  const q = new URLSearchParams({ experiment, realization, node, xdc, path });
  if (project) q.set('project', project);
  return q.toString();
}

export function listSphereFiles(
  experiment: string, realization: string, node: string, xdc: string, path: string, project?: string,
): Promise<{ path: string; entries: SphereFileEntry[] }> {
  return fetchJson(`/sphere/files?${sphereFileQuery(experiment, realization, node, xdc, path, project)}`);
}

export function sphereFileDownloadUrl(
  experiment: string, realization: string, node: string, xdc: string, path: string, project?: string,
): string {
  return `${BASE}/sphere/files/download?${sphereFileQuery(experiment, realization, node, xdc, path, project)}`;
}

export function deleteSphereFile(
  experiment: string, realization: string, node: string, xdc: string, path: string, project?: string,
): Promise<any> {
  return fetchJson('/sphere/files/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ experiment, realization, node, xdc, path, project: project || null }),
  });
}

// --- SPHERE node file ops (FileEntry-shaped, for the dual-panel FileTransferView) ---
export interface SphereNodeRef { experiment: string; realization: string; node: string; xdc: string; project?: string }
const sphereBody = (r: SphereNodeRef, extra: Record<string, any>) =>
  JSON.stringify({ experiment: r.experiment, realization: r.realization, node: r.node, xdc: r.xdc, project: r.project || null, ...extra });

export async function listSphereNodeFiles(r: SphereNodeRef, path: string): Promise<FileEntry[]> {
  const res = await listSphereFiles(r.experiment, r.realization, r.node, r.xdc, path || '.', r.project);
  return res.entries.map(e => ({ name: e.name, type: e.dir ? 'dir' : 'file', size: e.size, modified: '' }));
}

export function sphereNodeMkdir(r: SphereNodeRef, path: string): Promise<{ created: string }> {
  return fetchJson('/sphere/files/mkdir', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: sphereBody(r, { path }) });
}

export function sphereNodeDelete(r: SphereNodeRef, path: string): Promise<{ deleted: string }> {
  return deleteSphereFile(r.experiment, r.realization, r.node, r.xdc, path, r.project).then(() => ({ deleted: path }));
}

export function readSphereNodeFile(r: SphereNodeRef, path: string): Promise<{ path: string; content: string }> {
  return fetchJson('/sphere/files/read', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: sphereBody(r, { path }) });
}

export function writeSphereNodeFile(r: SphereNodeRef, path: string, content: string): Promise<{ path: string; status: string }> {
  return fetchJson('/sphere/files/write', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: sphereBody(r, { path, content }) });
}

/** Upload files to a node dir by looping the single-file upload endpoint. */
export async function uploadDirectToSphere(r: SphereNodeRef, destPath: string, files: FileList | File[]): Promise<{ uploaded: string[] }> {
  const uploaded: string[] = [];
  for (const f of Array.from(files)) {
    await uploadSphereFile(f, r.experiment, r.realization, r.node, r.xdc, r.project, destPath);
    uploaded.push(f.name);
  }
  return { uploaded };
}

/** Upload files preserving relative paths (folder drag-drop): mkdir then upload. */
export async function uploadDirectToSphereWithPaths(r: SphereNodeRef, destPath: string, entries: Array<{ file: File; relativePath: string }>): Promise<{ uploaded: string[] }> {
  const uploaded: string[] = [];
  const madeDirs = new Set<string>();
  for (const { file, relativePath } of entries) {
    const rel = relativePath.replace(/\\/g, '/');
    const dir = rel.includes('/') ? rel.slice(0, rel.lastIndexOf('/')) : '';
    const targetDir = dir ? `${destPath}/${dir}` : destPath;
    if (dir && !madeDirs.has(targetDir)) { await sphereNodeMkdir(r, targetDir); madeDirs.add(targetDir); }
    await uploadSphereFile(file, r.experiment, r.realization, r.node, r.xdc, r.project, targetDir);
    uploaded.push(rel);
  }
  return { uploaded };
}

async function blobSave(url: string, filename: string): Promise<void> {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Download failed: ${res.status}`);
  const blob = await res.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  URL.revokeObjectURL(a.href);
}

export function downloadDirectFromSphere(r: SphereNodeRef, remotePath: string): Promise<void> {
  return blobSave(sphereFileDownloadUrl(r.experiment, r.realization, r.node, r.xdc, remotePath, r.project), remotePath.split('/').pop() || 'download');
}

export function downloadFolderFromSphere(r: SphereNodeRef, remotePath: string): Promise<void> {
  const q = sphereFileQuery(r.experiment, r.realization, r.node, r.xdc, remotePath, r.project);
  return blobSave(`${BASE}/sphere/files/download-folder?${q}`, `${remotePath.split('/').pop() || 'folder'}.tgz`);
}

/** Fetch a container file as a File object (for cross-panel transfer). */
export async function fetchContainerFile(path: string): Promise<File> {
  const res = await fetch(`${BASE}/files/download?path=${encodeURIComponent(path)}`);
  if (!res.ok) throw new Error(`fetch failed ${res.status}`);
  return new File([await res.blob()], path.split('/').pop() || 'file');
}

/** Fetch a SPHERE node file as a File object (for cross-panel transfer). */
export async function fetchSphereNodeFile(r: SphereNodeRef, path: string): Promise<File> {
  const res = await fetch(sphereFileDownloadUrl(r.experiment, r.realization, r.node, r.xdc, path, r.project));
  if (!res.ok) throw new Error(`fetch failed ${res.status}`);
  return new File([await res.blob()], path.split('/').pop() || 'file');
}

export function getSphereInventory(project?: string): Promise<{ facilities: any[]; resources: any[]; pools: any[] }> {
  const qs = project ? `?project=${encodeURIComponent(project)}` : '';
  return fetchJson(`/sphere/inventory${qs}`);
}

export function listSphereExperiments(project?: string): Promise<any[]> {
  const qs = project ? `?project=${encodeURIComponent(project)}` : '';
  return fetchJson(`/sphere/experiments${qs}`);
}

export function createSphereExperiment(experiment: string, description?: string, project?: string): Promise<any> {
  return fetchJson('/sphere/experiments', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ experiment, description: description || '', project: project || null }),
  });
}

export function deleteSphereExperiment(experiment: string, project?: string): Promise<any> {
  const qs = project ? `?project=${encodeURIComponent(project)}` : '';
  return fetchJson(`/sphere/experiments/${encodeURIComponent(experiment)}${qs}`, { method: 'DELETE' });
}

export function getSphereExperimentModel(experiment: string, project?: string): Promise<{
  found: boolean; revision?: string;
  nodes: Array<{ name: string; facility?: string }>;
  links: Array<{ members: string[]; addrs: Record<string, string> }>;
}> {
  const qs = project ? `?project=${encodeURIComponent(project)}` : '';
  return fetchJson(`/sphere/experiments/${encodeURIComponent(experiment)}/model${qs}`);
}

export function packageSphereExperiment(
  experiment: string,
  body: {
    name: string;
    description?: string;
    realization?: string;
    scripts?: Array<{ name: string; content: string; target?: string }>;
    include_notebook?: boolean;
    tags?: string[];
    project?: string;
  },
): Promise<{ dir_name: string; path: string; files: string[]; format: string }> {
  return fetchJson(`/sphere/experiments/${encodeURIComponent(experiment)}/package`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      name: body.name,
      description: body.description || '',
      realization: body.realization || 'r0',
      scripts: body.scripts || [],
      include_notebook: body.include_notebook !== false,
      tags: body.tags || null,
      project: body.project || null,
    }),
  });
}

// Sentinel "node" value that targets the XDC container itself (its own
// filesystem / JupyterLab home) rather than an experiment node. Recognized by
// the SPHERE file-manager routes.
export const SPHERE_XDC_TARGET = '__xdc__';

export function seedSphereWeaveToXdc(
  xdc: string, weave: string, project?: string, dest?: string,
): Promise<{ ok: boolean; xdc: string; dest: string; files: number }> {
  return fetchJson(`/sphere/xdcs/${encodeURIComponent(xdc)}/seed-weave`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ weave, dest: dest || null, project: project || null }),
  });
}

export function compileSphereModel(model: string, project?: string): Promise<{ success: boolean; errors?: string[]; network?: string }> {
  return fetchJson('/sphere/models/compile', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model, project: project || null }),
  });
}

export function pushSphereModel(model: string, experiment: string, tag?: string, project?: string): Promise<any> {
  return fetchJson('/sphere/models', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model, experiment, tag: tag || null, project: project || null }),
  });
}

export function realizeSphere(experiment: string, realization: string, opts?: { tag?: string; branch?: string; revision?: string; duration?: string }, project?: string): Promise<any> {
  return fetchJson('/sphere/realizations', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ experiment, realization, ...(opts || {}), project: project || null }),
  });
}

export function relinquishSphere(experiment: string, realization: string, project?: string): Promise<any> {
  const qs = project ? `?project=${encodeURIComponent(project)}` : '';
  return fetchJson(`/sphere/realizations/${encodeURIComponent(experiment)}/${encodeURIComponent(realization)}${qs}`, { method: 'DELETE' });
}

export function materializeSphere(experiment: string, realization: string, project?: string): Promise<any> {
  return fetchJson('/sphere/materializations', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ experiment, realization, project: project || null }),
  });
}

export function dematerializeSphere(experiment: string, realization: string, project?: string): Promise<any> {
  const qs = project ? `?project=${encodeURIComponent(project)}` : '';
  return fetchJson(`/sphere/materializations/${encodeURIComponent(experiment)}/${encodeURIComponent(realization)}${qs}`, { method: 'DELETE' });
}

export function getSphereMaterialization(experiment: string, realization: string, project?: string): Promise<any> {
  const qs = project ? `?project=${encodeURIComponent(project)}` : '';
  return fetchJson(`/sphere/materializations/${encodeURIComponent(experiment)}/${encodeURIComponent(realization)}${qs}`);
}

// --- SPHERE XDCs (Experiment Data Conduits — jump containers for node access) ---
export function listSphereXdcs(project?: string, withStatus = false): Promise<import('../types/sphere').SphereXdc[]> {
  const q = new URLSearchParams();
  if (project) q.set('project', project);
  if (withStatus) q.set('status', 'true');
  const qs = q.toString();
  return fetchJson(`/sphere/xdcs${qs ? `?${qs}` : ''}`);
}

export function createSphereXdc(xdc: string, type: 'shared' | 'personal' = 'shared', project?: string): Promise<any> {
  return fetchJson('/sphere/xdcs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ xdc, type, project: project || null }),
  });
}

export function deleteSphereXdc(xdc: string, project?: string): Promise<any> {
  const qs = project ? `?project=${encodeURIComponent(project)}` : '';
  return fetchJson(`/sphere/xdcs/${encodeURIComponent(xdc)}${qs}`, { method: 'DELETE' });
}

export function attachSphereXdc(xdc: string, experiment: string, realization: string, project?: string): Promise<any> {
  return fetchJson(`/sphere/xdcs/${encodeURIComponent(xdc)}/attach`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ experiment, realization, project: project || null }),
  });
}

export function detachSphereXdc(xdc: string, experiment: string, realization: string, project?: string): Promise<any> {
  return fetchJson(`/sphere/xdcs/${encodeURIComponent(xdc)}/detach`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ experiment, realization, project: project || null }),
  });
}

export function getChameleonSites(): Promise<ChameleonSite[]> {
  return fetchJson('/chameleon/sites');
}

export function getChameleonAvailability(site: string): Promise<{ hosts: any[]; flavors: any[]; site: string }> {
  return fetchJson(`/chameleon/sites/${encodeURIComponent(site)}/availability`);
}

export function getChameleonNodeTypes(site: string): Promise<{ site: string; node_types: Array<{ node_type: string; total: number; reservable: number; cpu_arch: string }> }> {
  return fetchJson(`/chameleon/sites/${encodeURIComponent(site)}/node-types`);
}

export function getChameleonImages(site: string): Promise<ChameleonImage[]> {
  return fetchJson(`/chameleon/sites/${encodeURIComponent(site)}/images`);
}

export function listChameleonLeases(site?: string): Promise<ChameleonLease[]> {
  const params = site ? `?site=${encodeURIComponent(site)}` : '';
  return fetchJson(`/chameleon/leases${params}`);
}

export function getChameleonLease(leaseId: string, site: string): Promise<ChameleonLease> {
  return fetchJson(`/chameleon/leases/${leaseId}?site=${encodeURIComponent(site)}`);
}

export function createChameleonLease(params: { site: string; name: string; node_type: string; node_count: number; duration_hours: number }): Promise<ChameleonLease> {
  return fetchJson('/chameleon/leases', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
}

export function extendChameleonLease(leaseId: string, site: string, hours: number): Promise<ChameleonLease> {
  return fetchJson(`/chameleon/leases/${leaseId}/extend`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site, hours }),
  });
}

export function deleteChameleonLease(leaseId: string, site: string): Promise<void> {
  return fetchJson(`/chameleon/leases/${leaseId}?site=${encodeURIComponent(site)}`, { method: 'DELETE' });
}

export function listChameleonInstances(site?: string): Promise<ChameleonInstance[]> {
  const params = site ? `?site=${encodeURIComponent(site)}` : '';
  return fetchJson(`/chameleon/instances${params}`);
}

export function createChameleonInstance(params: { site: string; name: string; lease_id: string; reservation_id?: string; image_id: string; key_name?: string; network_id?: string; network_ids?: string[] }): Promise<ChameleonInstance> {
  return fetchJson('/chameleon/instances', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
}

export function deleteChameleonInstance(instanceId: string, site: string): Promise<void> {
  return fetchJson(`/chameleon/instances/${instanceId}?site=${encodeURIComponent(site)}`, { method: 'DELETE' });
}

export function getChameleonSliceNodes(sliceName: string): Promise<Array<{ name: string; site: string; node_type: string; image_id?: string; connection_type?: string; status?: string }>> {
  return fetchJson(`/chameleon/slice-nodes/${encodeURIComponent(sliceName)}`);
}

export function addChameleonSliceNode(sliceName: string, node: { name: string; site: string; node_type: string; image_id?: string; connection_type?: string; vlan?: string; fabric_site?: string; floating_ip?: boolean }): Promise<{ chameleon_nodes: any[] }> {
  return fetchJson(`/chameleon/slice-nodes/${encodeURIComponent(sliceName)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(node),
  });
}

export function removeChameleonSliceNode(sliceName: string, nodeName: string): Promise<{ chameleon_nodes: any[] }> {
  return fetchJson(`/chameleon/slice-nodes/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}`, { method: 'DELETE' });
}

export function updateChameleonSliceNode(sliceName: string, nodeName: string, updates: { floating_ip?: boolean; site?: string; node_type?: string; image_id?: string; connection_type?: string }): Promise<{ chameleon_nodes: any[] }> {
  return fetchJson(`/chameleon/slice-nodes/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(updates),
  });
}

export function findChameleonAvailability(params: { site: string; node_type: string; node_count: number; duration_hours: number }): Promise<{ earliest_start: string | null; available_now: number; total: number; error: string }> {
  return fetchJson('/chameleon/find-availability', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
}

export function getChameleonGraph(): Promise<{ nodes: any[]; edges: any[] }> {
  return fetchJson('/chameleon/graph');
}

export function testChameleonConnection(site: string): Promise<Record<string, ChameleonTestResult>> {
  return fetchJson('/chameleon/test', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site }),
  });
}

export interface ChameleonPasswordProjectOption {
  name: string;
  sites: Record<string, string>;
  site_count: number;
}

export interface ChameleonPasswordProjectsResponse {
  sites: Record<string, { ok: boolean; projects: Array<{ id: string; name: string }>; error: string }>;
  projects: ChameleonPasswordProjectOption[];
}

export function listChameleonPasswordAuthProjects(params: {
  username: string;
  password: string;
  sites?: string[];
}): Promise<ChameleonPasswordProjectsResponse> {
  return fetchJson('/chameleon/password-auth/projects', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
}

// Instance actions
export function rebootChameleonInstance(instanceId: string, site: string, type?: string): Promise<{ status: string }> {
  return fetchJson(`/chameleon/instances/${instanceId}/reboot`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site, type: type || 'SOFT' }),
  });
}

export function stopChameleonInstance(instanceId: string, site: string): Promise<{ status: string }> {
  return fetchJson(`/chameleon/instances/${instanceId}/stop`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site }),
  });
}

export function startChameleonInstance(instanceId: string, site: string): Promise<{ status: string }> {
  return fetchJson(`/chameleon/instances/${instanceId}/start`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site }),
  });
}

export function assignChameleonFloatingIp(instanceId: string, site: string): Promise<{ instance_id: string; floating_ip: string; fip_id: string }> {
  return fetchJson(`/chameleon/instances/${instanceId}/associate-ip`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site }),
  });
}

export function disassociateChameleonIp(instanceId: string, site: string, floatingIp: string): Promise<{ status: string }> {
  return fetchJson(`/chameleon/instances/${instanceId}/disassociate-ip`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site, floating_ip: floatingIp }),
  });
}

// Networks
export function listChameleonNetworks(site?: string): Promise<ChameleonNetwork[]> {
  const params = site ? `?site=${encodeURIComponent(site)}` : '';
  return fetchJson(`/chameleon/networks${params}`);
}

export function listChameleonFacilityPorts(site: string, fabricSite?: string): Promise<ChameleonFacilityPortList> {
  const params = new URLSearchParams({ site });
  if (fabricSite) params.set('fabric_site', fabricSite);
  return fetchJson(`/chameleon/facility-ports?${params.toString()}`);
}

export function createChameleonNetwork(params: { site: string; name: string; cidr?: string; vlan?: number | string; physical_network?: string }): Promise<ChameleonNetwork> {
  return fetchJson('/chameleon/networks', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
}

export function deleteChameleonNetwork(networkId: string, site: string): Promise<void> {
  return fetchJson(`/chameleon/networks/${networkId}?site=${encodeURIComponent(site)}`, { method: 'DELETE' });
}

// OpenStack resources — key pairs, floating IPs, security groups
export function ensureChameleonNetwork(site: string): Promise<{ network_id: string; network_name: string; type: string }> {
  return fetchJson(`/chameleon/sites/${encodeURIComponent(site)}/ensure-network`, { method: 'POST' });
}

export function ensureChameleonBastion(sliceId: string, params: { site: string; experiment_net_id?: string; reservation_id?: string }): Promise<{ status: string; instance_id: string; floating_ip: string; site: string }> {
  return fetchJson(`/chameleon/slices/${sliceId}/ensure-bastion`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
}

export function importChameleonReservation(sliceId: string, site: string, leaseId: string, options: { instance_ids?: string[]; instance_names?: string[]; include_lease?: boolean } = {}): Promise<any> {
  return fetchJson(`/chameleon/slices/${sliceId}/import-reservation`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site, lease_id: leaseId, ...options }),
  });
}

export function ensureChameleonKeypair(site: string): Promise<{ name: string; status: string; key_path: string }> {
  return fetchJson('/chameleon/keypairs/ensure', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site }),
  });
}

export function listChameleonKeypairs(site?: string): Promise<any[]> {
  return fetchJson(`/chameleon/keypairs${site ? '?site=' + encodeURIComponent(site) : ''}`);
}
export function createChameleonKeypair(params: { site: string; name: string; public_key?: string }): Promise<any> {
  return fetchJson('/chameleon/keypairs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(params) });
}
export function deleteChameleonKeypair(name: string, site: string): Promise<void> {
  return fetchJson(`/chameleon/keypairs/${encodeURIComponent(name)}?site=${encodeURIComponent(site)}`, { method: 'DELETE' });
}
export async function uploadChameleonKeypairPrivateKey(site: string, name: string, privateKey: File): Promise<{ status: string; site: string; name: string; key_path: string; has_private_key: boolean }> {
  const form = new FormData();
  form.append('private_key', privateKey);
  const res = await fetch(`${BASE}/chameleon/keypairs/${encodeURIComponent(name)}/private-key?site=${encodeURIComponent(site)}`, { method: 'POST', body: form });
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json();
}
export function listChameleonFloatingIps(site?: string): Promise<any[]> {
  return fetchJson(`/chameleon/floating-ips${site ? '?site=' + encodeURIComponent(site) : ''}`);
}
export function listChameleonSecurityGroups(site?: string): Promise<any[]> {
  return fetchJson(`/chameleon/security-groups${site ? '?site=' + encodeURIComponent(site) : ''}`);
}
export function deleteChameleonSecurityGroup(sgId: string, site: string): Promise<void> {
  return fetchJson(`/chameleon/security-groups/${encodeURIComponent(sgId)}?site=${encodeURIComponent(site)}`, { method: 'DELETE' });
}
export function allocateChameleonFloatingIp(site: string, network?: string): Promise<any> {
  return fetchJson('/chameleon/floating-ips', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ site, network: network || 'public' }) });
}
export function releaseChameleonFloatingIp(ipId: string, site: string): Promise<void> {
  return fetchJson(`/chameleon/floating-ips/${encodeURIComponent(ipId)}?site=${encodeURIComponent(site)}`, { method: 'DELETE' });
}
export function associateChameleonFloatingIp(ipId: string, site: string, portId: string): Promise<any> {
  return fetchJson(`/chameleon/floating-ips/${encodeURIComponent(ipId)}/associate`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ site, port_id: portId }) });
}
export function createChameleonSecurityGroup(params: { site: string; name: string; description?: string }): Promise<any> {
  return fetchJson('/chameleon/security-groups', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(params) });
}
export function addChameleonSecurityGroupRule(sgId: string, rule: { site: string; direction: string; protocol?: string; port_range_min?: number; port_range_max?: number; remote_ip_prefix?: string; ethertype?: string }): Promise<any> {
  return fetchJson(`/chameleon/security-groups/${encodeURIComponent(sgId)}/rules`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(rule) });
}
export function deleteChameleonSecurityGroupRule(sgId: string, ruleId: string, site: string): Promise<void> {
  return fetchJson(`/chameleon/security-groups/${encodeURIComponent(sgId)}/rules/${encodeURIComponent(ruleId)}?site=${encodeURIComponent(site)}`, { method: 'DELETE' });
}

// Enhanced node types with hardware detail
export function getChameleonNodeTypesDetail(site: string): Promise<{ site: string; node_types: ChameleonNodeTypeDetail[] }> {
  return fetchJson(`/chameleon/sites/${encodeURIComponent(site)}/node-types/detail`);
}

// Schedule calendar
export interface ChameleonCalendarData {
  time_range: { start: string; end: string };
  sites: Array<{
    name: string;
    node_types: Array<{ node_type: string; total: number; reservable: number }>;
    leases: ChameleonLease[];
  }>;
}

export function getChameleonScheduleCalendar(days?: number): Promise<ChameleonCalendarData> {
  const params = days !== undefined ? `?days=${days}` : '';
  return fetchJson(`/chameleon/schedule/calendar${params}`);
}

// --- Chameleon Drafts ---

export function listChameleonDrafts(): Promise<ChameleonDraft[]> {
  return fetchJson<ChameleonDraft[]>('/chameleon/drafts').then(chameleonSlicesOnly);
}

export function createChameleonDraft(params: { name: string; site?: string }): Promise<ChameleonDraft> {
  return fetchJson('/chameleon/drafts', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(params) });
}

export function getChameleonDraft(draftId: string): Promise<ChameleonDraft> {
  return fetchJson(`/chameleon/drafts/${draftId}`);
}

export function deleteChameleonDraft(draftId: string, deleteResources: boolean = false): Promise<{ status: string; draft_id: string; cleanup_errors?: string[] }> {
  const params = deleteResources ? '?delete_resources=true' : '';
  return fetchJson(`/chameleon/drafts/${draftId}${params}`, { method: 'DELETE' });
}

export function addChameleonDraftNode(draftId: string, node: { name: string; node_type: string; image: string; count?: number; site: string; key_name?: string }): Promise<ChameleonDraft> {
  return fetchJson(`/chameleon/drafts/${draftId}/nodes`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(node) });
}

export function removeChameleonDraftNode(draftId: string, nodeId: string): Promise<ChameleonDraft> {
  return fetchJson(`/chameleon/drafts/${draftId}/nodes/${nodeId}`, { method: 'DELETE' });
}

export function updateChameleonDraftNode(draftId: string, nodeId: string, updates: { name?: string; node_type?: string; image?: string; count?: number; site?: string; key_name?: string }): Promise<ChameleonDraft> {
  return fetchJson(`/chameleon/drafts/${draftId}/nodes/${nodeId}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(updates) });
}

export function updateChameleonNodeNetwork(draftId: string, nodeId: string, network: { id: string; name: string } | null): Promise<ChameleonDraft> {
  return fetchJson(`/chameleon/drafts/${draftId}/nodes/${nodeId}/network`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(network) });
}

export function updateChameleonNodeInterfaces(draftId: string, nodeId: string, interfaces: Array<{ nic: number; network: { id: string; name: string } | null }>): Promise<ChameleonDraft> {
  return fetchJson(`/chameleon/drafts/${draftId}/nodes/${nodeId}/interfaces`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(interfaces) });
}

export function addChameleonDraftNetwork(draftId: string, net: { name: string; connected_nodes: string[] }): Promise<ChameleonDraft> {
  return fetchJson(`/chameleon/drafts/${draftId}/networks`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(net) });
}

export function removeChameleonDraftNetwork(draftId: string, networkId: string): Promise<ChameleonDraft> {
  return fetchJson(`/chameleon/drafts/${draftId}/networks/${networkId}`, { method: 'DELETE' });
}

export function deployChameleonDraft(draftId: string, params: { lease_name?: string; duration_hours?: number; start_date?: string; existing_lease_ids?: Record<string, string>; full_deploy?: boolean }): Promise<import('../types/chameleon').ChameleonDeployResult> {
  return fetchJson(`/chameleon/drafts/${draftId}/deploy`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(params) });
}

export function precreateLeasesForDraft(draftId: string, params: { lease_name?: string; duration_hours?: number; start_date?: string }): Promise<{ leases: Array<{ site: string; lease_id: string; lease_name: string; status: string }>; errors: string[] }> {
  return fetchJson(`/chameleon/drafts/${draftId}/precreate-leases`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(params) });
}

export function getChameleonDraftGraph(draftId: string): Promise<{ nodes: any[]; edges: any[] }> {
  return fetchJson(`/chameleon/drafts/${draftId}/graph`);
}

// --- Chameleon Slices ---

export function listChameleonSlices(): Promise<ChameleonSlice[]> {
  return fetchJson<ChameleonSlice[]>('/chameleon/slices').then(chameleonSlicesOnly);
}

export function listAllChameleonSlices(): Promise<ChameleonSlice[]> {
  return fetchJson<ChameleonSlice[]>('/chameleon/slices').then(chameleonSlicesOnly);
}

export function createChameleonSlice(params: { name: string; site: string }): Promise<ChameleonSlice> {
  return fetchJson('/chameleon/slices', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(params) });
}

export function deleteChameleonSlice(sliceId: string): Promise<void> {
  return fetchJson(`/chameleon/slices/${sliceId}`, { method: 'DELETE' });
}

export function addChameleonSliceResource(sliceId: string, resource: { type: string; id?: string; name?: string; site?: string; [key: string]: any }): Promise<ChameleonSlice> {
  return fetchJson(`/chameleon/slices/${sliceId}/add-resource`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(resource) });
}

export function removeChameleonSliceResource(sliceId: string, resourceId: string): Promise<ChameleonSlice> {
  return fetchJson(`/chameleon/slices/${sliceId}/remove-resource`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ resource_id: resourceId }) });
}

export function setChameleonSliceState(sliceId: string, state: string): Promise<ChameleonSlice> {
  return fetchJson(`/chameleon/slices/${sliceId}/state`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ state }),
  });
}

export function listUnaffiliatedChameleonInstances(): Promise<ChameleonInstance[]> {
  return fetchJson('/chameleon/instances/unaffiliated');
}

export function executeChameleonRecipe(instanceId: string, site: string, recipeDirName: string): Promise<{ status: string }> {
  return fetchJson(`/chameleon/instances/${instanceId}/execute-recipe`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site, recipe_dir: recipeDirName }),
  });
}

export function executeChameleonBootConfig(sliceId: string, nodeName: string): Promise<{ status: string }> {
  return fetchJson(`/chameleon/boot-config/${encodeURIComponent(sliceId)}/${encodeURIComponent(nodeName)}/execute`, { method: 'POST' });
}

export function getChameleonBootConfig(sliceId: string, nodeName: string): Promise<any> {
  return fetchJson(`/chameleon/boot-config/${encodeURIComponent(sliceId)}/${encodeURIComponent(nodeName)}`);
}

export function saveChameleonBootConfig(sliceId: string, nodeName: string, config: any): Promise<any> {
  return fetchJson(`/chameleon/boot-config/${encodeURIComponent(sliceId)}/${encodeURIComponent(nodeName)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(config),
  });
}

export function getChameleonSliceGraph(sliceId: string): Promise<{ nodes: any[]; edges: any[] }> {
  return fetchJson(`/chameleon/slices/${sliceId}/graph`);
}

export function setDraftFloatingIps(draftId: string, entries: Array<{ node_id: string; nic: number }>): Promise<ChameleonSlice> {
  return fetchJson(`/chameleon/drafts/${draftId}/floating-ips`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ entries }),
  });
}

export function autoNetworkSetup(sliceId: string): Promise<{ results: Array<{ name: string; site: string; floating_ip?: string; error?: string; status?: string }> }> {
  return fetchJson(`/chameleon/slices/${sliceId}/auto-network-setup`, { method: 'POST' });
}

export function checkSliceReadiness(sliceId: string): Promise<{ results: Array<{ name: string; site: string; instance_id: string; ip: string; ssh_ready: boolean }> }> {
  return fetchJson(`/chameleon/slices/${sliceId}/check-readiness`, { method: 'POST' });
}

// --- VLAN Negotiation ---

export interface VlanNegotiationResult {
  fabric_site: string;
  chameleon_site: string;
  fabric_vlans: number[];
  chameleon_vlans: number[];
  common_vlans: number[];
  suggested_vlan: number | null;
  error?: string;
}

export function negotiateChameleonVlan(fabricSite: string, chameleonSite: string): Promise<VlanNegotiationResult> {
  return fetchJson('/chameleon/negotiate-vlan', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ fabric_site: fabricSite, chameleon_site: chameleonSite }),
  });
}

// --- Cross-testbed Slice Submit ---

export function submitCompositeSlice(name: string): Promise<{
  status: string;
  fabric_status: string;
  chameleon_lease_id?: string;
  chameleon_status?: string;
  fabric_slice?: SliceData;
  federated_slice?: FederatedSlice;
  federated_slice_id?: string;
  fabric_error?: string;
  chameleon_error?: string;
}> {
  return fetchJson(`/slices/${encodeURIComponent(name)}/submit-composite`, { method: 'POST' });
}

// --- Federated Slice Management ---

export function listFederatedSlices(): Promise<FederatedSlice[]> {
  return fetchJson<FederatedSlice[] | { slices?: FederatedSlice[] }>('/federated/slices')
    .then((data) => Array.isArray(data) ? data : (data.slices || []));
}

export function getFederatedSlice(id: string): Promise<FederatedSlice> {
  return fetchJson(`/federated/slices/${encodeURIComponent(id)}`);
}

export function createFederatedSlice(name: string): Promise<FederatedSlice> {
  return fetchJson('/federated/slices', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }) });
}

export interface DeleteFederatedSliceResult {
  status: string;
  id: string;
  member_deletions?: Array<{ provider: string; slice_id: string; status: string; error?: string; result?: unknown }>;
  member_delete_errors?: Array<{ provider: string; slice_id: string; status: string; error?: string }>;
  member_delete_skipped?: Array<{ provider: string; slice_id: string; status: string; error?: string }>;
}

export function deleteFederatedSlice(
  id: string,
  options?: { deleteMembers?: boolean; deleteImportedResources?: boolean },
): Promise<DeleteFederatedSliceResult> {
  const params = new URLSearchParams();
  if (options?.deleteMembers) params.set('delete_members', 'true');
  if (options?.deleteImportedResources) params.set('delete_imported_resources', 'true');
  const query = params.toString();
  return fetchJson(`/federated/slices/${encodeURIComponent(id)}${query ? `?${query}` : ''}`, { method: 'DELETE' });
}

export function updateFederatedMembers(federatedId: string, fabricSlices: string[], chameleonSlices: string[]): Promise<FederatedSlice> {
  return fetchJson(`/federated/slices/${encodeURIComponent(federatedId)}/members`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ fabric_slices: fabricSlices, chameleon_slices: chameleonSlices }) });
}

export function updateFederatedProviderMembers(federatedId: string, members: FederatedMember[]): Promise<FederatedSlice> {
  return fetchJson(`/federated/slices/${encodeURIComponent(federatedId)}/members`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ members }) });
}

export function addFederatedMember(federatedId: string, member: FederatedMember): Promise<FederatedSlice> {
  return fetchJson(`/federated/slices/${encodeURIComponent(federatedId)}/members/add`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(member) });
}

export function removeFederatedMember(federatedId: string, member: { provider: string; slice_id: string }): Promise<FederatedSlice> {
  return fetchJson(`/federated/slices/${encodeURIComponent(federatedId)}/members/remove`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(member) });
}

export function replaceFederatedFabricMember(oldId: string, newId: string): Promise<{ updated: number; old_id: string; new_id: string }> {
  return fetchJson('/federated/replace-fabric-member', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ old_id: oldId, new_id: newId }) });
}

export function listFederatedConnections(federatedId: string): Promise<FederatedConnection[]> {
  return fetchJson(`/federated/slices/${encodeURIComponent(federatedId)}/connections`);
}

export function updateFederatedConnections(federatedId: string, connections: FederatedConnection[]): Promise<FederatedSlice> {
  return fetchJson(`/federated/slices/${encodeURIComponent(federatedId)}/connections`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(connections) });
}

export function addFederatedConnection(federatedId: string, connection: FederatedConnection): Promise<FederatedSlice> {
  return fetchJson(`/federated/slices/${encodeURIComponent(federatedId)}/connections/add`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(connection) });
}

export function removeFederatedConnection(federatedId: string, id: string): Promise<FederatedSlice> {
  return fetchJson(`/federated/slices/${encodeURIComponent(federatedId)}/connections/remove`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id }) });
}

export function getFederatedConnectionPlan(federatedId: string): Promise<FederatedConnectionPlan[]> {
  return fetchJson(`/federated/slices/${encodeURIComponent(federatedId)}/connection-plan`);
}

export function getFederatedGraph(federatedId: string): Promise<{ nodes: any[]; edges: any[] }> {
  return fetchJson(`/federated/slices/${encodeURIComponent(federatedId)}/graph`);
}

export function submitFederatedSliceById(federatedId: string, leaseHours = 24): Promise<any> {
  return fetchJson(`/federated/slices/${encodeURIComponent(federatedId)}/submit`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ lease_hours: leaseHours }) });
}

// --- Federated Slice compatibility aliases ---

export function listCompositeSlices(): Promise<FederatedSlice[]> {
  return listFederatedSlices();
}

export function getCompositeSlice(id: string): Promise<FederatedSlice> {
  return getFederatedSlice(id);
}

export function createCompositeSlice(name: string): Promise<FederatedSlice> {
  return createFederatedSlice(name);
}

export function deleteCompositeSlice(
  id: string,
  options?: { deleteMembers?: boolean; deleteImportedResources?: boolean },
): Promise<DeleteFederatedSliceResult> {
  return deleteFederatedSlice(id, options);
}

export function updateCompositeMembers(compositeId: string, fabricSlices: string[], chameleonSlices: string[]): Promise<FederatedSlice> {
  return updateFederatedMembers(compositeId, fabricSlices, chameleonSlices);
}

export function updateCompositeProviderMembers(compositeId: string, members: FederatedMember[]): Promise<FederatedSlice> {
  return updateFederatedProviderMembers(compositeId, members);
}

export function addCompositeMember(compositeId: string, member: FederatedMember): Promise<FederatedSlice> {
  return addFederatedMember(compositeId, member);
}

export function removeCompositeMember(compositeId: string, member: { provider: string; slice_id: string }): Promise<FederatedSlice> {
  return removeFederatedMember(compositeId, member);
}

export function replaceCompositeFabricMember(oldId: string, newId: string): Promise<{ updated: number; old_id: string; new_id: string }> {
  return replaceFederatedFabricMember(oldId, newId);
}

export function updateCompositeCrossConnections(compositeId: string, connections: FederatedConnection[]): Promise<FederatedSlice> {
  return updateFederatedConnections(compositeId, connections);
}

export function getCompositeGraph(compositeId: string): Promise<{ nodes: any[]; edges: any[] }> {
  return getFederatedGraph(compositeId);
}

export function submitCompositeSliceById(compositeId: string, leaseHours = 24): Promise<any> {
  return submitFederatedSliceById(compositeId, leaseHours);
}

export function getViewsStatus(): Promise<{
  fabric_enabled: boolean;
  chameleon_enabled: boolean;
  federated_enabled: boolean;
  composite_enabled?: boolean;
}> {
  return fetchJson('/views/status');
}

// --- Trovi Marketplace ---

export interface TroviArtifact {
  uuid: string;
  title: string;
  short_description: string;
  tags: string[];
  authors: string[];
  created_at: string;
  updated_at: string;
  visibility: string;
  versions: number;
  source: 'trovi';
}

export function listTroviArtifacts(q?: string, tag?: string): Promise<{ artifacts: TroviArtifact[]; total: number }> {
  const params = new URLSearchParams();
  if (q) params.set('q', q);
  if (tag) params.set('tag', tag);
  const qs = params.toString();
  return fetchJson(`/trovi/artifacts${qs ? '?' + qs : ''}`);
}

export function getTroviArtifact(uuid: string): Promise<any> {
  return fetchJson(`/trovi/artifacts/${uuid}`);
}

export function getTroviTags(): Promise<{ tags: string[] }> {
  return fetchJson('/trovi/tags');
}

export interface TroviDownloadResult {
  status: string;
  dir_name: string;
  title: string;
  source: string;
  category: string;
  /** Possible values: extracted, git-cloned, metadata-only, download-failed,
   *  extraction-failed, no-access-method, git-clone-failed, error */
  content_status: string;
  error_message: string | null;
  has_ipynb: boolean;
  is_notebook: boolean;
}

export function downloadTroviArtifact(uuid: string): Promise<TroviDownloadResult> {
  return fetchJson(`/trovi/artifacts/${uuid}/get`, { method: 'POST' });
}

// --- AI Tool Install Status ---

export interface ToolInstallInfo {
  installed: boolean;
  display_name: string;
  size_estimate: string;
  type: string;
}

export function getToolInstallStatus(): Promise<Record<string, ToolInstallInfo>> {
  return fetchJson('/ai/tools/status');
}

export function installTool(toolId: string): Promise<{ status: string; tool: string; output?: string; error?: string }> {
  return fetchJson(`/ai/tools/${encodeURIComponent(toolId)}/install`, { method: 'POST' });
}

export function uninstallTool(toolId: string, removeConfig = false): Promise<{ status: string; tool: string; output?: string; error?: string; removed_paths?: string[]; removed_config_files?: number }> {
  const suffix = removeConfig ? '?remove_config=true' : '';
  return fetchJson(`/ai/tools/${encodeURIComponent(toolId)}/uninstall${suffix}`, { method: 'POST' });
}

export interface InstallStreamEvent {
  type: 'start' | 'output' | 'done' | 'error' | 'disk_check';
  tool?: string;
  display_name?: string;
  size_estimate?: string;
  message?: string;
  status?: string;
  // disk_check fields
  disk_ok?: boolean;
  required_mb?: number;
  available_mb?: number;
}

// --- Disk Space ---

export interface DiskSpaceInfo {
  ok: boolean;
  required_mb: number;
  available_mb: number;
  total_mb: number;
  used_mb: number;
  message: string;
}

export function getDiskSpace(toolId?: string): Promise<DiskSpaceInfo> {
  const params = toolId ? `?tool_id=${encodeURIComponent(toolId)}` : '';
  return fetchJson(`/ai/tools/disk-space${params}`);
}

export async function installToolStream(
  toolId: string,
  onEvent: (event: InstallStreamEvent) => void,
): Promise<{ status: string }> {
  const res = await fetch(`${BASE}/ai/tools/${encodeURIComponent(toolId)}/install-stream`, {
    method: 'POST',
  });
  if (!res.ok) {
    throw new Error(`Install stream error ${res.status}`);
  }
  const reader = res.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let finalStatus = 'error';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop() || '';
    for (const line of lines) {
      if (line.startsWith('data: ')) {
        try {
          const event: InstallStreamEvent = JSON.parse(line.slice(6));
          onEvent(event);
          if (event.type === 'done' && event.status) {
            finalStatus = event.status;
          }
        } catch {}
      }
    }
  }
  return { status: finalStatus };
}

export function startOpenCodeWeb(model?: string): Promise<{ port?: number; status: string; error?: string; install_required?: boolean; tool?: string }> {
  const params = model ? `?model=${encodeURIComponent(model)}` : '';
  return fetchJson(`/ai/opencode-web/start${params}`, { method: 'POST' });
}

export function stopOpenCodeWeb(): Promise<{ status: string }> {
  return fetchJson('/ai/opencode-web/stop', { method: 'POST' });
}

export function getOpenCodeWebStatus(): Promise<{ port?: number; status: string }> {
  return fetchJson('/ai/opencode-web/status');
}

export function startAiderWeb(model?: string): Promise<{ port?: number; status: string; error?: string; install_required?: boolean; tool?: string }> {
  const params = model ? `?model=${encodeURIComponent(model)}` : '';
  return fetchJson(`/ai/aider-web/start${params}`, { method: 'POST' });
}

export function stopAiderWeb(): Promise<{ status: string }> {
  return fetchJson('/ai/aider-web/stop', { method: 'POST' });
}

export function getAiderWebStatus(): Promise<{ port?: number; status: string }> {
  return fetchJson('/ai/aider-web/status');
}

export function setAiTools(tools: Record<string, boolean>): Promise<Record<string, boolean>> {
  return fetchJson('/config/ai-tools', { method: 'POST', body: JSON.stringify(tools) });
}

// --- JupyterLab ---

export function startJupyter(): Promise<{ port?: number; status: string; ready?: boolean; error?: string; install_required?: boolean; tool?: string }> {
  return fetchJson('/jupyter/start', { method: 'POST' });
}

export function stopJupyter(): Promise<{ status: string }> {
  return fetchJson('/jupyter/stop', { method: 'POST' });
}

export function getJupyterStatus(): Promise<{ port?: number; status: string }> {
  return fetchJson('/jupyter/status');
}

// --- People search ---

export interface PersonSearchResult {
  uuid: string;
  name: string;
  email: string;
  affiliation: string;
}

export function searchPeople(query: string): Promise<{ results: PersonSearchResult[] }> {
  return fetchJson(`/people/search?q=${encodeURIComponent(query)}`);
}

// --- Notebook artifacts ---

export function launchNotebook(name: string, opts?: { force_refresh?: boolean }): Promise<{
  status: string;
  ready?: boolean;
  port?: number;
  jupyter_path?: string;
  work_dir?: string;
  has_working_copy?: boolean;
  error?: string;
}> {
  const qs = opts?.force_refresh ? '?force_refresh=true' : '';
  return fetchJson(`/notebooks/${encodeURIComponent(name)}/launch${qs}`, { method: 'POST' });
}

export function resetNotebook(name: string): Promise<{ status: string; name: string }> {
  return fetchJson(`/notebooks/${encodeURIComponent(name)}/reset`, { method: 'POST' });
}

export function getNotebookStatus(name: string): Promise<{
  name: string;
  has_workspace: boolean;
  has_original: boolean;
}> {
  return fetchJson(`/notebooks/${encodeURIComponent(name)}/status`);
}

export function publishNotebookFork(name: string, params: {
  title: string;
  description?: string;
  description_long?: string;
  visibility?: string;
  project_uuid?: string;
  tags?: string[];
}): Promise<{
  status: string;
  uuid: string;
  title: string;
  forked_from?: string;
}> {
  return fetchJson(`/notebooks/${encodeURIComponent(name)}/publish-fork`, {
    method: 'POST',
    body: JSON.stringify(params),
  });
}

// --- Artifact Marketplace ---

export interface RemoteArtifact {
  uuid: string;
  title: string;
  description_short: string;
  description_long?: string;
  visibility: string;
  tags: string[];
  category: string;
  authors: { name: string; affiliation: string }[];
  versions: { uuid: string; version: string; urn: string; active: boolean; created: string; version_downloads: number }[];
  project_uuid?: string;
  project_name?: string;
  artifact_views: number;
  artifact_downloads_active: number;
  number_of_versions: number;
  created: string;
  modified: string;
}

export interface TagInfo {
  name: string;
  count: number;
}

export interface RemoteArtifactsResponse {
  artifacts: RemoteArtifact[];
  total_count: number;
  tags: TagInfo[];
}

export function listRemoteArtifacts(): Promise<RemoteArtifactsResponse> {
  return fetchJson('/artifacts/remote');
}

export function refreshRemoteArtifacts(): Promise<RemoteArtifactsResponse> {
  return fetchJson('/artifacts/remote/refresh', { method: 'POST' });
}

export function downloadArtifact(uuid: string, versionUuid?: string, localName?: string, overwrite?: boolean): Promise<{
  status: string;
  title: string;
  category: string;
  local_name: string;
}> {
  return fetchJson('/artifacts/download', {
    method: 'POST',
    body: JSON.stringify({
      uuid,
      version_uuid: versionUuid || '',
      local_name: localName || '',
      overwrite: overwrite || false,
    }),
  });
}

export interface ValidTag {
  tag: string;
  restricted: boolean;
}

export function publishArtifact(params: {
  dir_name: string;
  category: string;
  title: string;
  description?: string;
  description_long?: string;
  tags?: string[];
  visibility?: string;
  project_uuid?: string;
  authors?: { name: string; affiliation: string }[];
  action?: 'update' | 'fork';
}): Promise<{
  status: string;
  uuid: string;
  title: string;
  visibility: string;
  version: string;
  forked_from?: string;
}> {
  return fetchJson('/artifacts/publish', {
    method: 'POST',
    body: JSON.stringify(params),
  });
}

export interface PublishInfo {
  can_update: boolean;
  can_fork: boolean;
  is_author: boolean;
  artifact_uuid: string | null;
  remote_title: string | null;
}

export function getPublishInfo(dirName: string): Promise<PublishInfo> {
  return fetchJson(`/artifacts/local/${encodeURIComponent(dirName)}/publish-info`);
}

let _validTagsCache: Promise<{ tags: ValidTag[] }> | null = null;

export function listValidTags(): Promise<{ tags: ValidTag[] }> {
  if (!_validTagsCache) {
    _validTagsCache = fetchJson('/artifacts/valid-tags');
    _validTagsCache.catch(() => { _validTagsCache = null; });
  }
  return _validTagsCache;
}

// --- My Artifacts (annotated local + authorship) ---

export interface LocalArtifact {
  name: string;
  description: string;
  description_short?: string;
  description_long?: string;
  source: string;
  artifact_uuid?: string;
  version_uuid?: string;
  version?: string;
  created: string;
  tags: string[];
  dir_name: string;
  category: string;
  is_experiment?: boolean;
  is_from_marketplace: boolean;
  remote_status?: 'linked' | 'not_linked' | 'remote_deleted' | 'check_failed';
  is_author?: boolean;
  remote_artifact?: RemoteArtifact | null;
  update_available?: boolean;
  latest_version?: string;
}

export interface MyArtifactsResponse {
  local_artifacts: LocalArtifact[];
  authored_remote_only: RemoteArtifact[];
  user_email: string;
}

let _myArtifactsPromise: Promise<MyArtifactsResponse> | null = null;
let _myArtifactsTime = 0;
const MY_ARTIFACTS_TTL = 5000; // 5s dedup window

export function getMyArtifacts(): Promise<MyArtifactsResponse> {
  const now = Date.now();
  if (_myArtifactsPromise && (now - _myArtifactsTime) < MY_ARTIFACTS_TTL) {
    return _myArtifactsPromise;
  }
  _myArtifactsTime = now;
  _myArtifactsPromise = fetchJson('/artifacts/my');
  _myArtifactsPromise.catch(() => { _myArtifactsPromise = null; });
  return _myArtifactsPromise;
}

export function updateLocalArtifactMetadata(dirName: string, params: {
  name?: string;
  description?: string;
  description_short?: string;
  description_long?: string;
  tags?: string[];
  authors?: string[];
  project_uuid?: string;
  visibility?: string;
}): Promise<{ status: string; metadata: Record<string, unknown> }> {
  return fetchJson(`/artifacts/local/${encodeURIComponent(dirName)}/metadata`, {
    method: 'PUT',
    body: JSON.stringify(params),
  });
}

export function updateRemoteArtifact(uuid: string, params: {
  title?: string;
  description?: string;
  description_long?: string;
  visibility?: string;
  tags?: string[];
  project_uuid?: string;
  authors?: { name: string; affiliation: string }[];
  category?: string;
}): Promise<RemoteArtifact> {
  return fetchJson(`/artifacts/remote/${uuid}`, {
    method: 'PUT',
    body: JSON.stringify(params),
  });
}

export function uploadArtifactVersion(uuid: string, dirName: string, category: string): Promise<{
  status: string;
  version: string;
  artifact_uuid: string;
}> {
  return fetchJson(`/artifacts/remote/${uuid}/version`, {
    method: 'POST',
    body: JSON.stringify({ artifact_uuid: uuid, dir_name: dirName, category }),
  });
}

export function deleteRemoteArtifact(uuid: string): Promise<{ status: string; uuid: string }> {
  return fetchJson(`/artifacts/remote/${uuid}`, { method: 'DELETE' });
}

export function deleteArtifactVersion(uuid: string, versionUuid: string): Promise<{ status: string; uuid: string; version_uuid: string }> {
  return fetchJson(`/artifacts/remote/${uuid}/version/${versionUuid}`, { method: 'DELETE' });
}

export function revertArtifact(dirName: string, versionUuid?: string): Promise<{
  status: string;
  dir_name: string;
  version: string;
  category: string;
}> {
  return fetchJson(`/artifacts/local/${encodeURIComponent(dirName)}/revert`, {
    method: 'POST',
    body: JSON.stringify({ version_uuid: versionUuid || null }),
  });
}

// --- AI Agents & Skills ---

export interface AgentDetail {
  id: string;
  name: string;
  description: string;
  source: 'built-in' | 'custom' | 'customized';
  content?: string;
}

export interface SkillDetail {
  id: string;
  name: string;
  description: string;
  source: 'built-in' | 'custom' | 'customized';
  content?: string;
}

export function getAgents(): Promise<AgentDetail[]> {
  return fetchJson('/ai/agents');
}
export function getAgent(id: string): Promise<AgentDetail> {
  return fetchJson(`/ai/agents/${encodeURIComponent(id)}`);
}
export function saveAgent(id: string, data: { name: string; description: string; content: string }): Promise<AgentDetail> {
  return fetchJson(`/ai/agents/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify(data) });
}
export function deleteAgent(id: string): Promise<{ status: string }> {
  return fetchJson(`/ai/agents/${encodeURIComponent(id)}`, { method: 'DELETE' });
}
export function resetAgent(id: string): Promise<AgentDetail> {
  return fetchJson(`/ai/agents/${encodeURIComponent(id)}/reset`, { method: 'POST' });
}

export function getSkills(): Promise<SkillDetail[]> {
  return fetchJson('/ai/skills');
}
export function getSkill(id: string): Promise<SkillDetail> {
  return fetchJson(`/ai/skills/${encodeURIComponent(id)}`);
}
export function saveSkill(id: string, data: { name: string; description: string; content: string }): Promise<SkillDetail> {
  return fetchJson(`/ai/skills/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify(data) });
}
export function deleteSkill(id: string): Promise<{ status: string }> {
  return fetchJson(`/ai/skills/${encodeURIComponent(id)}`, { method: 'DELETE' });
}
export function resetSkill(id: string): Promise<SkillDetail> {
  return fetchJson(`/ai/skills/${encodeURIComponent(id)}/reset`, { method: 'POST' });
}

// --- AI Chat ---

export interface ChatAgent {
  id: string;
  name: string;
  description: string;
}

export function getChatAgents(): Promise<ChatAgent[]> {
  return fetchJson('/ai/chat/agents');
}

export function stopChatStream(requestId: string): Promise<{ status: string }> {
  return fetchJson('/ai/chat/stop', { method: 'POST', body: JSON.stringify({ request_id: requestId }) });
}

/** How long the chat stream may stay silent before the panel gives up on it. The
 * backend sends a keepalive every 15 s (app/sse_heartbeat.py), so this only
 * fires when the connection is really gone. */
export const CHAT_STREAM_STALL_MS = 90_000;

export async function* streamChat(
  messages: Array<{ role: string; content: string }>,
  model: string,
  options?: { agent?: string; sliceContext?: string; requestId?: string; conversationId?: string; signal?: AbortSignal; stallMs?: number },
): AsyncGenerator<{ content?: string; error?: string; done?: boolean; interrupted?: boolean }> {
  const res = await fetch(`${BASE}/ai/chat/stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      messages,
      model,
      agent: options?.agent,
      slice_context: options?.sliceContext,
      request_id: options?.requestId,
      conversation_id: options?.conversationId,
    }),
    signal: options?.signal,
  });
  if (!res.ok) {
    yield { error: `API error ${res.status}` };
    return;
  }
  const reader = res.body?.getReader();
  if (!reader) { yield { error: 'No response body' }; return; }
  const decoder = new TextDecoder();
  const stallMs = options?.stallMs ?? CHAT_STREAM_STALL_MS;
  let buffer = '';
  while (true) {
    // The backend sends a keepalive comment every 15 s while a turn is busy,
    // so a long silence means the connection is gone even if the socket
    // still looks open. Without this the panel showed a step as running for
    // hours after the turn had stopped.
    let stallTimer: ReturnType<typeof setTimeout> | undefined;
    const stalled = new Promise<'stalled'>((resolve) => {
      stallTimer = setTimeout(() => resolve('stalled'), stallMs);
    });
    let next: ReadableStreamReadResult<Uint8Array> | 'stalled';
    try {
      next = await Promise.race([reader.read(), stalled]);
    } finally {
      clearTimeout(stallTimer);
    }
    if (next === 'stalled') {
      reader.cancel().catch(() => { /* already closed */ });
      if (options?.requestId) stopChatStream(options.requestId).catch(() => { /* backend may be gone */ });
      yield {
        error: `Lost contact with the assistant: nothing arrived for ${Math.round(stallMs / 1000)} seconds, so the request was stopped. Steps that finished are kept in the conversation; ask the assistant to check where it got to and continue.`,
        interrupted: true,
      };
      return;
    }
    const { done, value } = next;
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop() || '';
    for (const line of lines) {
      if (!line.startsWith('data: ')) continue;
      const data = line.slice(6);
      if (data === '[DONE]') { yield { done: true }; return; }
      try { yield JSON.parse(data); } catch { /* skip */ }
    }
  }
  // Every complete turn ends with [DONE]; a stream that just stops was cut off.
  yield {
    error: 'The connection to the assistant closed before the reply finished. Steps that finished are kept in the conversation; ask the assistant to check where it got to and continue.',
    interrupted: true,
  };
}

export interface ChatCaptureStatus { configured: boolean; capture_conversations: boolean }

/** Whether Langfuse is configured, and whether this user opted in to conversation capture. */
export function getChatCaptureStatus(): Promise<ChatCaptureStatus> {
  return fetchJson('/ai/chat/capture-status');
}

export interface ChatFeedbackRequest {
  /** Client-generated id of the assistant message (local store key). */
  messageId: string;
  /** 1 helpful, -1 not helpful, 0 cleared. */
  value: 1 | -1 | 0;
  /** Langfuse trace id, when the backend sent one for this turn. */
  traceId?: string;
  /** Omit to keep a stored comment; '' clears it. */
  comment?: string;
  model?: string;
  agent?: string;
  conversationId?: string;
}

export interface ChatFeedbackResponse {
  stored: boolean;
  recorded: boolean;
  rating: number;
  previous: number;
  has_comment: boolean;
}

/** Rate an assistant reply: stored locally, counted (no text) in telemetry,
 *  and forwarded to Langfuse when configured. Changeable and clearable. */
export async function sendChatFeedback(req: ChatFeedbackRequest): Promise<ChatFeedbackResponse> {
  const body: Record<string, unknown> = { message_id: req.messageId, value: req.value };
  if (req.traceId) body.trace_id = req.traceId;
  if (req.comment !== undefined) body.comment = req.comment;
  if (req.model) body.model = req.model;
  if (req.agent) body.agent = req.agent;
  if (req.conversationId) body.conversation_id = req.conversationId;
  const res = await fetch(`${BASE}/ai/chat/feedback`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await apiError(res);
  return res.json();
}

export type GiveUpTag = 'wrong_direction' | 'too_slow' | 'error' | 'other';

/** Why the user stopped a reply (reason 'stop') or what went wrong (reason 'error'). */
export async function sendChatGiveUp(req: {
  tag: GiveUpTag;
  reason: 'stop' | 'error';
  requestId?: string;
  model?: string;
  agent?: string;
  conversationId?: string;
}): Promise<{ stored: boolean; recorded: boolean }> {
  return fetchJson('/ai/chat/giveup', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      tag: req.tag,
      reason: req.reason,
      request_id: req.requestId || null,
      model: req.model || null,
      agent: req.agent || null,
      conversation_id: req.conversationId || null,
    }),
  });
}

// --- Failure explanations & "Did the assistant help?" episodes ---

export function explainFailure(text: string, source: FailureExplanation['source'] = 'generic'): Promise<FailureExplanation> {
  return fetchJson('/failures/explain', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, source }),
  });
}

export type FeedbackAnswer = 'fixed' | 'partly' | 'no_help' | 'fixed_myself' | 'did_not_try' | 'dismissed';

export interface FeedbackPrompt {
  episode_id: string;
  slice_id: string;
  slice_name: string;
  category: string;
  source: string;
  ai_turns: number;
}

export function openFeedbackEpisode(body: {
  slice_id: string;
  slice_name?: string;
  slice_state?: string;
  category?: string;
  source?: 'slice' | 'boot_config' | 'weave_run' | 'chat' | 'generic';
}): Promise<{ episode_id: string; slice_id: string; ai_turns: number }> {
  return fetchJson('/feedback/episodes', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function markFeedbackEpisodeAsked(episodeId: string, traceId?: string): Promise<{ episode_id: string; ai_turns: number }> {
  return fetchJson(`/feedback/episodes/${encodeURIComponent(episodeId)}/asked`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ trace_id: traceId || null }),
  });
}

/** At most one due question for this browser session (the server applies the
 *  prompt-fatigue budget: one per session, two dismissals snooze for a week). */
export function getPendingFeedbackPrompt(session?: string): Promise<{ prompt: FeedbackPrompt | null; prompts_enabled: boolean; snoozed_until?: string | null }> {
  const qs = session ? `?session=${encodeURIComponent(session)}` : '';
  return fetchJson(`/feedback/episodes/pending${qs}`);
}

export function answerFeedbackEpisode(episodeId: string, answer: FeedbackAnswer, comment?: string): Promise<{ episode_id: string; answer: string; already_answered: boolean; recorded: boolean }> {
  return fetchJson(`/feedback/episodes/${encodeURIComponent(episodeId)}/answer`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ answer, comment: comment || null }),
  });
}

export async function uploadToken(file: File): Promise<{ status: string; message: string }> {
  const form = new FormData();
  form.append('file', file);
  const res = await fetch(`${BASE}/config/token`, { method: 'POST', body: form });
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json();
}

export function getLoginUrl(): Promise<{ login_url: string }> {
  const origin = typeof window !== 'undefined' ? window.location.origin : '';
  return fetchJson(`/config/login?origin=${encodeURIComponent(origin)}`);
}

export interface AutoSetupResponse {
  status: string;
  email: string;
  name: string;
  uuid: string;
  project_id: string;
  bastion_username: string;
  bastion_key_generated: boolean;
  bastion_key_error: string;
  slice_keys_generated: boolean;
  llm_key_created: boolean;
  llm_key_error: string;
}

export function autoSetup(projectId: string): Promise<AutoSetupResponse> {
  return fetchJson('/config/auto-setup', {
    method: 'POST',
    body: JSON.stringify({ project_id: projectId }),
  });
}

export function createLlmKey(): Promise<{
  status: string; created: boolean; key_name?: string; expires_at?: string; message: string;
}> {
  return fetchJson('/config/llm-key', { method: 'POST' });
}

export function logout(): Promise<{ status: string }> {
  return fetchJson('/config/logout', { method: 'POST' });
}

export function pasteToken(tokenText: string): Promise<{ status: string; message: string }> {
  return fetchJson('/config/token/paste', {
    method: 'POST',
    body: JSON.stringify({ token_text: tokenText }),
  });
}

export function getProjects(): Promise<ProjectsResponse> {
  return fetchJson('/config/projects');
}

export function generateBastionKey(force = false): Promise<{ status: string; generated: boolean }> {
  return fetchJson(`/config/keys/bastion/generate?force=${force}`, { method: 'POST' });
}

export async function uploadBastionKey(file: File): Promise<{ status: string; message: string }> {
  const form = new FormData();
  form.append('file', file);
  const res = await fetch(`${BASE}/config/keys/bastion`, { method: 'POST', body: form });
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json();
}

export async function uploadSliceKeys(
  privateKey: File,
  publicKey: File,
  keyName = 'default',
): Promise<{ status: string; message: string }> {
  const form = new FormData();
  form.append('private_key', privateKey);
  form.append('public_key', publicKey);
  const res = await fetch(`${BASE}/config/keys/slice?key_name=${encodeURIComponent(keyName)}`, { method: 'POST', body: form });
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json();
}

export function generateSliceKeys(keyName = 'default'): Promise<{ status: string; public_key: string; message: string }> {
  return fetchJson(`/config/keys/slice/generate?key_name=${encodeURIComponent(keyName)}`, { method: 'POST' });
}

// --- Slice Key Sets ---

export function listSliceKeySets(): Promise<SliceKeySet[]> {
  return fetchJson('/config/keys/slice/list');
}

export async function uploadSliceKeysNamed(
  privateKey: File,
  publicKey: File,
  keyName: string,
): Promise<{ status: string; message: string }> {
  const form = new FormData();
  form.append('private_key', privateKey);
  form.append('public_key', publicKey);
  const res = await fetch(`${BASE}/config/keys/slice?key_name=${encodeURIComponent(keyName)}`, { method: 'POST', body: form });
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json();
}

export function setDefaultSliceKey(name: string): Promise<{ status: string; default: string }> {
  return fetchJson(`/config/keys/slice/default?key_name=${encodeURIComponent(name)}`, { method: 'PUT' });
}

export function deleteSliceKeySet(name: string): Promise<{ status: string; deleted: string }> {
  return fetchJson(`/config/keys/slice/${encodeURIComponent(name)}`, { method: 'DELETE' });
}

export function getSliceKeyAssignment(sliceName: string): Promise<{ slice_name: string; slice_key_id: string }> {
  return fetchJson(`/config/slice-key/${encodeURIComponent(sliceName)}`);
}

export function setSliceKeyAssignment(sliceName: string, keyId: string): Promise<{ status: string }> {
  return fetchJson(`/config/slice-key/${encodeURIComponent(sliceName)}`, {
    method: 'PUT',
    body: JSON.stringify({ slice_key_id: keyId }),
  });
}

// --- Files (container storage) ---

export function listFiles(path = ''): Promise<FileEntry[]> {
  return fetchJson(`/files?path=${encodeURIComponent(path)}`);
}

export async function uploadFiles(path: string, files: FileList | File[]): Promise<{ uploaded: string[] }> {
  const form = new FormData();
  for (const f of Array.from(files)) {
    form.append('files', f);
  }
  const res = await fetch(`${BASE}/files/upload?path=${encodeURIComponent(path)}`, {
    method: 'POST',
    body: form,
  });
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json();
}

/** Upload files with explicit relative paths (for folder drag-and-drop). */
export async function uploadFilesWithPaths(path: string, entries: Array<{ file: File; relativePath: string }>): Promise<{ uploaded: string[] }> {
  const form = new FormData();
  for (const { file, relativePath } of entries) {
    form.append('files', file, relativePath);
  }
  const res = await fetch(`${BASE}/files/upload?path=${encodeURIComponent(path)}`, {
    method: 'POST',
    body: form,
  });
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json();
}

export function createFolder(path: string, name: string): Promise<{ created: string }> {
  return fetchJson(`/files/mkdir?path=${encodeURIComponent(path)}`, {
    method: 'POST',
    body: JSON.stringify({ name }),
  });
}

export async function downloadFile(path: string): Promise<void> {
  const url = `${BASE}/files/download?path=${encodeURIComponent(path)}`;
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Download failed: ${res.status}`);
  const blob = await res.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = path.split('/').pop() || 'download';
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
}

export async function downloadFolder(path: string): Promise<void> {
  const url = `${BASE}/files/download-folder?path=${encodeURIComponent(path)}`;
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Download failed: ${res.status}`);
  const blob = await res.blob();
  const folderName = path.split('/').pop() || 'folder';
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `${folderName}.zip`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
}

export function deleteFile(path: string): Promise<{ deleted: string }> {
  return fetchJson(`/files?path=${encodeURIComponent(path)}`, { method: 'DELETE' });
}

export function readFileContent(path: string): Promise<{ path: string; content: string }> {
  return fetchJson(`/files/content?path=${encodeURIComponent(path)}`);
}

export function writeFileContent(path: string, content: string): Promise<{ path: string; status: string }> {
  return fetchJson('/files/content', {
    method: 'PUT',
    body: JSON.stringify({ path, content }),
  });
}

// --- Files (VM SFTP) ---

export function listVmFiles(sliceName: string, nodeName: string, path = '/home'): Promise<FileEntry[]> {
  return fetchJson(`/files/vm/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}?path=${encodeURIComponent(path)}`);
}

export function downloadVmFile(sliceName: string, nodeName: string, remotePath: string, destDir: string): Promise<{ downloaded: string; local_path: string }> {
  return fetchJson(`/files/vm/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}/download`, {
    method: 'POST',
    body: JSON.stringify({ remote_path: remotePath, dest_dir: destDir }),
  });
}

export function uploadToVm(sliceName: string, nodeName: string, source: string, dest: string): Promise<{ uploaded: string; remote_path: string }> {
  return fetchJson(`/files/vm/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}/upload`, {
    method: 'POST',
    body: JSON.stringify({ source, dest }),
  });
}

/** Upload files directly from the browser to a VM (bypassing container storage). */
export async function uploadDirectToVm(
  sliceName: string,
  nodeName: string,
  destPath: string,
  files: FileList | File[],
): Promise<{ uploaded: string[] }> {
  const form = new FormData();
  for (const f of Array.from(files)) {
    form.append('files', f);
  }
  const res = await fetch(
    `${BASE}/files/vm/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}/upload-direct?dest_path=${encodeURIComponent(destPath)}`,
    { method: 'POST', body: form },
  );
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json();
}

/** Upload files with explicit relative paths directly to a VM (for folder drag-and-drop). */
export async function uploadDirectToVmWithPaths(
  sliceName: string,
  nodeName: string,
  destPath: string,
  entries: Array<{ file: File; relativePath: string }>,
): Promise<{ uploaded: string[] }> {
  const form = new FormData();
  for (const { file, relativePath } of entries) {
    form.append('files', file, relativePath);
  }
  const res = await fetch(
    `${BASE}/files/vm/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}/upload-direct?dest_path=${encodeURIComponent(destPath)}`,
    { method: 'POST', body: form },
  );
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json();
}

/** Download a file from a VM directly to the browser/desktop. */
export async function downloadDirectFromVm(
  sliceName: string,
  nodeName: string,
  remotePath: string,
): Promise<void> {
  const url = `${BASE}/files/vm/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}/download-direct?remote_path=${encodeURIComponent(remotePath)}`;
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Download failed: ${res.status}`);
  const blob = await res.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = remotePath.split('/').pop() || 'download';
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
}

/** Download a folder from a VM as a zip file to the browser/desktop. */
export async function downloadFolderFromVm(
  sliceName: string,
  nodeName: string,
  remotePath: string,
): Promise<void> {
  const url = `${BASE}/files/vm/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}/download-folder?remote_path=${encodeURIComponent(remotePath)}`;
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Download failed: ${res.status}`);
  const blob = await res.blob();
  const folderName = remotePath.split('/').pop() || 'folder';
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `${folderName}.zip`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
}

/** Create a directory on the VM. */
export function vmMkdir(sliceName: string, nodeName: string, path: string): Promise<{ created: string }> {
  return fetchJson(`/files/vm/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}/mkdir`, {
    method: 'POST',
    body: JSON.stringify({ path }),
  });
}

/** Delete a file or directory on the VM. */
export function vmDelete(sliceName: string, nodeName: string, path: string): Promise<{ deleted: string }> {
  return fetchJson(`/files/vm/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}/delete`, {
    method: 'POST',
    body: JSON.stringify({ path }),
  });
}

/** Execute an ad-hoc command on a VM node. */
export function executeOnVm(sliceName: string, nodeName: string, command: string): Promise<{ stdout: string; stderr: string }> {
  return fetchJson(`/files/vm/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}/execute`, {
    method: 'POST',
    body: JSON.stringify({ command }),
  });
}

/** Read a text file from a VM for in-browser editing. */
export function readVmFileContent(sliceName: string, nodeName: string, path: string): Promise<{ path: string; content: string }> {
  return fetchJson(`/files/vm/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}/read-content`, {
    method: 'POST',
    body: JSON.stringify({ path }),
  });
}

/** Write a text file on a VM from in-browser editor. */
export function writeVmFileContent(sliceName: string, nodeName: string, path: string, content: string): Promise<{ path: string; status: string }> {
  return fetchJson(`/files/vm/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}/write-content`, {
    method: 'POST',
    body: JSON.stringify({ path, content }),
  });
}

// --- Files (Chameleon instance SFTP) ---
// Mirror the FABRIC VM file ops but target a Chameleon instance by instance_id + site

export function listChameleonInstanceFiles(instanceId: string, site: string, path = '/home/cc'): Promise<FileEntry[]> {
  const sp = new URLSearchParams({ site, path });
  return fetchJson(`/files/chameleon/${encodeURIComponent(instanceId)}?${sp.toString()}`);
}

export function readChameleonFileContent(instanceId: string, site: string, path: string): Promise<{ path: string; content: string }> {
  return fetchJson(`/files/chameleon/${encodeURIComponent(instanceId)}/read-content?site=${encodeURIComponent(site)}`, {
    method: 'POST',
    body: JSON.stringify({ path }),
  });
}

export function writeChameleonFileContent(instanceId: string, site: string, path: string, content: string): Promise<{ path: string; status: string }> {
  return fetchJson(`/files/chameleon/${encodeURIComponent(instanceId)}/write-content?site=${encodeURIComponent(site)}`, {
    method: 'POST',
    body: JSON.stringify({ path, content }),
  });
}

export function chameleonMkdir(instanceId: string, site: string, path: string): Promise<{ created: string }> {
  return fetchJson(`/files/chameleon/${encodeURIComponent(instanceId)}/mkdir?site=${encodeURIComponent(site)}`, {
    method: 'POST',
    body: JSON.stringify({ path }),
  });
}

export function chameleonDelete(instanceId: string, site: string, path: string): Promise<{ deleted: string }> {
  return fetchJson(`/files/chameleon/${encodeURIComponent(instanceId)}/delete?site=${encodeURIComponent(site)}`, {
    method: 'POST',
    body: JSON.stringify({ path }),
  });
}

export function executeOnChameleonInstance(instanceId: string, site: string, command: string): Promise<{ stdout: string; stderr: string }> {
  return fetchJson(`/files/chameleon/${encodeURIComponent(instanceId)}/execute?site=${encodeURIComponent(site)}`, {
    method: 'POST',
    body: JSON.stringify({ command }),
  });
}

export async function uploadDirectToChameleonInstance(
  instanceId: string,
  site: string,
  destPath: string,
  files: FileList | File[],
): Promise<{ uploaded: string[] }> {
  const form = new FormData();
  for (const f of Array.from(files)) {
    form.append('files', f);
  }
  const sp = new URLSearchParams({ site, dest_path: destPath });
  const res = await fetch(
    `${BASE}/files/chameleon/${encodeURIComponent(instanceId)}/upload-direct?${sp.toString()}`,
    { method: 'POST', body: form },
  );
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json();
}

export async function uploadDirectToChameleonInstanceWithPaths(
  instanceId: string,
  site: string,
  destPath: string,
  entries: Array<{ file: File; relativePath: string }>,
): Promise<{ uploaded: string[] }> {
  const form = new FormData();
  for (const { file, relativePath } of entries) {
    form.append('files', file, relativePath);
  }
  const sp = new URLSearchParams({ site, dest_path: destPath });
  const res = await fetch(
    `${BASE}/files/chameleon/${encodeURIComponent(instanceId)}/upload-direct?${sp.toString()}`,
    { method: 'POST', body: form },
  );
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json();
}

export async function downloadDirectFromChameleonInstance(
  instanceId: string,
  site: string,
  remotePath: string,
): Promise<void> {
  const sp = new URLSearchParams({ site, remote_path: remotePath });
  const res = await fetch(
    `${BASE}/files/chameleon/${encodeURIComponent(instanceId)}/download-direct?${sp.toString()}`,
  );
  if (!res.ok) {
    throw await apiError(res);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = remotePath.split('/').pop() || 'download';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

export async function downloadFolderFromChameleonInstance(
  instanceId: string,
  site: string,
  remotePath: string,
): Promise<void> {
  const sp = new URLSearchParams({ site, remote_path: remotePath });
  const res = await fetch(
    `${BASE}/files/chameleon/${encodeURIComponent(instanceId)}/download-folder?${sp.toString()}`,
  );
  if (!res.ok) {
    throw await apiError(res);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  const name = remotePath.split('/').pop() || 'folder';
  a.download = `${name}.tar.gz`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

// --- Schedule / Calendar ---

export function getScheduleCalendar(opts?: {
  days?: number;
  interval?: 'hour' | 'day' | 'week';
  site?: string;
  exclude_site?: string;
  show?: 'sites' | 'hosts' | 'all';
}): Promise<CalendarData> {
  const sp = new URLSearchParams();
  if (opts?.days !== undefined) sp.set('days', String(opts.days));
  if (opts?.interval) sp.set('interval', opts.interval);
  if (opts?.site) sp.set('site', opts.site);
  if (opts?.exclude_site) sp.set('exclude_site', opts.exclude_site);
  if (opts?.show) sp.set('show', opts.show);
  const qs = sp.toString();
  return fetchJson(`/schedule/calendar${qs ? `?${qs}` : ''}`);
}

export function findNextAvailable(params: { cores?: number; ram?: number; disk?: number; gpu?: string; site?: string }): Promise<NextAvailableResult> {
  const sp = new URLSearchParams();
  if (params.cores) sp.set('cores', String(params.cores));
  if (params.ram) sp.set('ram', String(params.ram));
  if (params.disk) sp.set('disk', String(params.disk));
  if (params.gpu) sp.set('gpu', params.gpu);
  if (params.site) sp.set('site', params.site);
  return fetchJson(`/schedule/next-available?${sp.toString()}`);
}

export function getAlternatives(params: { cores?: number; ram?: number; disk?: number; gpu?: string; preferred_site: string }): Promise<AlternativeResult> {
  const sp = new URLSearchParams();
  if (params.cores) sp.set('cores', String(params.cores));
  if (params.ram) sp.set('ram', String(params.ram));
  if (params.disk) sp.set('disk', String(params.disk));
  if (params.gpu) sp.set('gpu', params.gpu);
  sp.set('preferred_site', params.preferred_site);
  return fetchJson(`/schedule/alternatives?${sp.toString()}`);
}

// --- Reservations ---

export interface Reservation {
  id: string;
  slice_name: string;
  scheduled_time: string;
  duration_hours: number;
  auto_submit: boolean;
  status: 'pending' | 'active' | 'completed' | 'failed';
  created_at: string;
  error?: string | null;
}

export function listReservations(): Promise<Reservation[]> {
  return fetchJson('/schedule/reservations');
}

export function createReservation(data: { slice_name: string; scheduled_time: string; duration_hours?: number; auto_submit?: boolean }): Promise<Reservation> {
  return fetchJson('/schedule/reservations', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
}

export function deleteReservation(id: string): Promise<void> {
  return fetchJson(`/schedule/reservations/${id}`, { method: 'DELETE' });
}

// --- Detailed Health Check ---

export interface DetailedHealthCheck {
  status: 'healthy' | 'degraded';
  uptime_seconds: number;
  version: string;
  checks: Record<string, { ok: boolean; message?: string; latency_ms?: number; port?: number; sites_configured?: number }>;
  slices: { active: number; total: number };
  memory_mb?: number;
  disk_free_gb?: number;
}

export function getDetailedHealth(): Promise<DetailedHealthCheck> {
  return fetchJson('/health/detailed');
}

// --- Provisioning ---

export function addProvision(rule: { source: string; slice_name: string; node_name: string; dest: string }): Promise<ProvisionRule> {
  return fetchJson('/files/provisions', {
    method: 'POST',
    body: JSON.stringify(rule),
  });
}

export function listProvisions(sliceName: string): Promise<ProvisionRule[]> {
  return fetchJson(`/files/provisions/${encodeURIComponent(sliceName)}`);
}

export function deleteProvision(sliceName: string, id: string): Promise<{ deleted: string }> {
  return fetchJson(`/files/provisions/${encodeURIComponent(sliceName)}/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

export function executeProvisions(sliceName: string, nodeName?: string): Promise<Array<{ id: string; status: string; detail?: string }>> {
  const q = nodeName ? `?node_name=${encodeURIComponent(nodeName)}` : '';
  return fetchJson(`/files/provisions/${encodeURIComponent(sliceName)}/execute${q}`, { method: 'POST' });
}

// --- Boot Config ---

export function getBootConfig(sliceName: string, nodeName: string): Promise<BootConfig> {
  return fetchJson(`/files/boot-config/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}`);
}

export function saveBootConfig(sliceName: string, nodeName: string, config: BootConfig): Promise<BootConfig> {
  return fetchJson(`/files/boot-config/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}`, {
    method: 'PUT',
    body: JSON.stringify(config),
  });
}

export function executeBootConfig(sliceName: string, nodeName: string): Promise<BootExecResult[]> {
  return fetchJson(`/files/boot-config/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}/execute`, {
    method: 'POST',
  });
}

export function executeAllBootConfigs(sliceName: string): Promise<Record<string, BootExecResult[]>> {
  return fetchJson(`/files/boot-config/${encodeURIComponent(sliceName)}/execute-all`, {
    method: 'POST',
  });
}

export interface BootConfigStreamEvent {
  event: 'node' | 'step' | 'output' | 'error' | 'done';
  node?: string;
  type?: string;
  id?: string;
  message: string;
  status?: string;
}

export async function executeBootConfigStream(
  sliceName: string,
  onEvent: (evt: BootConfigStreamEvent) => void,
): Promise<void> {
  const res = await fetch(`${BASE}/files/boot-config/${encodeURIComponent(sliceName)}/execute-all-stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
  });
  if (!res.ok) {
    throw await apiError(res);
  }
  const reader = res.body?.getReader();
  if (!reader) throw new Error('No response body');
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop() || '';
    for (const line of lines) {
      if (line.startsWith('data: ')) {
        try {
          const evt = JSON.parse(line.slice(6)) as BootConfigStreamEvent;
          onEvent(evt);
        } catch { /* skip malformed */ }
      }
    }
  }
}

// --- Project Details (UIS API) ---

export function getProjectDetails(uuid: string): Promise<ProjectDetails> {
  return fetchJson(`/projects/${encodeURIComponent(uuid)}/details`);
}


// --- Projects (Core API) ---

let _userProjectsCache: Promise<{ projects: Array<{ name: string; uuid: string }>; active_project_id: string }> | null = null;

export function listUserProjects(force = false): Promise<{ projects: Array<{ name: string; uuid: string }>; active_project_id: string }> {
  if (force) _userProjectsCache = null;
  if (!_userProjectsCache) {
    _userProjectsCache = fetchJson('/projects');
    _userProjectsCache.catch(() => { _userProjectsCache = null; });
  }
  return _userProjectsCache;
}

export function invalidateUserProjectsCache(): void {
  _userProjectsCache = null;
}

export function switchProject(projectId: string): Promise<{ status: string; project_id: string; token_refreshed?: boolean; needs_relogin?: boolean; warning?: string }> {
  return fetchJson('/projects/switch', {
    method: 'POST',
    body: JSON.stringify({ project_id: projectId }),
  });
}

export function saveConfig(config: {
  project_id: string;
  bastion_username: string;
  credmgr_host?: string;
  orchestrator_host?: string;
  core_api_host?: string;
  bastion_host?: string;
  am_host?: string;
  log_level?: string;
  log_file?: string;
  avoid?: string;
  ssh_command_line?: string;
  litellm_api_key?: string;
  nrp_api_key?: string;
}): Promise<{ status: string; configured: boolean }> {
  return fetchJson('/config/save', {
    method: 'POST',
    body: JSON.stringify(config),
  });
}

// -- Recipes ---------------------------------------------------------------

export function listRecipes(): Promise<RecipeSummary[]> {
  return fetchJson('/recipes');
}

export function toggleRecipeStar(name: string, starred: boolean): Promise<RecipeSummary> {
  return fetchJson(`/recipes/${encodeURIComponent(name)}`, {
    method: 'PATCH',
    body: JSON.stringify({ starred }),
  });
}

export function executeRecipe(name: string, sliceName: string, nodeName: string): Promise<RecipeExecResult> {
  return fetchJson(`/recipes/${encodeURIComponent(name)}/execute/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}`, {
    method: 'POST',
  });
}

export interface RecipeStreamEvent {
  event: 'step' | 'output' | 'error' | 'done';
  message?: string;
  status?: string;
  results?: Array<{ type: string; status: string; detail?: string }>;
}

export async function executeRecipeStream(
  name: string,
  sliceName: string,
  nodeName: string,
  onEvent: (evt: RecipeStreamEvent) => void,
): Promise<void> {
  const res = await fetch(`${BASE}/recipes/${encodeURIComponent(name)}/execute/${encodeURIComponent(sliceName)}/${encodeURIComponent(nodeName)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
  });
  if (!res.ok) {
    throw await apiError(res);
  }
  const reader = res.body?.getReader();
  if (!reader) throw new Error('No response body');
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop() || '';
    for (const line of lines) {
      if (line.startsWith('data: ')) {
        try {
          const evt = JSON.parse(line.slice(6)) as RecipeStreamEvent;
          onEvent(evt);
        } catch { /* skip malformed */ }
      }
    }
  }
}

// -- Experiments -----------------------------------------------------------

export interface ExperimentSummary {
  name: string;
  description: string;
  author: string;
  tags: string[];
  dir_name: string;
  script_count: number;
  has_template: boolean;
  has_readme: boolean;
  is_experiment?: boolean;
  created?: string;
}

export interface ExperimentDetail extends ExperimentSummary {
  readme: string;
  scripts: Array<{ filename: string }>;
  variables?: ExperimentVariable[];
}

export interface ExperimentTemplate {
  format: string;
  name: string;
  description: string;
  author: string;
  tags: string[];
  created: string;
  variables: ExperimentVariable[];
  fabric: { nodes: any[]; networks: any[]; facility_ports: any[]; port_mirrors: any[] };
  chameleon: { nodes: any[]; networks: any[]; floating_ips: string[] };
  cross_testbed: { connections: any[] };
  dir_name?: string;
  /** @deprecated use fabric/chameleon fields instead */
  testbeds?: string[];
}

export function listExperiments(): Promise<ExperimentSummary[]> {
  return fetchJson('/experiments');
}

export function getExperiment(name: string): Promise<ExperimentDetail> {
  return fetchJson(`/experiments/${encodeURIComponent(name)}`);
}

export function createExperiment(body: { name: string; description?: string; author?: string; tags?: string[]; slice_name?: string }): Promise<ExperimentSummary> {
  return fetchJson('/experiments', { method: 'POST', body: JSON.stringify(body) });
}

export function deleteExperiment(name: string): Promise<{ status: string }> {
  return fetchJson(`/experiments/${encodeURIComponent(name)}`, { method: 'DELETE' });
}

export function loadExperiment(name: string, sliceName?: string, variables?: Record<string, string>): Promise<SliceData> {
  return fetchJson(`/experiments/${encodeURIComponent(name)}/load`, {
    method: 'POST',
    body: JSON.stringify({ slice_name: sliceName || '', variables: variables || {} }),
  });
}

export function getExperimentTemplate(name: string): Promise<ExperimentTemplate> {
  return fetchJson(`/experiments/${encodeURIComponent(name)}/template`);
}

export function saveExperiment(data: {
  name: string;
  description: string;
  slice_name: string;
  variables?: ExperimentVariable[];
  author?: string;
  tags?: string[];
}): Promise<ExperimentTemplate> {
  return fetchJson('/experiments/save', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export function getExperimentReadme(name: string): Promise<{ content: string }> {
  return fetchJson(`/experiments/${encodeURIComponent(name)}/readme`);
}

export function updateExperimentReadme(name: string, content: string): Promise<{ status: string }> {
  return fetchJson(`/experiments/${encodeURIComponent(name)}/readme`, {
    method: 'PUT',
    body: JSON.stringify({ content }),
  });
}

export function getExperimentScript(name: string, filename: string): Promise<{ filename: string; content: string }> {
  return fetchJson(`/experiments/${encodeURIComponent(name)}/scripts/${encodeURIComponent(filename)}`);
}

export function saveExperimentScript(name: string, filename: string, content: string): Promise<{ status: string }> {
  return fetchJson(`/experiments/${encodeURIComponent(name)}/scripts/${encodeURIComponent(filename)}`, {
    method: 'PUT',
    body: JSON.stringify({ content }),
  });
}

export function deleteExperimentScript(name: string, filename: string): Promise<{ status: string }> {
  return fetchJson(`/experiments/${encodeURIComponent(name)}/scripts/${encodeURIComponent(filename)}`, {
    method: 'DELETE',
  });
}

// -- Tunnels ---------------------------------------------------------------

export interface TunnelInfo {
  id: string;
  slice_name: string;
  node_name: string;
  remote_port: number;
  local_port: number;
  created_at: number;
  last_connection_at: number;
  status: string;
  protocol: string;
  error: string | null;
}

export function createTunnel(sliceName: string, nodeName: string, port: number, protocol: string = 'http'): Promise<TunnelInfo> {
  return fetchJson('/tunnels', {
    method: 'POST',
    body: JSON.stringify({ slice_name: sliceName, node_name: nodeName, port, protocol }),
  });
}

export function listTunnels(): Promise<TunnelInfo[]> {
  return fetchJson('/tunnels');
}

export function closeTunnel(tunnelId: string): Promise<{ status: string; id: string }> {
  return fetchJson(`/tunnels/${encodeURIComponent(tunnelId)}`, { method: 'DELETE' });
}

// -- Storage ---------------------------------------------------------------

export function checkForUpdate(): Promise<UpdateInfo> {
  return fetchJson('/config/check-update');
}

export function rebuildStorage(): Promise<{
  status: string;
  directories: number;
  directories_created: number;
}> {
  return fetchJson('/config/rebuild-storage', { method: 'POST' });
}

// --- Unified Settings ---

export function getSettings(): Promise<LoomAISettings> {
  return fetchJson('/settings');
}

export function saveSettings(settings: LoomAISettings): Promise<LoomAISettings> {
  return fetchJson('/settings', {
    method: 'PUT',
    body: JSON.stringify(settings),
  });
}

/**
 * Also list other project members' slices (read-only). The settings route
 * merges partial updates, so only this key is sent.
 */
export function setShowProjectSlices(show: boolean): Promise<LoomAISettings> {
  return fetchJson('/settings', {
    method: 'PUT',
    body: JSON.stringify({ fabric: { show_project_slices: show } }),
  });
}

/** Onboarding tour preference + "Help Improve LoomAI" consent-prompt state. */
export interface OnboardingState {
  show_tour_on_login: boolean;
  capture_conversations: boolean;
  /** True once the consent prompt was answered either way (or the user already opted in). */
  capture_conversations_answered: boolean;
  /** ISO-8601 UTC time of the latest consent choice, or null if never made. */
  capture_conversations_decided_at?: string | null;
  /** False when this deployment has no conversation collector: nothing to consent to. */
  capture_configured?: boolean;
}

export function getOnboarding(): Promise<OnboardingState> {
  return fetchJson('/settings/onboarding');
}

/** Touches only these keys (no FABlib reset). Sending capture_conversations records an answer. */
export function updateOnboarding(
  patch: { show_tour_on_login?: boolean; capture_conversations?: boolean },
): Promise<OnboardingState> {
  return fetchJson('/settings/onboarding', {
    method: 'PUT',
    body: JSON.stringify(patch),
  });
}

export function getToolConfigs(): Promise<ToolConfigStatus[]> {
  return fetchJson('/config/tool-configs');
}

export function resetToolConfig(tool: string): Promise<{ status: string }> {
  return fetchJson(`/config/tool-configs/${encodeURIComponent(tool)}/reset`, {
    method: 'POST',
  });
}

export function getHarnessStatuses(): Promise<HarnessConfigStatusResponse> {
  return fetchJson('/ai/tools/harnesses');
}

export function syncHarnessDefaults(harness: string): Promise<HarnessConfigSyncResponse> {
  return fetchJson(`/ai/tools/harnesses/${encodeURIComponent(harness)}/sync`, {
    method: 'POST',
  });
}

export function resetHarnessDefaults(harness: string): Promise<HarnessConfigResetResponse> {
  return fetchJson(`/ai/tools/harnesses/${encodeURIComponent(harness)}/reset`, {
    method: 'POST',
  });
}

export function getHarnessDocsUrl(harness: string): string {
  return `${BASE}/ai/tools/harnesses/${encodeURIComponent(harness)}/docs`;
}

// Claude Code config management
export interface ClaudeConfigFile {
  name: string;
  content: string | null;
}

export interface ClaudeConfigStatus {
  files: ClaudeConfigFile[];
  logged_in: boolean;
  account_email: string | null;
}

export function getClaudeConfigFiles(): Promise<ClaudeConfigStatus> {
  return fetchJson('/config/claude-code/files');
}

export function updateClaudeConfigFile(filename: string, content: string): Promise<{ status: string }> {
  return fetchJson(`/config/claude-code/files/${encodeURIComponent(filename)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content }),
  });
}

export function triggerClaudeBackup(): Promise<{ status: string }> {
  return fetchJson('/config/claude-code/backup', { method: 'POST' });
}

// Folder browsing for AI tools
export interface FolderBrowseResult {
  path: string;
  parent: string | null;
  folders: string[];
  error?: string;
}

export function browseAiFolders(path?: string): Promise<FolderBrowseResult> {
  const params = path ? `?path=${encodeURIComponent(path)}` : '';
  return fetchJson(`/ai/browse-folders${params}`);
}

// --- Multi-User Management ---

export function listUsers(): Promise<UsersResponse> {
  return fetchJson('/users');
}

export function switchUser(uuid: string): Promise<{ status: string; active_user: string }> {
  return fetchJson('/users/switch', {
    method: 'POST',
    body: JSON.stringify({ uuid }),
  });
}

export function removeUser(uuid: string, deleteData: boolean = false): Promise<{ status: string; removed: string }> {
  const params = deleteData ? '?delete_data=true' : '';
  return fetchJson(`/users/${encodeURIComponent(uuid)}${params}`, { method: 'DELETE' });
}

export function migrateCurrentUser(): Promise<{ status: string; message: string; uuid?: string }> {
  return fetchJson('/users/migrate-current', { method: 'POST' });
}

// --- Settings Validation ---

export interface SettingTestResult {
  ok: boolean;
  message: string;
  latency_ms?: number;
  expires_at?: string;
  model_count?: number;
  project_name?: string;
  endpoint_style?: 'auto' | 'chat' | 'responses' | 'non-chat';
  model_type?: string;
  models?: string[];
  warnings?: string[];
}

export function testSetting(settingName: string, body?: Record<string, unknown>): Promise<SettingTestResult> {
  return fetchJson(`/settings/test/${settingName}`, {
    method: 'POST',
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
}

export type AiKeyProvider = 'fabric' | 'nrp';

/** Check a pasted model API key with its provider and store it (400 with the reason when refused). */
export function saveAiKey(provider: AiKeyProvider, apiKey: string, force = false): Promise<{
  status: string; saved: boolean; checked: boolean; message: string; model_count?: number | null;
}> {
  return fetchJson(`/config/ai-key/${provider}`, {
    method: 'PUT',
    body: JSON.stringify({ api_key: apiKey, force }),
  });
}

/** Remove a stored model API key. */
export function removeAiKey(provider: AiKeyProvider): Promise<{ status: string; removed: boolean }> {
  return fetchJson(`/config/ai-key/${provider}`, { method: 'DELETE' });
}

export function testAllSettings(): Promise<Record<string, SettingTestResult>> {
  return fetchJson('/settings/test-all', { method: 'POST' });
}

export function testCustomProvider(
  base_url: string,
  api_key: string,
  endpoint_style: 'auto' | 'chat' | 'responses' | 'non-chat' = 'auto',
  model?: string,
): Promise<SettingTestResult> {
  return fetchJson('/config/provider/test', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ base_url, api_key, endpoint_style, model }),
  });
}

// --- MCP servers ---

export interface MCPToolInfo {
  name: string;
  description: string;
  input_schema?: Record<string, unknown>;
}

export interface MCPServerStatus {
  reachable: boolean;
  tool_count: number;
  error: string;
  auth_warning?: string;
  latency_ms?: number | null;
  local?: boolean;
  server_info?: { name?: string; version?: string };
  instructions?: string;
  tools?: MCPToolInfo[];
}

export interface MCPServerInfo {
  name: string;
  label: string;
  description: string;
  transport: 'http' | 'stdio';
  url: string;
  auth: 'none' | 'fabric_token';
  harness: boolean;
  loomai: boolean;
  requires_staff: boolean;
  docs_url: string;
  topics: string[];
  builtin: boolean;
  command: string[];
  harnesses: string[];
  status?: MCPServerStatus;
}

export function getMCPServers(probe = true): Promise<{ servers: MCPServerInfo[] }> {
  return fetchJson(`/ai/mcp/servers?probe=${probe ? 'true' : 'false'}`);
}

export function getMCPServer(name: string, force = false): Promise<MCPServerInfo> {
  return fetchJson(`/ai/mcp/servers/${encodeURIComponent(name)}?force=${force ? 'true' : 'false'}`);
}

export function probeMCPServer(name: string): Promise<MCPServerStatus> {
  return fetchJson(`/ai/mcp/servers/${encodeURIComponent(name)}/probe`, { method: 'POST' });
}

// --- Assistant mode and protection view (WARP; backend app/routes/policy.py) ---

/** A ceiling that lowered the mode's level: the rulebook, the environment or the model. */
export interface PolicyCap {
  kind: 'rulebook' | 'environment' | 'model' | string;
  value: string;
  level: string;
}

export interface PolicyModeOption {
  id: string;
  label: string;
  level: string;
  effective_level: string;
  capped_by: PolicyCap[];
  /** False when the mode cannot be chosen yet (Handle it needs a project limit). */
  available?: boolean;
  unavailable_reason?: string;
}

export interface PolicyModeStatus {
  ok: boolean;
  /** False while the gate only records its decisions. */
  enforcing: boolean;
  default_mode: string | null;
  /** Show every tool call's explanation. Always true in Guide me. */
  explain_steps?: boolean;
  /** True in Guide me, where the switch cannot be turned off. */
  explain_steps_locked?: boolean;
  /** The one-time Guide me offer was answered. */
  guide_offered?: boolean;
  mode?: string;
  label?: string;
  mode_level?: string;
  level?: string;
  environment?: string;
  model_tier?: string | null;
  capped_by?: PolicyCap[];
  modes: PolicyModeOption[];
}

export type ProtectionStatus = 'in_force' | 'not_in_force' | 'advisory' | 'unknown';

export interface ProtectionRow {
  id: string;
  title: string;
  status: ProtectionStatus;
  summary: string;
  details: string[];
  enforced_by: string;
}

export interface ProtectionView {
  checked_at: string;
  enforcing: boolean;
  rows: ProtectionRow[];
}

/** The gate's decision on one tool call, sent with the chat's `tool_call` event. */
export interface ToolGateDecision {
  decision: 'auto' | 'ask' | 'deny';
  rule: string;
  level: string;
  effects: string[];
  asks: string[];
  enforcing: boolean;
}

function modelParam(model?: string): string {
  return model ? `?model=${encodeURIComponent(model)}` : '';
}

export function getPolicyMode(model?: string): Promise<PolicyModeStatus> {
  return fetchJson(`/policy/mode${modelParam(model)}`);
}

export function setPolicyMode(mode: string, model?: string): Promise<PolicyModeStatus> {
  return fetchJson(`/policy/mode${modelParam(model)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mode }),
  });
}

/** Save the explain switch and/or mark the Guide me offer answered (and optionally a mode). */
export function updatePolicySettings(
  patch: { mode?: string; explain_steps?: boolean; guide_offered?: boolean },
  model?: string,
): Promise<PolicyModeStatus> {
  return fetchJson(`/policy/mode${modelParam(model)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
}

/** Where a tool call acts (backend app/tool_steps.py). */
export type ToolScope = 'read' | 'draft' | 'local' | 'fabric' | 'chameleon' | 'sphere' | 'external';

/** How a tool call ended: sent with the chat's `tool_result` event. */
export type ToolStatus = 'ok' | 'failed' | 'timeout' | 'not_run' | 'waiting';

/** An approval after the Approve or Deny button (backend app/approvals.py). */
export interface ApprovalOutcome {
  approval_id: string;
  state: 'pending' | 'approved' | 'denied' | 'expired' | 'voided' | 'consumed';
  tool: string;
  result?: string | null;
  result_status?: ToolStatus | null;
  /** From Approve: 'running' while the call runs after the response. */
  status?: ToolStatus | 'running';
}

/**
 * The Approve button: approve the call and run exactly it. Resolves at once
 * with status 'running'; the call runs after the response (a long one would
 * outlast a proxy timeout), so poll getApproval for its result_status.
 */
export function approveAndRun(approvalId: string): Promise<ApprovalOutcome> {
  return fetchJson(`/approvals/${encodeURIComponent(approvalId)}/approve?run=true`, { method: 'POST' });
}

export function getApproval(approvalId: string): Promise<ApprovalOutcome> {
  return fetchJson(`/approvals/${encodeURIComponent(approvalId)}`);
}

/** A waiting call as the approvals tray lists it (any surface: chat, a coding agent's REST call, MCP). */
export interface PendingApproval extends ApprovalOutcome {
  surface: 'chat' | 'harness' | 'rest' | string;
  arguments: Record<string, unknown>;
  effects: string[];
  resource_id?: string | null;
  conversation_id?: string;
  created: number;
  expires: number;
  /** What the gate saw: for a REST call, its method and concrete path. */
  shown?: { method?: string; path?: string };
}

export function listApprovals(state: ApprovalOutcome['state'] = 'pending'): Promise<{ approvals: PendingApproval[] }> {
  return fetchJson(`/approvals?state=${encodeURIComponent(state)}`);
}

/**
 * Approve without running: for a coding agent's call, which the agent then
 * sends again with the approval (it runs once). A chat call uses approveAndRun.
 */
export function approveApproval(approvalId: string): Promise<ApprovalOutcome> {
  return fetchJson(`/approvals/${encodeURIComponent(approvalId)}/approve`, { method: 'POST' });
}

/** The Deny button: the call is not run. */
export function denyApproval(approvalId: string): Promise<ApprovalOutcome> {
  return fetchJson(`/approvals/${encodeURIComponent(approvalId)}/deny`, { method: 'POST' });
}

export function getProtectionView(model?: string): Promise<ProtectionView> {
  return fetchJson(`/protection${modelParam(model)}`);
}

// --- Saved assistant conversations (backend app/routes/chat_history.py) ---

export interface ChatSessionSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface ChatSessionMessage {
  role: 'user' | 'assistant';
  content: string;
  toolCalls?: { name: string; arguments: Record<string, unknown>; result?: string; reason?: string; status?: ToolStatus }[];
}

export interface ChatSessionDetail {
  id: string;
  title: string;
  updated_at: string;
  model: string;
  messages: ChatSessionMessage[];
}

export function listChatSessions(): Promise<{ sessions: ChatSessionSummary[] }> {
  return fetchJson('/ai/chat/sessions');
}

export function getChatSession(id: string): Promise<ChatSessionDetail> {
  return fetchJson(`/ai/chat/sessions/${encodeURIComponent(id)}`);
}

export function renameChatSession(id: string, title: string): Promise<{ id: string; title: string }> {
  return fetchJson(`/ai/chat/sessions/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title }),
  });
}

export function deleteChatSession(id: string): Promise<{ deleted: string }> {
  return fetchJson(`/ai/chat/sessions/${encodeURIComponent(id)}`, { method: 'DELETE' });
}
