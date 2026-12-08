// Availability answers from the FABRIC resource calendar
// (GET /api/schedule/calendar): "which sites have an A40 free on Nov 20?".
// Component models come from the data, so new hardware shows up without a
// code change.
import type { CalendarData, CalendarHostSlot, CalendarSiteSlot } from '../types/fabric';

export type Slot = CalendarSiteSlot | CalendarHostSlot;

/** Component families, in display order. */
export const COMPONENT_FAMILIES = ['GPU', 'FPGA', 'SmartNIC', 'Storage', 'SharedNIC', 'Other'] as const;
export type ComponentFamily = typeof COMPONENT_FAMILIES[number];

/** Base resources, then "family:<GPU>" (all models of a family), then model keys. */
export type ResourceKey = string;
export const BASE_RESOURCES: { key: ResourceKey; label: string; unit: string }[] = [
  { key: 'cores', label: 'Cores', unit: 'cores' },
  { key: 'ram', label: 'RAM', unit: 'GB' },
  { key: 'disk', label: 'Disk', unit: 'GB' },
];

const KNOWN_LABELS: Record<string, string> = {
  'GPU-Tesla T4': 'GPU Tesla T4',
  'NVME-P4510': 'NVMe P4510',
};

/** Family of a calendar component key such as "GPU-A40" or "SmartNIC-ConnectX-6". */
export function componentFamily(key: string): ComponentFamily {
  const k = key.toLowerCase();
  if (k.startsWith('gpu')) return 'GPU';
  if (k.startsWith('fpga')) return 'FPGA';
  if (k.startsWith('sharednic')) return 'SharedNIC';
  if (k.startsWith('smartnic') || k.startsWith('nic')) return 'SmartNIC';
  if (k.startsWith('nvme') || k.startsWith('storage')) return 'Storage';
  return 'Other';
}

export function familyLabel(family: string): string {
  return family === 'SharedNIC' ? 'Shared NIC' : family === 'Storage' ? 'NVMe' : family;
}

/** Display label for a resource key. */
export function resourceLabel(key: ResourceKey): string {
  const base = BASE_RESOURCES.find((r) => r.key === key);
  if (base) return base.label;
  if (key.startsWith('family:')) return `Any ${familyLabel(key.slice(7))}`;
  return KNOWN_LABELS[key] || key.replace(/-/g, ' ');
}

function familyOrder(key: string): number {
  return COMPONENT_FAMILIES.indexOf(componentFamily(key));
}

/** Every component model with capacity anywhere in the calendar, sorted by family then name. */
export function componentModels(data: CalendarData | null): string[] {
  const keys = new Set<string>();
  for (const slot of data?.data || []) {
    for (const row of [...(slot.sites || []), ...(slot.hosts || [])]) {
      for (const [k, v] of Object.entries(row.components || {})) {
        if (v && v.capacity > 0) keys.add(k);
      }
    }
  }
  return Array.from(keys).sort((a, b) => familyOrder(a) - familyOrder(b) || a.localeCompare(b));
}

/** Free and total amount of ``key`` in one site/host slot. */
export function amount(slot: Slot, key: ResourceKey): { free: number; total: number } {
  if (key === 'cores') return { free: slot.cores_available, total: slot.cores_capacity };
  if (key === 'ram') return { free: slot.ram_available, total: slot.ram_capacity };
  if (key === 'disk') return { free: slot.disk_available, total: slot.disk_capacity };
  let free = 0;
  let total = 0;
  const family = key.startsWith('family:') ? key.slice(7) : '';
  for (const [k, v] of Object.entries(slot.components || {})) {
    if (!v || v.capacity <= 0) continue;
    if (family ? componentFamily(k) === family : k === key) {
      free += v.available;
      total += v.capacity;
    }
  }
  return { free: Math.max(0, free), total };
}

/** Utilization 0..1 for ``key`` (0 = all free); 0 when there is no capacity. */
export function utilization(slot: Slot, key: ResourceKey): number {
  const { free, total } = amount(slot, key);
  return total > 0 ? Math.max(0, Math.min(1, 1 - free / total)) : 0;
}

/** Compact number for a heatmap cell: 7, 128, 1.2k, 15k. */
export function compactCount(n: number): string {
  if (n < 1000) return String(Math.round(n));
  const k = n / 1000;
  return `${k < 10 ? k.toFixed(1).replace(/\.0$/, '') : Math.round(k)}k`;
}

/** Site prefix of a FABRIC host name ("renc-w1.fabric-testbed.net" -> "RENC"). */
export function siteFromHost(hostName: string): string {
  return (hostName.split('-')[0] || hostName).toUpperCase();
}

const EMPTY: Omit<Slot, 'name'> = {
  cores_available: 0, cores_capacity: 0, ram_available: 0, ram_capacity: 0,
  disk_available: 0, disk_capacity: 0, components: {},
};

/**
 * One row per site with one entry per time slot. Site totals are summed from
 * the site's hosts when host data is present (the orchestrator's site
 * aggregates can be inaccurate), otherwise taken from the site entry.
 */
export function siteRows(data: CalendarData | null): { name: string; slots: Slot[] }[] {
  const slots = data?.data || [];
  const names = new Set<string>();
  for (const slot of slots) for (const s of slot.sites || []) names.add(s.name);
  const hasHosts = slots.some((sl) => sl.hosts && sl.hosts.length > 0);
  return Array.from(names).sort().map((name) => ({
    name,
    slots: slots.map((slot) => {
      if (hasHosts) {
        const hosts = (slot.hosts || []).filter((h) => siteFromHost(h.name) === name.toUpperCase());
        if (hosts.length > 0) {
          const agg: Slot = { name, ...EMPTY, components: {} };
          for (const h of hosts) {
            agg.cores_available += h.cores_available;
            agg.cores_capacity += h.cores_capacity;
            agg.ram_available += h.ram_available;
            agg.ram_capacity += h.ram_capacity;
            agg.disk_available += h.disk_available;
            agg.disk_capacity += h.disk_capacity;
            for (const [k, v] of Object.entries(h.components || {})) {
              const c = agg.components[k] || (agg.components[k] = { available: 0, capacity: 0 });
              c.available += v.available;
              c.capacity += v.capacity;
            }
          }
          return agg;
        }
      }
      return (slot.sites || []).find((s) => s.name === name) || { name, ...EMPTY, components: {} };
    }),
  }));
}

/** One row per host with one entry per time slot (empty when the calendar has no host data). */
export function hostRows(data: CalendarData | null): { name: string; site: string; slots: Slot[] }[] {
  const slots = data?.data || [];
  const names = new Set<string>();
  for (const slot of slots) for (const h of slot.hosts || []) names.add(h.name);
  return Array.from(names).sort().map((name) => ({
    name,
    site: siteFromHost(name),
    slots: slots.map((slot) => (slot.hosts || []).find((h) => h.name === name) || { name, ...EMPTY, components: {} }),
  }));
}

/** Short host label: "tacc-w3.fabric-testbed.net" -> "tacc-w3". */
export function shortHost(name: string): string {
  return name.split('.')[0];
}

export interface HostAmount {
  host: string;
  site: string;
  free: number;
  total: number;
}

export interface ResourceSummary {
  key: ResourceKey;
  label: string;
  family: string;
  free: number;
  total: number;
  /** Most of this resource free on a single host: the most one VM can get. */
  maxOnHost: number;
  /** Hosts that have this resource, most free first. */
  hosts: HostAmount[];
}

/**
 * Availability of every component model (plus base resources) in one time
 * slot, per host: a VM is placed on one host, so the useful answer is which
 * hosts have it free and how much one host can give.
 */
export function summarizeSlot(
  rows: { name: string; site: string; slots: Slot[] }[],
  slotIndex: number,
  models: string[],
  includeBase = true,
): ResourceSummary[] {
  const keys = [...(includeBase ? BASE_RESOURCES.map((r) => r.key) : []), ...models];
  return keys.map((key) => {
    const hosts = rows
      .map((r) => ({ host: r.name, site: r.site, ...amount(r.slots[slotIndex] || { name: r.name, ...EMPTY }, key) }))
      .filter((h) => h.total > 0)
      .sort((a, b) => b.free - a.free || a.host.localeCompare(b.host));
    return {
      key,
      label: resourceLabel(key),
      family: BASE_RESOURCES.some((r) => r.key === key) ? 'Compute' : familyLabel(componentFamily(key)),
      free: hosts.reduce((n, h) => n + h.free, 0),
      total: hosts.reduce((n, h) => n + h.total, 0),
      maxOnHost: hosts.reduce((m, h) => Math.max(m, h.free), 0),
      hosts,
    };
  });
}

/** Hosts with ``key`` free, as "tacc-w3 2, renc-w1 1" (at most ``limit``). */
export function freeHostsText(r: ResourceSummary, limit = 8): string {
  const free = r.hosts.filter((h) => h.free > 0);
  if (free.length === 0) return 'none free';
  const shown = free.slice(0, limit).map((h) => `${shortHost(h.host)} ${compactCount(h.free)}`);
  return free.length > limit ? `${shown.join(', ')}, +${free.length - limit} more` : shown.join(', ');
}

/** Plain-text answer to paste into an email or chat. */
export function summaryText(summary: ResourceSummary[], when: string): string {
  const lines = [`FABRIC availability for ${when} (free / total; a VM must fit on one host):`];
  for (const r of summary) {
    if (r.total === 0) continue;
    const unit = BASE_RESOURCES.find((b) => b.key === r.key)?.unit;
    const u = unit ? ` ${unit}` : '';
    lines.push(`- ${r.label}: ${r.free} / ${r.total}${u} free; up to ${r.maxOnHost}${u} on one host (${freeHostsText(r)})`);
  }
  return lines.join('\n');
}

// --- Finding a host for one VM -------------------------------------------

/** One VM's needs. Zero / '' means "no requirement". */
export interface VmRequest {
  cores: number;
  ram: number;
  disk: number;
  /** Component model key or "family:GPU"; '' for none. */
  component: string;
  count: number;
  /** Site name; '' for any. */
  site: string;
}

export function hasRequirement(req: VmRequest): boolean {
  return req.cores > 0 || req.ram > 0 || req.disk > 0 || !!req.component;
}

/** Does this host slot have everything the VM needs at the same time? */
export function hostFits(slot: Slot, req: VmRequest): boolean {
  if (req.cores > 0 && slot.cores_available < req.cores) return false;
  if (req.ram > 0 && slot.ram_available < req.ram) return false;
  if (req.disk > 0 && slot.disk_available < req.disk) return false;
  if (req.component && amount(slot, req.component).free < Math.max(1, req.count)) return false;
  return true;
}

type HostRow = { name: string; site: string; slots: Slot[] };

function inSite(row: HostRow, req: VmRequest): boolean {
  return !req.site || row.site === req.site.toUpperCase();
}

/** Hosts the VM fits on in one time slot. */
export function fittingHosts(rows: HostRow[], slotIndex: number, req: VmRequest): string[] {
  return rows.filter((r) => inSite(r, req) && r.slots[slotIndex] && hostFits(r.slots[slotIndex], req)).map((r) => r.name);
}

/** Number of calendar slots that cover ``hours`` at this interval. */
export function slotsForHours(hours: number, interval: string): number {
  const per = interval === 'hour' ? 1 : interval === 'week' ? 168 : 24;
  return Math.max(1, Math.ceil(Math.max(1, hours) / per));
}

/**
 * Earliest slot from which the VM fits on one host for ``needSlots``
 * consecutive slots, and the hosts that fit throughout; null if none.
 */
export function earliestFit(
  rows: HostRow[], req: VmRequest, needSlots: number,
): { slotIndex: number; hosts: string[] } | null {
  const n = rows[0]?.slots.length ?? 0;
  for (let i = 0; i + needSlots <= n; i++) {
    const hosts = rows
      .filter((r) => inSite(r, req))
      .filter((r) => {
        for (let k = i; k < i + needSlots; k++) if (!r.slots[k] || !hostFits(r.slots[k], req)) return false;
        return true;
      })
      .map((r) => r.name);
    if (hosts.length > 0) return { slotIndex: i, hosts };
  }
  return null;
}

/** "tacc-w3, star-w2 and 3 more" */
export function hostListText(hosts: string[], limit = 4): string {
  const shown = hosts.slice(0, limit).map(shortHost);
  return hosts.length > limit ? `${shown.join(', ')} and ${hosts.length - limit} more` : shown.join(', ');
}
