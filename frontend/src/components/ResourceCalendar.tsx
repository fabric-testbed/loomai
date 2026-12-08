'use client';
import InAppSelect from './InAppSelect';
import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import * as api from '../api/client';
import type { SiteInfo, CalendarData, CalendarSiteSlot, CalendarHostSlot, CalendarTimeSlot } from '../types/fabric';
import { confirmDialog } from './AppDialogProvider';
import type { SliceData, SliceSummary } from '../types/fabric';
import '../styles/resource-calendar.css';
import {
  BASE_RESOURCES, COMPONENT_FAMILIES, amount, compactCount, componentFamily, componentModels, familyLabel,
  freeHostsText, hostRows, resourceLabel, shortHost, siteRows, summarizeSlot, summaryText,
  earliestFit, fittingHosts, hasRequirement, hostFits, hostListText, slotsForHours,
} from '../utils/calendarAvailability';
import type { ResourceKey, VmRequest } from '../utils/calendarAvailability';

const COMPONENT_TYPES = ['GPU', 'FPGA', 'SmartNIC', 'Storage'] as const;
const INTERVAL_OPTIONS: { value: 'hour' | 'day' | 'week'; label: string }[] = [
  { value: 'hour', label: 'Hour' },
  { value: 'day', label: 'Day' },
  { value: 'week', label: 'Week' },
];

interface ResourceCalendarProps {
  sites: SiteInfo[];
  slices?: SliceSummary[];
  /** Called after a draft is reserved (submitted with a future start). */
  onSlicesChanged?: () => void;
}

const NO_REQUEST: VmRequest = { cores: 0, ram: 0, disk: 0, component: '', count: 1, site: '' };

const FAILED_STATES = new Set(['StableError', 'Dead', 'Closing', 'ModifyError']);

/** Why a submit with a future start did not produce a reservation; '' if it did. */
export function reservationFailure(result: Partial<SliceData> | null | undefined): string {
  if (!result) return 'no response';
  const errors = (result.error_messages || []).map(e => e.message).filter(Boolean);
  if (result.state && FAILED_STATES.has(result.state)) {
    return errors[0] || `the slice is ${result.state}`;
  }
  return errors[0] || '';
}

function numberOrZero(v: string): number {
  const n = Number(v);
  return v && Number.isFinite(n) && n > 0 ? n : 0;
}

function formatSlotLabel(iso: string, interval: string): string {
  const d = new Date(iso);
  if (interval === 'hour') {
    return d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  }
  if (interval === 'week') {
    return 'Wk ' + d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  }
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

function formatDateTime(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

/** Check if a slot has any capacity for a given component family */
function hasComponentType(slot: CalendarSiteSlot | CalendarHostSlot, componentType: string): boolean {
  return amount(slot, `family:${componentType}`).total > 0;
}

/** Check if a slot has capacity for a specific model key */
function hasModel(slot: CalendarSiteSlot | CalendarHostSlot, modelKey: string): boolean {
  return amount(slot, modelKey).total > 0;
}

/** Check if a row passes all active filters (any slot in the row must pass) */
function passesFilters(
  rowSlots: (CalendarSiteSlot | CalendarHostSlot)[],
  ft: { types: Set<string>; model: string; cores: number | ''; ram: number | ''; disk: number | '' },
): boolean {
  // Component filter: at least one slot must have the component
  if (ft.model) {
    if (!rowSlots.some(s => hasModel(s, ft.model))) return false;
  } else if (ft.types.size > 0) {
    // Must have ALL selected types (intersection — row must have each selected type in at least one slot)
    for (const t of ft.types) {
      if (!rowSlots.some(s => hasComponentType(s, t))) return false;
    }
  }
  // Resource filters: at least one slot must meet minimums
  if (ft.cores || ft.ram || ft.disk) {
    const meetsResource = rowSlots.some(s => {
      if (ft.cores && s.cores_available < ft.cores) return false;
      if (ft.ram && s.ram_available < ft.ram) return false;
      if (ft.disk && s.disk_available < ft.disk) return false;
      return true;
    });
    if (!meetsResource) return false;
  }
  return true;
}

/** Component lines for tooltips: every model with capacity, free/total. */
function componentTooltip(slot: CalendarSiteSlot | CalendarHostSlot): string {
  const parts = Object.entries(slot.components || {})
    .filter(([, v]) => v && v.capacity > 0)
    .sort(([a], [b]) => COMPONENT_FAMILIES.indexOf(componentFamily(a)) - COMPONENT_FAMILIES.indexOf(componentFamily(b)) || a.localeCompare(b))
    .map(([k, v]) => `${resourceLabel(k)}: ${v.available}/${v.capacity} free`);
  return parts.length > 0 ? '\n' + parts.join('\n') : '';
}

/**
 * Heat level for a cell (CSS classes rc-heat-*): FABRIC blues by the share
 * that is free, deeper = more free; "full" when nothing is free, "none" where
 * the resource does not exist.
 */
type HeatLevel = 'none' | 'full' | '1' | '2' | '3' | '4';
function heatLevel(free: number, total: number): HeatLevel {
  if (total <= 0) return 'none';
  if (free <= 0) return 'full';
  const share = free / total;
  if (share >= 0.75) return '4';
  if (share >= 0.5) return '3';
  if (share >= 0.25) return '2';
  return '1';
}

export default function ResourceCalendar({ sites: _sites, slices = [], onSlicesChanged }: ResourceCalendarProps) {
  const [calendarData, setCalendarData] = useState<CalendarData | null>(null);
  const [calLoading, setCalLoading] = useState(false);
  const [calError, setCalError] = useState('');
  const [calDays, setCalDays] = useState(14);
  const [calInterval, setCalInterval] = useState<'hour' | 'day' | 'week'>('day');
  const [showMode, setShowMode] = useState<'sites' | 'hosts'>('sites');
  const [collapsedSites, setCollapsedSites] = useState<Set<string>>(new Set());

  // Heatmap filters
  const [filterTypes, setFilterTypes] = useState<Set<string>>(new Set());  // multi-select component types
  const [filterModel, setFilterModel] = useState('');      // specific model key: '' | 'GPU-RTX6000' | ...
  const [filterCores, setFilterCores] = useState<number | ''>('');
  const [filterRam, setFilterRam] = useState<number | ''>('');
  const [filterDisk, setFilterDisk] = useState<number | ''>('');
  const [filterOpen, setFilterOpen] = useState(false);
  // What the heatmap shows: cores, ram, disk, "family:GPU" or a component model key
  const [resource, setResource] = useState<ResourceKey>('cores');
  // Time slot the availability summary describes (index into calendar slots)
  const [summarySlot, setSummarySlot] = useState(0);
  const [summaryOpen, setSummaryOpen] = useState(true);
  const [copied, setCopied] = useState(false);

  // Finder: where and when one VM fits on a single host (from the calendar data)
  const [finderOpen, setFinderOpen] = useState(false);
  const [req, setReq] = useState<VmRequest>(NO_REQUEST);
  const [fHours, setFHours] = useState(24);

  // Tooltip
  const [tooltip, setTooltip] = useState<{ x: number; y: number; text: string } | null>(null);

  // Reserve a future start for a draft (FABRIC advance reservation)
  const [reserveOpen, setReserveOpen] = useState(false);
  const [rDraft, setRDraft] = useState('');
  const [rHours, setRHours] = useState(24);
  const [rDays, setRDays] = useState(14);
  const [rLoading, setRLoading] = useState(false);
  // Windows found, tied to the inputs they were searched for
  const [rResult, setRResult] = useState<{ key: string; windows: Array<{ start: string; end?: string }> } | null>(null);
  const searchSeq = useRef(0);
  const [rMessage, setRMessage] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null);
  // Reservations made with the earlier LoomAI-side scheduler (shown only to cancel)
  const [reservations, setReservations] = useState<api.Reservation[]>([]);

  // Fetch calendar data — always fetch 'all' so we can recompute site totals from hosts
  const loadCalendar = useCallback(async () => {
    setCalLoading(true);
    setCalError('');
    try {
      const data = await api.getScheduleCalendar({
        days: calDays,
        interval: calInterval,
        show: 'all',
      });
      setCalendarData(data);
    } catch (err: unknown) {
      setCalError(err instanceof Error ? err.message : 'Failed to load calendar');
    } finally {
      setCalLoading(false);
    }
  }, [calDays, calInterval]);

  useEffect(() => { loadCalendar(); }, [loadCalendar]);

  // Load reservations
  const loadReservations = useCallback(async () => {
    try {
      const data = await api.listReservations();
      setReservations(data);
    } catch { /* ignore */ }
  }, []);

  useEffect(() => { loadReservations(); }, [loadReservations]);

  const handleCancelReservation = useCallback(async (id: string) => {
    try {
      await api.deleteReservation(id);
      await loadReservations();
    } catch { /* ignore */ }
  }, [loadReservations]);

  const drafts = useMemo(() => slices.filter(s => s.state === 'Draft' && !s.read_only), [slices]);
  const draftName = drafts.find(d => d.id === rDraft)?.name || '';

  // Results apply only to the draft, duration and range they were searched
  // for: a response for earlier inputs is dropped, never offered for others.
  const searchKey = `${rDraft}|${rHours}|${rDays}`;
  const rWindows = rResult && rResult.key === searchKey ? rResult.windows : null;

  const findWindows = useCallback(async () => {
    if (!rDraft) return;
    const seq = ++searchSeq.current;
    const key = `${rDraft}|${rHours}|${rDays}`;
    setRLoading(true);
    setRMessage(null);
    setRResult(null);
    try {
      const result = await api.checkSliceAvailability(rDraft, { duration_hours: rHours, days: rDays, max_results: 5 });
      if (seq === searchSeq.current) setRResult({ key, windows: result.slots || [] });
    } catch (err: unknown) {
      if (seq === searchSeq.current) {
        setRMessage({ kind: 'error', text: err instanceof Error ? err.message : 'Could not search for times' });
      }
    } finally {
      if (seq === searchSeq.current) setRLoading(false);
    }
  }, [rDraft, rHours, rDays]);

  const reserve = useCallback(async (start: string) => {
    const end = new Date(new Date(start).getTime() + rHours * 3600000).toISOString();
    const ok = await confirmDialog(
      `Reserve "${draftName}" from ${formatDateTime(start)} to ${formatDateTime(end)}? `
      + 'FABRIC holds the resources now and starts the slice at that time. The draft becomes a FABRIC slice.',
      { title: 'Reserve a future start', confirmLabel: 'Reserve' },
    );
    if (!ok) return;
    searchSeq.current++; // a search still running must not repopulate the list
    setRLoading(true);
    setRMessage(null);
    try {
      const result = await api.submitSlice(rDraft, { lease_start: start, lease_hours: rHours });
      // Submit can return a slice FABRIC already failed (the backend returns
      // what it has once a slice id exists): never call that reserved.
      const failure = reservationFailure(result);
      if (failure) {
        setRMessage({ kind: 'error', text: `FABRIC did not reserve "${draftName}": ${failure}` });
      } else {
        setRMessage({ kind: 'ok', text: `Reserved. "${draftName}" starts ${formatDateTime(start)} and runs until ${formatDateTime(end)}.` });
        setRDraft('');
        setRResult(null);
      }
      onSlicesChanged?.();
    } catch (err: unknown) {
      setRMessage({ kind: 'error', text: err instanceof Error ? err.message : 'Reservation failed' });
    } finally {
      setRLoading(false);
    }
  }, [rDraft, rHours, draftName, onSlicesChanged]);

  // Build a per-row, per-slot matrix from calendar data (supports both sites and hosts)
  type RowSlot = CalendarSiteSlot | CalendarHostSlot;
  interface RowGroup {
    site: string;        // site name (grouping key)
    rows: { name: string; slots: RowSlot[] }[];
    isGroup: boolean;    // true when showMode === 'hosts' (collapsible)
  }
  const hasAnyFilter = !!(filterTypes.size || filterModel || filterCores || filterRam || filterDisk);
  const ft = { types: filterTypes, model: filterModel, cores: filterCores, ram: filterRam, disk: filterDisk };

  const { groups, slots, totalRows } = useMemo(() => {
    const empty = { groups: [] as RowGroup[], slots: [] as CalendarTimeSlot[], totalRows: 0 };
    if (!calendarData || !calendarData.data.length) return empty;

    const slots = calendarData.data;
    // Showing a component: list only the hosts/sites that have it at all
    const isBase = BASE_RESOURCES.some(r => r.key === resource);
    const hasResource = (r: { slots: RowSlot[] }) => isBase || r.slots.some(sl => amount(sl, resource).total > 0);
    if (showMode === 'hosts') {
      // Group hosts by site prefix
      const siteMap = new Map<string, { name: string; slots: RowSlot[] }[]>();
      for (const h of hostRows(calendarData)) {
        if (!siteMap.has(h.site)) siteMap.set(h.site, []);
        siteMap.get(h.site)!.push({ name: h.name, slots: h.slots });
      }
      const groups: RowGroup[] = Array.from(siteMap.entries())
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([site, rows]) => ({ site, rows, isGroup: true }));

      // Apply filters
      for (const g of groups) {
        g.rows = g.rows.filter(r => hasResource(r) && (!hasAnyFilter || passesFilters(r.slots, ft)));
      }
      const filtered = groups.filter(g => g.rows.length > 0);
      const totalRows = filtered.reduce((sum, g) => sum + g.rows.length + 1, 0); // +1 for header
      return { groups: filtered, slots, totalRows };
    } else {
      // Site mode — site totals are recomputed from host data when available
      const rows = siteRows(calendarData);
      const filtered = rows.filter(r => hasResource(r) && (!hasAnyFilter || passesFilters(r.slots, ft)));
      const groups: RowGroup[] = [{ site: '', rows: filtered, isGroup: false }];
      return { groups, slots, totalRows: filtered.length };
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [calendarData, showMode, resource, hasAnyFilter, filterTypes, ft.model, ft.cores, ft.ram, ft.disk]);

  const interval = calendarData?.interval || calInterval;
  const numSlots = slots.length;

  // Component models present in the data (new hardware appears automatically)
  const models = useMemo(() => componentModels(calendarData), [calendarData]);
  const modelsByFamily = useMemo(() => {
    const m = new Map<string, string[]>();
    for (const k of models) {
      const f = componentFamily(k);
      if (!m.has(f)) m.set(f, []);
      m.get(f)!.push(k);
    }
    return m;
  }, [models]);

  // Per-host availability for the selected time slot: a VM is placed on one host
  const hosts = useMemo(() => hostRows(calendarData), [calendarData]);
  const slotIndex = Math.min(summarySlot, Math.max(0, numSlots - 1));
  const summary = useMemo(
    () => summarizeSlot(hosts, slotIndex, models).filter(r => r.total > 0),
    [hosts, slotIndex, models],
  );
  const slotLabel = slots[slotIndex] ? formatSlotLabel(slots[slotIndex].start, interval) : '';
  const copySummary = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(summaryText(summary, slotLabel));
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch { /* clipboard unavailable */ }
  }, [summary, slotLabel]);

  // Finder results, per host
  const finderActive = finderOpen && hasRequirement(req);
  const needSlots = slotsForHours(fHours, interval);
  const fitNow = useMemo(() => (finderActive ? fittingHosts(hosts, 0, req) : []), [finderActive, hosts, req]);
  const earliest = useMemo(
    () => (finderActive ? earliestFit(hosts, req, needSlots) : null),
    [finderActive, hosts, req, needSlots],
  );
  const hostSites = useMemo(() => Array.from(new Set(hosts.map(h => h.site))).sort(), [hosts]);
  const showFitInGrid = () => {
    setShowMode('hosts');
    setResource(req.component || (req.cores ? 'cores' : req.ram ? 'ram' : 'disk'));
    if (earliest) setSummarySlot(earliest.slotIndex);
  };

  if (calError && !calendarData) {
    return (
      <div className="rc-container">
        <div className="rc-empty">{calError} <button onClick={loadCalendar} style={{ marginLeft: 8 }}>Retry</button></div>
      </div>
    );
  }

  return (
    <div className="rc-container">
      {/* Find a host for one VM (computed from the calendar's host data) */}
      <div className="rc-finder-toggle" onClick={() => setFinderOpen(o => !o)} data-testid="rc-finder-toggle">
        <span className={`rc-chevron ${finderOpen ? 'open' : ''}`}>{'\u25B6'}</span>
        Find a host for a VM
      </div>
      {finderOpen && (
        <div className="rc-finder" data-testid="rc-finder">
          <div className="rc-finder-form">
            <div className="rc-finder-field">
              <label>Cores</label>
              <input type="number" min={1} value={req.cores || ''} placeholder="Any" data-testid="rc-finder-cores"
                onChange={e => setReq(r => ({ ...r, cores: numberOrZero(e.target.value) }))} />
            </div>
            <div className="rc-finder-field">
              <label>RAM (GB)</label>
              <input type="number" min={1} value={req.ram || ''} placeholder="Any"
                onChange={e => setReq(r => ({ ...r, ram: numberOrZero(e.target.value) }))} />
            </div>
            <div className="rc-finder-field">
              <label>Disk (GB)</label>
              <input type="number" min={1} value={req.disk || ''} placeholder="Any"
                onChange={e => setReq(r => ({ ...r, disk: numberOrZero(e.target.value) }))} />
            </div>
            <div className="rc-finder-field">
              <label>Component</label>
              <InAppSelect value={req.component} onChange={e => setReq(r => ({ ...r, component: e.target.value }))} style={{ width: 170 }}>
                <option value="">None</option>
                {Array.from(modelsByFamily.entries()).map(([family, keys]) => (
                  <optgroup key={family} label={familyLabel(family)}>
                    {keys.length > 1 && <option value={`family:${family}`}>{resourceLabel(`family:${family}`)}</option>}
                    {keys.map(k => <option key={k} value={k}>{resourceLabel(k)}</option>)}
                  </optgroup>
                ))}
              </InAppSelect>
            </div>
            {req.component && (
              <div className="rc-finder-field">
                <label>How many</label>
                <input type="number" min={1} value={req.count}
                  onChange={e => setReq(r => ({ ...r, count: Math.max(1, numberOrZero(e.target.value) || 1) }))} />
              </div>
            )}
            <div className="rc-finder-field">
              <label>Site</label>
              <InAppSelect value={req.site} onChange={e => setReq(r => ({ ...r, site: e.target.value }))}>
                <option value="">Any</option>
                {hostSites.map(s => <option key={s} value={s}>{s}</option>)}
              </InAppSelect>
            </div>
            <div className="rc-finder-field">
              <label>For (hours)</label>
              <input type="number" min={1} value={fHours} onChange={e => setFHours(Math.max(1, numberOrZero(e.target.value) || 1))} />
            </div>
            {hasRequirement(req) && (
              <button className="rc-finder-btn rc-finder-btn-secondary" onClick={() => setReq(NO_REQUEST)}>Clear</button>
            )}
          </div>
          {!hasRequirement(req) ? (
            <div className="rc-summary-note">
              Enter what one VM needs. The answer is checked per host, because a VM runs on a single host.
            </div>
          ) : (
            <div className="rc-finder-results" data-testid="rc-finder-results">
              <div className="rc-fit-line" data-testid="rc-fit-now">
                <span className={`rc-available-badge ${fitNow.length ? '' : 'unavailable'}`}>Now</span>
                {fitNow.length
                  ? `Fits on ${fitNow.length} host${fitNow.length === 1 ? '' : 's'}: ${hostListText(fitNow)}`
                  : 'No host has all of this free now.'}
              </div>
              <div className="rc-fit-line" data-testid="rc-fit-earliest">
                <span className={`rc-available-badge ${earliest ? 'soon' : 'unavailable'}`}>Earliest</span>
                {earliest
                  ? `${earliest.slotIndex === 0 ? 'Now' : formatSlotLabel(slots[earliest.slotIndex].start, interval)}, for ${fHours} h, on ${hostListText(earliest.hosts)}`
                  : `No host has it free for ${fHours} hours in the next ${calDays} days. Try a longer range, a smaller VM or another site.`}
              </div>
              <div className="rc-fit-actions">
                <button className="rc-finder-btn" onClick={showFitInGrid} data-testid="rc-fit-show">Show in grid</button>
                <span className="rc-summary-note">
                  Hosts that fit are outlined in the grid. For a slice with several VMs, use
                  &ldquo;Reserve a future start&rdquo; with your draft: FABRIC checks the whole slice.
                </span>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Reserve a future start for a draft (FABRIC advance reservation) */}
      <div className="rc-finder-toggle" onClick={() => setReserveOpen(o => !o)} data-testid="rc-reserve-toggle">
        <span className={`rc-chevron ${reserveOpen ? 'open' : ''}`}>{'\u25B6'}</span>
        Reserve a future start
      </div>
      {reserveOpen && (
        <div className="rc-finder" data-testid="rc-reserve">
          {drafts.length === 0 ? (
            <div className="rc-summary-note">
              You have no drafts. Design a slice in the editor first; FABRIC can then reserve it for a later start.
            </div>
          ) : (
            <div className="rc-finder-form">
              <div className="rc-finder-field">
                <label>Draft</label>
                <InAppSelect value={rDraft} onChange={e => { setRDraft(e.target.value); setRResult(null); }} style={{ width: 180 }} data-testid="rc-reserve-draft">
                  <option value="">Select a draft</option>
                  {drafts.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
                </InAppSelect>
              </div>
              <div className="rc-finder-field">
                <label>For (hours)</label>
                <input type="number" min={1} max={720} value={rHours} data-testid="rc-reserve-hours"
                  onChange={e => { setRHours(Math.max(1, numberOrZero(e.target.value) || 1)); setRResult(null); }} />
              </div>
              <div className="rc-finder-field">
                <label>Search the next</label>
                <InAppSelect value={rDays} onChange={e => { setRDays(Number(e.target.value)); setRResult(null); }}>
                  <option value={7}>7 days</option>
                  <option value={14}>14 days</option>
                  <option value={30}>30 days</option>
                </InAppSelect>
              </div>
              <button className="rc-finder-btn" onClick={findWindows} disabled={!rDraft || rLoading} data-testid="rc-reserve-find">
                {rLoading ? 'Searching...' : 'Find times'}
              </button>
            </div>
          )}
          {rWindows && (rWindows.length === 0 ? (
            <div className="rc-summary-note" data-testid="rc-reserve-none">
              The whole slice does not fit for {rHours} hours in the next {rDays} days. Try a shorter time, a longer search or fewer resources.
            </div>
          ) : (
            <div className="rc-window-list">
              {rWindows.map(w => {
                const startsNow = new Date(w.start).getTime() - Date.now() < 5 * 60000;
                const end = new Date(new Date(w.start).getTime() + rHours * 3600000).toISOString();
                return (
                  <div key={w.start} className="rc-window" data-testid="rc-window">
                    <span className="rc-window-time">
                      {startsNow ? 'Now' : formatDateTime(w.start)} {'\u2192'} {formatDateTime(end)}
                    </span>
                    {startsNow ? (
                      <span className="rc-summary-note">Fits now: submit it from the toolbar.</span>
                    ) : (
                      <button className="rc-finder-btn" onClick={() => reserve(w.start)} disabled={rLoading} data-testid="rc-window-reserve">
                        Reserve
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          ))}
          {rMessage && (
            <div className={`rc-reserve-message ${rMessage.kind}`} data-testid="rc-reserve-message">{rMessage.text}</div>
          )}
          <div className="rc-summary-note">
            FABRIC holds the resources and starts the slice at the chosen time, even if LoomAI is not running.
            Times are in your time zone.
          </div>
          {reservations.length > 0 && (
            <div className="rc-finder-results" style={{ marginTop: 8 }}>
              <h4>Scheduled earlier</h4>
              <div className="rc-summary-note" style={{ marginBottom: 4 }}>
                These use the previous scheduler, which submits only while your LoomAI server is running.
                Cancel them and reserve again above.
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                {reservations.map(r => (
                  <div key={r.id} className="rc-alternative-card" style={{ flexDirection: 'row', alignItems: 'center', gap: 10 }}>
                    <span style={{ fontWeight: 600 }}>{r.slice_name}</span>
                    <span className="rc-summary-note">{formatDateTime(r.scheduled_time)}</span>
                    <span className={`rc-available-badge ${r.status === 'pending' ? 'soon' : r.status === 'active' ? '' : 'unavailable'}`}>
                      {r.status}
                    </span>
                    {r.error && <span style={{ color: 'var(--fabric-danger)', fontSize: 10 }}>{r.error}</span>}
                    {r.status === 'pending' && (
                      <button className="rc-finder-btn rc-finder-btn-secondary" onClick={() => handleCancelReservation(r.id)}>Cancel</button>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Per-host availability for one time slot */}
      <div className="rc-finder-toggle" onClick={() => setSummaryOpen(o => !o)} data-testid="rc-summary-toggle">
        <span className={`rc-chevron ${summaryOpen ? 'open' : ''}`}>{'\u25B6'}</span>
        Availability per host{slotLabel ? ` \u2014 ${slotLabel}` : ''}
      </div>
      {summaryOpen && calendarData && (
        <div className="rc-summary" data-testid="rc-summary">
          {summary.length === 0 ? (
            <div className="rc-summary-note">
              {hosts.length === 0 ? 'No host data in this calendar.' : 'Nothing has capacity in this period.'}
            </div>
          ) : (
            <>
              <div className="rc-summary-head">
                <span className="rc-summary-note">
                  A VM is placed on one host, so the largest amount one VM can get is the
                  &ldquo;most on one host&rdquo; column. Click a date in the grid to change the period,
                  or a row to show that resource in the grid.
                </span>
                <button className="rc-finder-btn" onClick={copySummary} data-testid="rc-summary-copy" title="Copy this summary as text, to paste into an email or chat">
                  {copied ? 'Copied' : 'Copy'}
                </button>
              </div>
              <table className="rc-summary-table">
                <thead>
                  <tr>
                    <th>Resource</th>
                    <th>Free / total</th>
                    <th>Most on one host</th>
                    <th>Hosts with it free</th>
                  </tr>
                </thead>
                <tbody>
                  {summary.map(r => {
                    const unit = BASE_RESOURCES.find(b => b.key === r.key)?.unit;
                    const u = unit && unit !== 'cores' ? ` ${unit}` : '';
                    return (
                      <tr
                        key={r.key}
                        className={`${r.key === resource ? 'rc-summary-active' : ''} ${r.free === 0 ? 'rc-summary-none' : ''}`}
                        onClick={() => { setResource(r.key); setShowMode('hosts'); }}
                        title={r.hosts.filter(h => h.free > 0).map(h => `${shortHost(h.host)}: ${h.free}/${h.total}`).join('\n') || 'None free'}
                        data-testid="rc-summary-row"
                        data-resource={r.key}
                      >
                        <td>
                          <span className="rc-summary-family">{r.family}</span> {r.label}
                        </td>
                        <td>{compactCount(r.free)} / {compactCount(r.total)}{u}</td>
                        <td>{compactCount(r.maxOnHost)}{u}</td>
                        <td className="rc-summary-hosts">{freeHostsText(r, unit ? 5 : 8)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </>
          )}
        </div>
      )}

      {/* Toolbar */}
      <div className="rc-toolbar">
        <button onClick={loadCalendar} disabled={calLoading}>
          {calLoading ? 'Loading...' : '\u21BB Refresh'}
        </button>
        <div className="rc-toggle-group">
          <button className={`rc-toggle-btn ${showMode === 'sites' ? 'active' : ''}`} onClick={() => setShowMode('sites')}>Sites</button>
          <button className={`rc-toggle-btn ${showMode === 'hosts' ? 'active' : ''}`} onClick={() => setShowMode('hosts')}>Hosts</button>
        </div>
        <label className="rc-show-label" title="Resource the grid shows: free amount in each cell, colored by how much is in use">
          Show
          <InAppSelect value={resource} onChange={e => setResource(e.target.value)} style={{ fontSize: 11, padding: '2px 4px' }} data-testid="rc-resource-select">
            {BASE_RESOURCES.map(r => <option key={r.key} value={r.key}>{r.label}</option>)}
            {Array.from(modelsByFamily.entries()).map(([family, keys]) => (
              <optgroup key={family} label={familyLabel(family)}>
                {keys.length > 1 && <option value={`family:${family}`}>{resourceLabel(`family:${family}`)}</option>}
                {keys.map(k => <option key={k} value={k}>{resourceLabel(k)}</option>)}
              </optgroup>
            ))}
          </InAppSelect>
        </label>
        <InAppSelect
          value={calInterval}
          onChange={e => setCalInterval(e.target.value as 'hour' | 'day' | 'week')}
          style={{ fontSize: 11, padding: '2px 4px' }}
        >
          {INTERVAL_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
        </InAppSelect>
        <InAppSelect
          value={calDays}
          onChange={e => setCalDays(Number(e.target.value))}
          style={{ fontSize: 11, padding: '2px 4px' }}
        >
          <option value={7}>7 days</option>
          <option value={14}>14 days</option>
          <option value={30}>30 days</option>
        </InAppSelect>
        <button
          className={`rc-filter-toggle-btn ${filterOpen ? 'active' : ''} ${hasAnyFilter ? 'has-filter' : ''}`}
          onClick={() => setFilterOpen(o => !o)}
        >
          {'\u2699'} Filters{hasAnyFilter ? ` (${[filterTypes.size || filterModel ? 1 : 0, filterCores ? 1 : 0, filterRam ? 1 : 0, filterDisk ? 1 : 0].reduce((a, b) => a + b, 0)})` : ''}
        </button>
        {hasAnyFilter && (
          <button
            className="rc-filter-clear-btn"
            onClick={() => { setFilterTypes(new Set()); setFilterModel(''); setFilterCores(''); setFilterRam(''); setFilterDisk(''); }}
            title="Clear all filters"
          >
            {'\u2715'}
          </button>
        )}
        {calLoading && <span className="rc-loading">Loading calendar...</span>}
        {calError && <span className="rc-loading" style={{ color: 'var(--fabric-danger)' }}>{calError}</span>}
        <span className="rc-loading">{numSlots > 0 ? `${numSlots} ${interval} slots` : ''}</span>
      </div>

      {/* Filter bar */}
      {filterOpen && (
        <div className="rc-filter-bar">
          <div className="rc-finder-field">
            <label>Component Types</label>
            <div className="rc-checkbox-group">
              {COMPONENT_TYPES.map(t => (
                <label key={t} className="rc-checkbox-label">
                  <input
                    type="checkbox"
                    checked={filterTypes.has(t)}
                    onChange={e => {
                      const next = new Set(filterTypes);
                      if (e.target.checked) next.add(t); else next.delete(t);
                      setFilterTypes(next);
                      setFilterModel('');
                    }}
                  />
                  {t}
                </label>
              ))}
            </div>
          </div>
          <div className="rc-finder-field">
            <label>Model</label>
            <InAppSelect value={filterModel} onChange={e => setFilterModel(e.target.value)} style={{ width: 160 }}>
              <option value="">Any</option>
              {Array.from(modelsByFamily.entries())
                .filter(([family]) => filterTypes.size === 0 || filterTypes.has(family))
                .map(([family, keys]) => (
                  <optgroup key={family} label={familyLabel(family)}>
                    {keys.map(m => <option key={m} value={m}>{resourceLabel(m)}</option>)}
                  </optgroup>
                ))}
            </InAppSelect>
          </div>
          <div className="rc-finder-field">
            <label>Min Cores</label>
            <input type="number" min={1} value={filterCores} onChange={e => setFilterCores(e.target.value ? Number(e.target.value) : '')} placeholder="Any" />
          </div>
          <div className="rc-finder-field">
            <label>Min RAM (GB)</label>
            <input type="number" min={1} value={filterRam} onChange={e => setFilterRam(e.target.value ? Number(e.target.value) : '')} placeholder="Any" />
          </div>
          <div className="rc-finder-field">
            <label>Min Disk (GB)</label>
            <input type="number" min={1} value={filterDisk} onChange={e => setFilterDisk(e.target.value ? Number(e.target.value) : '')} placeholder="Any" />
          </div>
        </div>
      )}

      {/* Legend */}
      <div className="rc-legend">
        <span className="rc-legend-label">Numbers: {resourceLabel(resource)} free. Share free:</span>
        <span className="rc-legend-item"><span className="rc-legend-swatch rc-heat-4" />75%+</span>
        <span className="rc-legend-item"><span className="rc-legend-swatch rc-heat-3" />50-75%</span>
        <span className="rc-legend-item"><span className="rc-legend-swatch rc-heat-2" />25-50%</span>
        <span className="rc-legend-item"><span className="rc-legend-swatch rc-heat-1" />&lt;25%</span>
        <span className="rc-legend-item"><span className="rc-legend-swatch rc-heat-full" />None free</span>
        <span className="rc-legend-item"><span className="rc-legend-swatch rc-heat-none" />Not available here</span>
      </div>

      {/* Heatmap grid */}
      {!calendarData && calLoading ? (
        <div className="rc-empty">Loading resource calendar...</div>
      ) : totalRows === 0 && !calLoading ? (
        <div className="rc-empty">
          {hasAnyFilter
            ? `No ${showMode} match the active filters`
            : !BASE_RESOURCES.some(r => r.key === resource)
              ? `No ${showMode} have ${resourceLabel(resource)}`
              : 'No site data available'}
        </div>
      ) : (
        <div className="rc-timeline" style={{ overflowX: 'auto' }}>
          <div
            className="rc-timeline-grid"
            style={{
              gridTemplateColumns: `${showMode === 'hosts' ? '200px' : '140px'} repeat(${numSlots}, minmax(${interval === 'hour' ? '28px' : '48px'}, 1fr))`,
              gridTemplateRows: `auto repeat(${totalRows}, minmax(${showMode === 'hosts' ? '24px' : '28px'}, auto))`,
            }}
          >
            {/* Header row */}
            <div className="rc-corner" />
            {slots.map((slot, i) => (
              <div
                key={i}
                className={`rc-day-label rc-day-label-clickable ${i === slotIndex ? 'rc-day-selected' : ''}`}
                title={`${slot.start} \u2013 ${slot.end}\nClick to see per-host availability for this ${interval}`}
                onClick={() => { setSummarySlot(i); setSummaryOpen(true); }}
                data-testid="rc-slot-label"
              >
                {formatSlotLabel(slot.start, interval)}
              </div>
            ))}

            {/* Rows — iterate groups */}
            {groups.map((group) => {
              const isCollapsed = collapsedSites.has(group.site);
              const toggleCollapse = () => setCollapsedSites(prev => {
                const next = new Set(prev);
                if (next.has(group.site)) next.delete(group.site);
                else next.add(group.site);
                return next;
              });

              return (
                <React.Fragment key={group.site || '__sites'}>
                  {/* Site group header (only in host mode) */}
                  {group.isGroup && (
                    <>
                      <div className="rc-site-label rc-group-header" onClick={toggleCollapse} style={{ cursor: 'pointer' }}>
                        <span>
                          <span className={`rc-chevron ${isCollapsed ? '' : 'open'}`}>{'\u25B6'}</span>
                          {' '}{group.site}
                          <span className="rc-host-count">{group.rows.length}</span>
                        </span>
                      </div>
                      {/* Empty cells spanning the header row */}
                      {slots.map((_, si) => (
                        <div key={si} className="rc-day-cell rc-group-header-cell" onClick={toggleCollapse} style={{ cursor: 'pointer' }} />
                      ))}
                    </>
                  )}

                  {/* Data rows (hidden when collapsed) */}
                  {(!group.isGroup || !isCollapsed) && group.rows.map(({ name, slots: rowSlots }) => {
                    const first = rowSlots[0];

                    // Component badges for the label
                    const compBadges: string[] = [];
                    if (first) {
                      for (const type of COMPONENT_TYPES) {
                        if (hasComponentType(first, type)) compBadges.push(type);
                      }
                    }

                    const displayName = group.isGroup ? name.split('.')[0] : name;
                    const firstAmount = first ? amount(first, resource) : { free: 0, total: 0 };
                    const utilLabel = `${resourceLabel(resource)}: ${firstAmount.free}/${firstAmount.total} free now`;

                    return (
                      <React.Fragment key={name}>
                        <div className={`rc-site-label ${group.isGroup ? 'rc-host-label' : ''}`}>
                          <span className="rc-label-text">
                            {displayName}
                            {compBadges.length > 0 && (
                              <span className="rc-comp-badges">
                                {compBadges.map(b => (
                                  <span key={b} className={`rc-comp-badge rc-comp-${b.toLowerCase()}`} title={b}>{b[0]}</span>
                                ))}
                              </span>
                            )}
                          </span>
                          <div className="rc-util-bar">
                            <div
                              className={`rc-util-fill rc-heat-${heatLevel(firstAmount.free, firstAmount.total)}`}
                              style={{ width: `${firstAmount.total > 0 ? (firstAmount.free / firstAmount.total) * 100 : 0}%` }}
                              title={utilLabel}
                            />
                          </div>
                        </div>

                        {rowSlots.map((slotData, si) => {
                          const { free, total } = amount(slotData, resource);
                          const hasData = total > 0;
                          const fits = finderActive && group.isGroup
                            && (!req.site || group.site === req.site.toUpperCase()) && hostFits(slotData, req);
                          const tipText = `${name} \u2014 ${formatSlotLabel(slots[si]?.start || '', interval)}\nCores: ${slotData.cores_available}/${slotData.cores_capacity} free\nRAM: ${slotData.ram_available}/${slotData.ram_capacity} GB free\nDisk: ${slotData.disk_available}/${slotData.disk_capacity} GB free${componentTooltip(slotData)}`;
                          return (
                            <div
                              key={si}
                              className={`rc-day-cell rc-heatmap-cell rc-heat-${heatLevel(free, total)} ${si === slotIndex ? 'rc-cell-selected' : ''} ${fits ? 'rc-cell-fit' : ''}`}
                              onClick={() => { setSummarySlot(si); setSummaryOpen(true); }}
                              onMouseEnter={e => setTooltip({ x: e.clientX, y: e.clientY, text: tipText })}
                              onMouseMove={e => setTooltip({ x: e.clientX, y: e.clientY, text: tipText })}
                              onMouseLeave={() => setTooltip(null)}
                            >
                              {hasData && <span className="rc-cell-count">{compactCount(free)}</span>}
                            </div>
                          );
                        })}
                      </React.Fragment>
                    );
                  })}
                </React.Fragment>
              );
            })}
          </div>
        </div>
      )}

      {/* Tooltip */}
      {tooltip && (
        <div className="rc-tooltip" style={{ left: tooltip.x + 12, top: tooltip.y - 10 }}>
          {tooltip.text}
        </div>
      )}
    </div>
  );
}
