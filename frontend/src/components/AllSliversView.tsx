'use client';
import React, { useState, useMemo, useCallback, useRef, useEffect } from 'react';
import type { SliceSummary, SliceData, SliceNode, SliceNetwork, RecipeSummary } from '../types/fabric';
import type { ContextMenuAction } from './CytoscapeGraph';
import * as api from '../api/client';
import Tooltip from './Tooltip';
import FailureExplanationCard from './FailureExplanationCard';
import { pickRootError } from '../utils/assistantHandoff';
import { getFacilityPortSlivers } from '../utils/fabricSlivers';
import { confirmDialog } from './AppDialogProvider';
import '../styles/sliver-view.css';
import '../styles/context-menu.css';

import { isExtNetworkType } from '../utils/extNetwork';
interface AllSliversViewProps {
  slices: SliceSummary[];
  dark: boolean;
  onSliceSelect: (id: string, data?: SliceData | null) => void;
  /** Delete by slice id (FABRIC UUID or draft-*), never by name. */
  onDeleteSlice: (id: string) => Promise<void>;
  onRefreshSlices: () => void;
  onArchiveSlice?: (name: string) => Promise<void>;
  onArchiveAllTerminal?: () => Promise<void>;
  onContextAction?: (action: ContextMenuAction) => void;
  nodeActivity?: Record<string, string>;
  recipes?: RecipeSummary[];
  selectedSliceId?: string;
  currentSliceData?: SliceData | null;
  refreshKey?: number;
  federatedSliceLinks?: Record<string, { id: string; name: string; state?: string }>;
  onFederatedSliceOpen?: (id: string) => void;
}

const TERMINAL_STATES = new Set(['Dead', 'Closing', 'StableError']);

/**
 * Row key for a slice: its id (FABRIC UUID or draft-*). Names can collide,
 * e.g. another project member's slice named like one of the user's own.
 * Every slice route resolves ids, so caching, selection, delete, archive and
 * fetches all use it.
 */
function rowKey(s: { id?: string; name: string }): string {
  return s.id || s.name;
}

/**
 * Slice argument for SSH (terminal) and build-log actions, which resolve by
 * name for the user's own slices; a project member's slice only by UUID.
 */
function sshTarget(s: { id?: string; name: string; read_only?: boolean }): string {
  return s.read_only ? rowKey(s) : s.name;
}

// --- Helpers ---

function stateClass(state: string): string {
  const s = state.toLowerCase();
  if (s === 'stableok') return 'stable-ok';
  if (s === 'stableerror') return 'stable-error';
  if (s === 'modifyok') return 'stable-ok';
  if (s === 'modifyerror') return 'stable-error';
  if (s.includes('active')) return 'active';
  if (s.includes('configuring')) return 'configuring';
  if (s.includes('nascent')) return 'nascent';
  if (s.includes('closing')) return 'closing';
  if (s.includes('dead')) return 'dead';
  if (s.includes('ticketed')) return 'ticketed';
  if (s.includes('allocat')) return 'allocating';
  if (s.includes('draft')) return 'nascent';
  return '';
}

function formatLeaseEnd(lease: string): string {
  if (!lease) return '';
  try {
    const d = new Date(lease);
    if (isNaN(d.getTime())) return lease;
    const now = new Date();
    const diffMs = d.getTime() - now.getTime();
    const diffH = Math.round(diffMs / 3600000);
    const dateStr = d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
    const timeStr = d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
    if (diffH < 0) return `${dateStr} ${timeStr} (expired)`;
    if (diffH < 24) return `${dateStr} ${timeStr} (${diffH}h)`;
    const diffD = Math.round(diffH / 24);
    return `${dateStr} ${timeStr} (${diffD}d)`;
  } catch {
    return lease;
  }
}

// --- Context menu state ---

interface MenuState {
  x: number;
  y: number;
  rows: Record<string, string>[];
  sliceNames?: string[];
  /** The row belongs to another project member's slice: open/SSH only. */
  readOnly?: boolean;
}

// --- Main component ---

export default React.memo(function AllSliversView({
  slices,
  dark,
  onSliceSelect,
  onDeleteSlice,
  onRefreshSlices,
  onArchiveSlice,
  onArchiveAllTerminal,
  onContextAction,
  nodeActivity,
  recipes,
  selectedSliceId,
  currentSliceData,
  refreshKey,
  federatedSliceLinks,
  onFederatedSliceOpen,
}: AllSliversViewProps) {
  // Expanded slices
  const [expandedSlices, setExpandedSlices] = useState<Set<string>>(new Set());
  // Lazy-fetched slice data cache
  const [sliceCache, setSliceCache] = useState<Map<string, SliceData>>(new Map());
  // Currently loading slices
  const [loadingSlices, setLoadingSlices] = useState<Set<string>>(new Set());
  // Multi-select: composite keys like "slice:name", "node:sliceName/nodeName", "net:sliceName/netName"
  const [selectedItems, setSelectedItems] = useState<Set<string>>(new Set());
  // Filter
  const [filterText, setFilterText] = useState('');
  // Hide terminal (Dead / Closing / StableError) slices by default — they
  // clutter the list and the user usually only cares about the live ones.
  const [hideTerminal, setHideTerminal] = useState<boolean>(() => {
    try {
      return localStorage.getItem('loomai.fabric.hideTerminalSlices') !== '0';
    } catch { return true; }
  });
  useEffect(() => {
    try { localStorage.setItem('loomai.fabric.hideTerminalSlices', hideTerminal ? '1' : '0'); } catch {}
  }, [hideTerminal]);

  // fabric.show_project_slices: also list other members' slices (read-only).
  // null until the setting is known, so the checkbox never shows a guess.
  const [showProjectSlices, setShowProjectSlices] = useState<boolean | null>(null);
  const [projectSlicesBusy, setProjectSlicesBusy] = useState(false);
  const [projectSlicesError, setProjectSlicesError] = useState('');
  useEffect(() => {
    let cancelled = false;
    Promise.resolve()
      .then(() => api.getSettings())
      .then((s) => { if (!cancelled) setShowProjectSlices(!!s?.fabric?.show_project_slices); })
      .catch(() => { /* leave the toggle disabled when settings cannot be read */ });
    return () => { cancelled = true; };
  }, []);
  const handleToggleProjectSlices = useCallback(async (show: boolean) => {
    setProjectSlicesBusy(true);
    setProjectSlicesError('');
    try {
      const saved = await api.setShowProjectSlices(show);
      setShowProjectSlices(!!saved?.fabric?.show_project_slices);
      onRefreshSlices();
    } catch (e: any) {
      setProjectSlicesError(e?.message || 'Could not change the setting');
      // The settings route can fail after it has written the file (applying
      // the update is a later step), so the saved value is unknown here:
      // read it back rather than assume the old one still holds.
      try {
        const current = await api.getSettings();
        const persisted = !!current?.fabric?.show_project_slices;
        setShowProjectSlices(persisted);
        if (persisted === show) onRefreshSlices();
      } catch {
        // Unknown state: disable the toggle instead of showing a guess.
        setShowProjectSlices(null);
      }
    } finally {
      setProjectSlicesBusy(false);
    }
  }, [onRefreshSlices]);
  // Sort state for slice rows
  const [sliceSort, setSliceSort] = useState<'name' | 'state' | 'lease_end' | 'nodes' | 'networks'>('name');
  const [sliceSortDir, setSliceSortDir] = useState<'asc' | 'desc'>('asc');
  // Sort state for sliver (child) rows — applies to all expanded slices uniformly
  const [sliverSort, setSliverSort] = useState<'name' | 'site' | 'host' | 'state' | 'resources' | 'ip'>('name');
  const [sliverSortDir, setSliverSortDir] = useState<'asc' | 'desc'>('asc');
  // Context menu
  const [menu, setMenu] = useState<MenuState | null>(null);
  // Busy deleting
  const [deleting, setDeleting] = useState(false);

  const cacheCurrentSliceData = useCallback((data: SliceData | null | undefined) => {
    if (!data?.name) return false;
    const key = rowKey(data);
    setSliceCache(prev => {
      const existing = prev.get(key);
      if (existing === data) return prev;
      try {
        if (existing && JSON.stringify(existing) === JSON.stringify(data)) return prev;
      } catch {}
      const next = new Map(prev);
      next.set(key, data);
      return next;
    });
    return true;
  }, []);

  useEffect(() => {
    cacheCurrentSliceData(currentSliceData);
  }, [currentSliceData, cacheCurrentSliceData]);

  // Close context menu on click-away or Escape
  useEffect(() => {
    if (!menu) return;
    const handleClick = () => setMenu(null);
    const handleKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setMenu(null); };
    document.addEventListener('click', handleClick);
    document.addEventListener('keydown', handleKey);
    return () => {
      document.removeEventListener('click', handleClick);
      document.removeEventListener('keydown', handleKey);
    };
  }, [menu]);

  // Toggle expand/collapse for a slice
  const toggleExpand = useCallback(async (name: string) => {
    setExpandedSlices(prev => {
      const next = new Set(prev);
      if (next.has(name)) {
        next.delete(name);
      } else {
        next.add(name);
      }
      return next;
    });
    // Fetch if not cached. If the selected slice is already loaded by the
    // parent view, reuse that current LoomAI model instead of pulling it again.
    if (!sliceCache.has(name) && !loadingSlices.has(name)) {
      if (currentSliceData && rowKey(currentSliceData) === name) {
        cacheCurrentSliceData(currentSliceData);
        return;
      }
      setLoadingSlices(prev => { const n = new Set(prev); n.add(name); return n; });
      try {
        const data = await api.getSlice(name);
        setSliceCache(prev => { const n = new Map(prev); n.set(name, data); return n; });
      } catch {
        // silently fail — row will show "Failed to load"
      } finally {
        setLoadingSlices(prev => { const n = new Set(prev); n.delete(name); return n; });
      }
    }
  }, [sliceCache, loadingSlices, currentSliceData, cacheCurrentSliceData]);

  // Refresh a single slice's cache
  const refreshSliceCache = useCallback(async (name: string, forceFetch = false) => {
    if (!forceFetch && currentSliceData && rowKey(currentSliceData) === name) {
      cacheCurrentSliceData(currentSliceData);
      return;
    }
    setLoadingSlices(prev => { const n = new Set(prev); n.add(name); return n; });
    try {
      const data = await api.getSlice(name);
      setSliceCache(prev => { const n = new Map(prev); n.set(name, data); return n; });
    } catch {
      // ignore
    } finally {
      setLoadingSlices(prev => { const n = new Set(prev); n.delete(name); return n; });
    }
  }, [currentSliceData, cacheCurrentSliceData]);

  // Auto-refresh expanded slices when their state changes (detected via slices prop)
  const prevSliceStatesRef = useRef<Record<string, string>>({});
  useEffect(() => {
    for (const s of slices) {
      const k = rowKey(s);
      const prev = prevSliceStatesRef.current[k];
      if (prev && prev !== s.state && expandedSlices.has(k) && sliceCache.has(k)) {
        refreshSliceCache(k);
      }
      prevSliceStatesRef.current[k] = s.state;
    }
  }, [slices, expandedSlices, sliceCache, refreshSliceCache]);

  // Re-fetch all expanded slices when an external refresh happens (manual button click)
  const prevRefreshKeyRef = useRef(refreshKey);
  useEffect(() => {
    if (refreshKey === prevRefreshKeyRef.current) return;
    prevRefreshKeyRef.current = refreshKey;
    for (const name of expandedSlices) {
      refreshSliceCache(name);
    }
  }, [refreshKey, expandedSlices, refreshSliceCache]);

  // --- Selection helpers ---

  const sliceKey = (name: string) => `slice:${name}`;
  const nodeKey = (sliceName: string, nodeName: string) => `node:${sliceName}/${nodeName}`;
  const netKey = (sliceName: string, netName: string) => `net:${sliceName}/${netName}`;
  const fpKey = (sliceName: string, fpName: string) => `fp:${sliceName}/${fpName}`;
  const pmKey = (sliceName: string, pmName: string) => `pm:${sliceName}/${pmName}`;

  const toggleItem = useCallback((key: string) => {
    setSelectedItems(prev => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, []);

  const clearSelection = useCallback(() => setSelectedItems(new Set()), []);

  // Count selected
  const selectedSliceNames = useMemo(() => {
    const names: string[] = [];
    for (const key of selectedItems) {
      if (key.startsWith('slice:')) names.push(key.slice(6));
    }
    return names;
  }, [selectedItems]);

  const selectedNodeKeys = useMemo(() => {
    const keys: Array<{ sliceName: string; nodeName: string }> = [];
    for (const key of selectedItems) {
      if (key.startsWith('node:')) {
        const rest = key.slice(5);
        const idx = rest.indexOf('/');
        if (idx >= 0) keys.push({ sliceName: rest.slice(0, idx), nodeName: rest.slice(idx + 1) });
      }
    }
    return keys;
  }, [selectedItems]);

  const selectedNetKeys = useMemo(() => {
    const keys: Array<{ sliceName: string; netName: string }> = [];
    for (const key of selectedItems) {
      if (key.startsWith('net:')) {
        const rest = key.slice(4);
        const idx = rest.indexOf('/');
        if (idx >= 0) keys.push({ sliceName: rest.slice(0, idx), netName: rest.slice(idx + 1) });
      }
    }
    return keys;
  }, [selectedItems]);

  const selectedFpKeys = useMemo(() => {
    const keys: Array<{ sliceName: string; fpName: string }> = [];
    for (const key of selectedItems) {
      if (key.startsWith('fp:')) {
        const rest = key.slice(3);
        const idx = rest.indexOf('/');
        if (idx >= 0) keys.push({ sliceName: rest.slice(0, idx), fpName: rest.slice(idx + 1) });
      }
    }
    return keys;
  }, [selectedItems]);

  const selectedPmKeys = useMemo(() => {
    const keys: Array<{ sliceName: string; pmName: string }> = [];
    for (const key of selectedItems) {
      if (key.startsWith('pm:')) {
        const rest = key.slice(3);
        const idx = rest.indexOf('/');
        if (idx >= 0) keys.push({ sliceName: rest.slice(0, idx), pmName: rest.slice(idx + 1) });
      }
    }
    return keys;
  }, [selectedItems]);

  const totalSelected = selectedItems.size;

  // --- Bulk delete ---

  const handleBulkDelete = useCallback(async () => {
    if (totalSelected === 0) return;
    const confirmMsg = `Delete ${selectedSliceNames.length} slice(s), ${selectedNodeKeys.length} node(s), ${selectedNetKeys.length} network(s), ${selectedFpKeys.length} facility port(s), and ${selectedPmKeys.length} port mirror(s)?`;
    if (!await confirmDialog(confirmMsg, {
      title: 'Delete Selected Resources',
      confirmLabel: 'Delete',
      tone: 'danger',
    })) return;
    setDeleting(true);
    try {
      // Delete whole slices (rows are keyed by id)
      for (const id of selectedSliceNames) {
        await onDeleteSlice(id);
        setSliceCache(prev => { const n = new Map(prev); n.delete(id); return n; });
      }
      // Delete individual nodes
      for (const { sliceName, nodeName } of selectedNodeKeys) {
        try {
          const data = await api.removeNode(sliceName, nodeName);
          setSliceCache(prev => { const n = new Map(prev); n.set(sliceName, data); return n; });
        } catch { /* ignore */ }
      }
      // Delete individual networks
      for (const { sliceName, netName } of selectedNetKeys) {
        try {
          const data = await api.removeNetwork(sliceName, netName);
          setSliceCache(prev => { const n = new Map(prev); n.set(sliceName, data); return n; });
        } catch { /* ignore */ }
      }
      // Delete facility ports
      for (const { sliceName, fpName } of selectedFpKeys) {
        try {
          const data = await api.removeFacilityPort(sliceName, fpName);
          setSliceCache(prev => { const n = new Map(prev); n.set(sliceName, data); return n; });
        } catch { /* ignore */ }
      }
      // Delete port mirrors
      for (const { sliceName, pmName } of selectedPmKeys) {
        try {
          const data = await api.removePortMirror(sliceName, pmName);
          setSliceCache(prev => { const n = new Map(prev); n.set(sliceName, data); return n; });
        } catch { /* ignore */ }
      }
      clearSelection();
      onRefreshSlices();
    } finally {
      setDeleting(false);
    }
  }, [totalSelected, selectedSliceNames, selectedNodeKeys, selectedNetKeys, selectedFpKeys, selectedPmKeys, onDeleteSlice, clearSelection, onRefreshSlices, slices]);

  // --- Filter + sort slices ---

  const lower = filterText.toLowerCase();

  const filteredSlices = useMemo(() => {
    const stateFiltered = hideTerminal
      ? slices.filter(s => !TERMINAL_STATES.has(s.state))
      : slices;
    if (!filterText) return stateFiltered;
    return stateFiltered.filter(s => {
      if (s.name.toLowerCase().includes(lower)) return true;
      if (s.state.toLowerCase().includes(lower)) return true;
      // Also check cached child data
      const cached = sliceCache.get(rowKey(s));
      if (cached) {
        for (const node of cached.nodes) {
          if (node.name.toLowerCase().includes(lower)) return true;
          if ((node.site || '').toLowerCase().includes(lower)) return true;
          if ((node.image || '').toLowerCase().includes(lower)) return true;
        }
        for (const net of cached.networks) {
          if (net.name.toLowerCase().includes(lower)) return true;
        }
        for (const fp of getFacilityPortSlivers(cached)) {
          if (fp.name.toLowerCase().includes(lower)) return true;
          if ((fp.site || '').toLowerCase().includes(lower)) return true;
          if (String(fp.vlan || '').toLowerCase().includes(lower)) return true;
        }
        for (const pm of cached.port_mirrors || []) {
          if (pm.name.toLowerCase().includes(lower)) return true;
          if ((pm.mirror_interface_name || '').toLowerCase().includes(lower)) return true;
          if ((pm.receive_interface_name || '').toLowerCase().includes(lower)) return true;
          if ((pm.mirror_direction || '').toLowerCase().includes(lower)) return true;
        }
      }
      return false;
    });
  }, [slices, filterText, lower, sliceCache, hideTerminal]);

  const sortedSlices = useMemo(() => {
    const sorted = [...filteredSlices];
    sorted.sort((a, b) => {
      let av: string | number = '';
      let bv: string | number = '';
      switch (sliceSort) {
        case 'name': av = a.name.toLowerCase(); bv = b.name.toLowerCase(); break;
        case 'state': av = a.state.toLowerCase(); bv = b.state.toLowerCase(); break;
        case 'lease_end': {
          const ca = sliceCache.get(rowKey(a));
          const cb = sliceCache.get(rowKey(b));
          av = ca?.lease_end || a.lease_end || '';
          bv = cb?.lease_end || b.lease_end || '';
          break;
        }
        case 'nodes': {
          av = sliceCache.get(rowKey(a))?.nodes.length ?? -1;
          bv = sliceCache.get(rowKey(b))?.nodes.length ?? -1;
          break;
        }
        case 'networks': {
          av = sliceCache.get(rowKey(a))?.networks.length ?? -1;
          bv = sliceCache.get(rowKey(b))?.networks.length ?? -1;
          break;
        }
      }
      if (typeof av === 'number' && typeof bv === 'number') {
        return sliceSortDir === 'asc' ? av - bv : bv - av;
      }
      if (av < bv) return sliceSortDir === 'asc' ? -1 : 1;
      if (av > bv) return sliceSortDir === 'asc' ? 1 : -1;
      return 0;
    });
    return sorted;
  }, [filteredSlices, sliceSort, sliceSortDir, sliceCache]);

  const handleSliceHeaderClick = (key: typeof sliceSort) => {
    if (sliceSort === key) setSliceSortDir(d => d === 'asc' ? 'desc' : 'asc');
    else { setSliceSort(key); setSliceSortDir('asc'); }
  };

  const handleSliverHeaderClick = (key: typeof sliverSort) => {
    if (sliverSort === key) setSliverSortDir(d => d === 'asc' ? 'desc' : 'asc');
    else { setSliverSort(key); setSliverSortDir('asc'); }
  };

  const sortArrow = (key: string, active: string, dir: 'asc' | 'desc') =>
    <span className={`sort-arrow ${active === key ? 'active' : ''}`}>
      {active === key ? (dir === 'asc' ? '\u25B2' : '\u25BC') : '\u25B4'}
    </span>;

  const sortNodes = useCallback((nodes: SliceNode[]): SliceNode[] => {
    const sorted = [...nodes];
    sorted.sort((a, b) => {
      let av: string | number = '';
      let bv: string | number = '';
      switch (sliverSort) {
        case 'name': av = a.name.toLowerCase(); bv = b.name.toLowerCase(); break;
        case 'site': av = (a.site || '').toLowerCase(); bv = (b.site || '').toLowerCase(); break;
        case 'host': av = (a.host || '').toLowerCase(); bv = (b.host || '').toLowerCase(); break;
        case 'state': av = (a.reservation_state || '').toLowerCase(); bv = (b.reservation_state || '').toLowerCase(); break;
        case 'resources': av = (a.cores ?? 0) * 1000 + (a.ram ?? 0) * 10 + (a.disk ?? 0); bv = (b.cores ?? 0) * 1000 + (b.ram ?? 0) * 10 + (b.disk ?? 0); break;
        case 'ip': av = a.management_ip || ''; bv = b.management_ip || ''; break;
      }
      if (typeof av === 'number' && typeof bv === 'number') return sliverSortDir === 'asc' ? av - bv : bv - av;
      if (av < bv) return sliverSortDir === 'asc' ? -1 : 1;
      if (av > bv) return sliverSortDir === 'asc' ? 1 : -1;
      return 0;
    });
    return sorted;
  }, [sliverSort, sliverSortDir]);

  const sortNets = useCallback((nets: SliceNetwork[]): SliceNetwork[] => {
    const sorted = [...nets];
    sorted.sort((a, b) => {
      const av = a.name.toLowerCase();
      const bv = b.name.toLowerCase();
      if (av < bv) return sliverSortDir === 'asc' ? -1 : 1;
      if (av > bv) return sliverSortDir === 'asc' ? 1 : -1;
      return 0;
    });
    return sorted;
  }, [sliverSortDir]);

  // --- Context menu ---

  const handleSliceContextMenu = useCallback((e: React.MouseEvent, key: string, readOnly = false) => {
    e.preventDefault();
    if (!onContextAction) return;
    setMenu({ x: e.clientX, y: e.clientY, rows: [], sliceNames: [key], readOnly });
  }, [onContextAction]);

  // ``target`` is the row's sshTarget(): name for the user's own slice, UUID
  // for a project member's (whose menu offers open and SSH only).
  const handleResourceContextMenu = useCallback((e: React.MouseEvent, target: string, row: Record<string, string>, readOnly = false) => {
    e.preventDefault();
    if (!onContextAction) return;
    setMenu({ x: e.clientX, y: e.clientY, rows: [{ ...row, slice_name: target }], sliceNames: readOnly ? [target] : undefined, readOnly });
  }, [onContextAction]);

  const renderContextMenu = () => {
    if (!menu || !onContextAction) return null;
    const { rows, sliceNames, readOnly } = menu;
    const hasSlices = !readOnly && sliceNames && sliceNames.length > 0;
    const singleNode = !readOnly && rows.length === 1 && rows[0].element_type === 'node' ? rows[0] : null;
    const vmsWithIp = rows.filter(r => r.element_type === 'node' && r.management_ip);

    // Compatible recipes (single VM with IP only)
    let compatibleRecipes: RecipeSummary[] = [];
    if (singleNode && singleNode.management_ip && recipes && recipes.length > 0) {
      const vmImage = singleNode.image || '';
      compatibleRecipes = recipes.filter((r) => {
        const patterns = r.image_patterns || {};
        return Object.keys(patterns).some((key) =>
          key === '*' || vmImage.toLowerCase().includes(key.toLowerCase())
        );
      });
    }

    return (
      <div
        className="graph-context-menu"
        style={{ left: menu.x, top: menu.y }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Open in Editor */}
        {sliceNames && sliceNames.length === 1 && (rows.length === 0 || !readOnly) && (
          <button
            className="graph-context-menu-item"
            data-testid="fabric-slice-menu-open"
            onClick={() => {
              const key = sliceNames![0];
              const entry = slices.find(s => rowKey(s) === key);
              onSliceSelect(entry?.id || key, sliceCache.get(key));
              setMenu(null);
            }}
          >
            {'\u270E'} Open in Editor
          </button>
        )}

        {/* Open Build Log */}
        {hasSlices && sliceNames!.length === 1 && (
          <button
            className="graph-context-menu-item"
            onClick={() => {
              const s = slices.find(sl => rowKey(sl) === sliceNames![0]);
              onContextAction({ type: 'open-boot-log', elements: [], sliceNames: [s ? sshTarget(s) : sliceNames![0]] });
              setMenu(null);
            }}
          >
            {'\u2630'} Open Build Log
          </button>
        )}

        {/* Open Terminal */}
        {vmsWithIp.length > 0 && (
          <button
            className="graph-context-menu-item"
            onClick={() => {
              onContextAction({ type: 'terminal', elements: vmsWithIp, sliceNames });
              setMenu(null);
            }}
          >
            {'\uD83D\uDCBB'} Open Terminal{vmsWithIp.length > 1 ? ` (${vmsWithIp.length})` : ''}
          </button>
        )}

        {/* Save as VM Template — single VM only */}
        {singleNode && (
          <button
            className="graph-context-menu-item"
            onClick={() => {
              onContextAction({ type: 'save-vm-template', elements: [singleNode], nodeName: singleNode.name });
              setMenu(null);
            }}
          >
            {'\uD83D\uDCBE'} Save as VM Template
          </button>
        )}

        {/* SSH key access — a slice's VMs, or the clicked VM */}
        {hasSlices && sliceNames!.length === 1 && rows.length === 0 && (() => {
          const s = slices.find(sl => rowKey(sl) === sliceNames![0]);
          return s?.state === 'StableOK';
        })() && (
          <button
            className="graph-context-menu-item"
            data-testid="fabric-slice-menu-ssh-keys"
            onClick={() => {
              const s = slices.find(sl => rowKey(sl) === sliceNames![0]);
              onContextAction({ type: 'manage-ssh-keys', elements: [], sliceNames: [s?.id || sliceNames![0]] });
              setMenu(null);
            }}
          >
            {'\u26BF'} SSH Key Access (all VMs)…
          </button>
        )}
        {singleNode && singleNode.management_ip && (
          <button
            className="graph-context-menu-item"
            data-testid="fabric-node-menu-ssh-keys"
            onClick={() => {
              onContextAction({ type: 'manage-ssh-keys', elements: [singleNode] });
              setMenu(null);
            }}
          >
            {'\u26BF'} SSH Key Access…
          </button>
        )}

        {/* Public IPs — FABNetv4Ext / FABNetv6Ext network */}
        {!readOnly && rows.length === 1 && rows[0].element_type === 'network' && isExtNetworkType(rows[0].type) && (
          <button
            className="graph-context-menu-item"
            data-testid="fabric-network-menu-public-ips"
            onClick={() => {
              onContextAction({ type: 'request-public-ip', elements: rows, networkName: rows[0].name });
              setMenu(null);
            }}
          >
            {'\u2295'} Public IPs…
          </button>
        )}

        {/* Recipes */}
        {compatibleRecipes.length > 0 && (
          <>
            <div className="graph-context-menu-sep" />
            <div className="graph-context-menu-label">Recipes</div>
            {compatibleRecipes.map((r) => (
              <button
                key={r.dir_name}
                className="graph-context-menu-item"
                onClick={() => {
                  onContextAction({ type: 'apply-recipe', elements: [singleNode!], nodeName: singleNode!.name, recipeName: r.dir_name });
                  setMenu(null);
                }}
              >
                {'\uD83D\uDCDC'} {r.name}
              </button>
            ))}
          </>
        )}

        {!readOnly && <div className="graph-context-menu-sep" />}

        {/* Archive (hide) terminal slice */}
        {hasSlices && sliceNames!.length === 1 && onArchiveSlice && (() => {
          const s = slices.find(sl => rowKey(sl) === sliceNames![0]);
          return s && TERMINAL_STATES.has(s.state);
        })() && (
          <button
            className="graph-context-menu-item"
            onClick={async () => {
              await onArchiveSlice!(sliceNames![0]);
              setMenu(null);
            }}
          >
            {'\uD83D\uDEAB'} Archive (hide from list)
          </button>
        )}

        {/* Delete slice */}
        {hasSlices && (
          <button
            className="graph-context-menu-item danger"
            data-testid="fabric-slice-menu-delete"
            onClick={() => {
              onContextAction({ type: 'delete-slice', elements: [], sliceNames });
              setMenu(null);
            }}
          >
            {'\uD83D\uDDD1'} Delete Slice{sliceNames!.length > 1 ? ` (${sliceNames!.length})` : ''}
          </button>
        )}

        {/* Delete node/network */}
        {rows.length > 0 && !hasSlices && !readOnly && (
          <button
            className="graph-context-menu-item danger"
            onClick={() => {
              onContextAction({ type: 'delete', elements: rows });
              setMenu(null);
            }}
          >
            {'\uD83D\uDDD1'} Delete{rows.length > 1 ? ` (${rows.length})` : ''}
          </button>
        )}
      </div>
    );
  };

  // --- Filter child slivers within expanded slices ---

  const filterNode = useCallback((node: { name: string; site?: string; host?: string; image?: string; reservation_state?: string; management_ip?: string }) => {
    if (!filterText) return true;
    return (
      node.name.toLowerCase().includes(lower) ||
      (node.site || '').toLowerCase().includes(lower) ||
      (node.host || '').toLowerCase().includes(lower) ||
      (node.image || '').toLowerCase().includes(lower) ||
      (node.reservation_state || '').toLowerCase().includes(lower) ||
      (node.management_ip || '').toLowerCase().includes(lower)
    );
  }, [filterText, lower]);

  const filterNet = useCallback((net: { name: string; type?: string; layer?: string; subnet?: string }) => {
    if (!filterText) return true;
    return (
      net.name.toLowerCase().includes(lower) ||
      (net.type || '').toLowerCase().includes(lower) ||
      (net.layer || '').toLowerCase().includes(lower) ||
      (net.subnet || '').toLowerCase().includes(lower)
    );
  }, [filterText, lower]);

  const filterPortMirror = useCallback((pm: { name: string; mirror_interface_name?: string; receive_interface_name?: string; mirror_direction?: string }) => {
    if (!filterText) return true;
    return (
      pm.name.toLowerCase().includes(lower) ||
      (pm.mirror_interface_name || '').toLowerCase().includes(lower) ||
      (pm.receive_interface_name || '').toLowerCase().includes(lower) ||
      (pm.mirror_direction || '').toLowerCase().includes(lower)
    );
  }, [filterText, lower]);

  // Project members' slices are read-only: never selectable for bulk delete.
  const ownFiltered = filteredSlices.filter(s => !s.read_only);
  const showOwner = slices.some(s => s.read_only);
  const colCount = showOwner ? 9 : 8;

  // --- Render ---

  const projectSlicesToggle = (
    <Tooltip text={projectSlicesError || "Also list slices other members created in this project. They are read-only: you can view them, and open terminals, files and tunnels if the owner added your slice key to the VM. Which slices FABRIC returns depends on your project role."}>
      <label
        className="sliver-action-toggle"
        data-help-id="settings.project-slices"
        style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12, marginLeft: 8, whiteSpace: 'nowrap', cursor: showProjectSlices === null ? 'default' : 'pointer' }}
      >
        <input
          type="checkbox"
          checked={!!showProjectSlices}
          disabled={showProjectSlices === null || projectSlicesBusy}
          onChange={(e) => handleToggleProjectSlices(e.target.checked)}
          data-testid="show-project-slices"
        />
        Project members&apos; slices
        {projectSlicesError && <span style={{ color: 'var(--fabric-coral)' }} data-testid="show-project-slices-error">(failed)</span>}
      </label>
    </Tooltip>
  );

  if (slices.length === 0) {
    // Someone with no slices of their own still needs the toggle: it is the
    // only way to bring project members' slices into the list.
    return (
      <div className="all-slivers-view" data-testid="fabric-slice-list-empty">
        <div className="sliver-action-bar">{projectSlicesToggle}</div>
        <div className="sliver-empty">
          No slices available
          {showProjectSlices === false && '. Tick “Project members’ slices” to also list slices other members of this project created.'}
        </div>
      </div>
    );
  }

  return (
    <div className="all-slivers-view" data-testid="fabric-slice-list">
      {/* Action / filter bar */}
      <div className="sliver-action-bar">
        <Tooltip text="Filter slices by name, state, site, or image. Use with Select All for bulk operations.">
          <input
            type="text"
            className="sliver-action-filter"
            placeholder="Filter by name, state, site, image..."
            value={filterText}
            onChange={e => setFilterText(e.target.value)}
            data-help-id="sliver.table"
            data-testid="fabric-slice-filter"
          />
        </Tooltip>
        <span className="sliver-filter-count">
          {filteredSlices.length} of {slices.length} slices
        </span>
        {projectSlicesToggle}
        <Tooltip text="Hide slices in Dead, Closing, or StableError states. Counts above reflect the current filter.">
          <label
            className="sliver-action-toggle"
            style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12, marginLeft: 8, whiteSpace: 'nowrap', cursor: 'pointer' }}
          >
            <input
              type="checkbox"
              checked={hideTerminal}
              onChange={(e) => setHideTerminal(e.target.checked)}
              data-testid="fabric-slice-hide-terminal"
            />
            Hide dead
            {hideTerminal && (() => {
              const hiddenCount = slices.filter(s => TERMINAL_STATES.has(s.state)).length;
              return hiddenCount > 0
                ? <span style={{ color: 'var(--fabric-text-muted)' }}>({hiddenCount})</span>
                : null;
            })()}
          </label>
        </Tooltip>
        <Tooltip text="Select all filtered slices for bulk delete or other operations">
          <button
            className="sliver-action-btn"
            onClick={() => {
              const allKeys = new Set(selectedItems);
              for (const s of filteredSlices) if (!s.read_only) allKeys.add(sliceKey(rowKey(s)));
              setSelectedItems(allKeys);
            }}
            data-help-id="sliver.select-all"
            data-testid="fabric-slice-select-all"
          >
            Select All ({ownFiltered.length})
          </button>
        </Tooltip>
        {totalSelected > 0 && (
          <span className="sliver-selection-actions">
            <span className="sliver-selection-count">{totalSelected} selected</span>
            <Tooltip text="Delete all selected slices, nodes, networks, facility ports, and port mirrors">
              <button
                className="sliver-action-btn danger"
                onClick={handleBulkDelete}
                disabled={deleting}
                data-testid="fabric-slice-bulk-delete"
              >
                {deleting ? 'Deleting...' : 'Delete'}
              </button>
            </Tooltip>
            <Tooltip text="Deselect all items">
              <button className="sliver-action-btn" onClick={clearSelection} data-testid="fabric-slice-clear-selection">
                Clear
              </button>
            </Tooltip>
          </span>
        )}
        {/* Archive terminal slices */}
        {onArchiveAllTerminal && slices.some(s => TERMINAL_STATES.has(s.state)) && (
          <button
            className="sliver-action-btn"
            style={{ marginLeft: 'auto' }}
            onClick={async () => {
              const count = slices.filter(s => TERMINAL_STATES.has(s.state)).length;
              if (!await confirmDialog(`Archive ${count} terminal slice(s) (Dead, Closing, StableError)? They will be hidden from the list.`, {
                title: 'Archive Terminal Slices',
                confirmLabel: 'Archive',
              })) return;
              await onArchiveAllTerminal();
            }}
            title="Hide all Dead, Closing, and StableError slices from the list"
            data-testid="fabric-slice-clear-terminal"
          >
            Clear {slices.filter(s => TERMINAL_STATES.has(s.state)).length} Terminal
          </button>
        )}
      </div>

      {/* Table */}
      <div className="sliver-table-wrapper">
        <table className="sliver-table all-sliver-table" data-testid="fabric-slice-table">
          <thead>
            <tr>
              <th className="sliver-checkbox-col" style={{ width: 28 }}>
                <Tooltip text="Toggle selection of all filtered slices">
                  <input
                    type="checkbox"
                    checked={ownFiltered.length > 0 && ownFiltered.every(s => selectedItems.has(sliceKey(rowKey(s))))}
                    onChange={(e) => {
                      const next = new Set(selectedItems);
                      if (e.target.checked) {
                        for (const s of ownFiltered) next.add(sliceKey(rowKey(s)));
                      } else {
                        for (const s of ownFiltered) next.delete(sliceKey(rowKey(s)));
                      }
                      setSelectedItems(next);
                    }}
                  />
                </Tooltip>
              </th>
              <th className="slice-expand-col" style={{ width: 28 }}></th>
              <th onClick={() => handleSliceHeaderClick('name')}>
                Slice Name {sortArrow('name', sliceSort, sliceSortDir)}
              </th>
              <th onClick={() => handleSliceHeaderClick('state')}>
                State {sortArrow('state', sliceSort, sliceSortDir)}
              </th>
              <th onClick={() => handleSliceHeaderClick('lease_end')}>
                Lease End {sortArrow('lease_end', sliceSort, sliceSortDir)}
              </th>
              <th onClick={() => handleSliceHeaderClick('nodes')}>
                Nodes {sortArrow('nodes', sliceSort, sliceSortDir)}
              </th>
              <th onClick={() => handleSliceHeaderClick('networks')}>
                Networks {sortArrow('networks', sliceSort, sliceSortDir)}
              </th>
              {showOwner && <th>Owner</th>}
              <th>Errors</th>
            </tr>
          </thead>
          <tbody>
            {sortedSlices.map((slice, sliceIndex) => {
              const rk = rowKey(slice);
              const readOnly = !!slice.read_only;
              const target = sshTarget(slice);
              const isExpanded = expandedSlices.has(rk);
              const isLoading = loadingSlices.has(rk);
              const cached = sliceCache.get(rk);
              const sk = sliceKey(rk);
              const sliceChecked = selectedItems.has(sk);
              const groupClass = sliceIndex % 2 === 0 ? 'slice-group-even' : 'slice-group-odd';
              const federatedLink = federatedSliceLinks?.[slice.id] || federatedSliceLinks?.[slice.name];

              const nodeCount = cached?.nodes.length ?? '?';
              const netCount = cached?.networks.length ?? '?';
              const errorCount = cached?.error_messages?.length ?? (slice.has_errors ? '!' : 0);

              // Filter and sort child slivers
              const filteredNodes = cached ? sortNodes(cached.nodes.filter(filterNode)) : [];
              const filteredNets = cached ? sortNets(cached.networks.filter(filterNet)) : [];
              const filteredFacilityPorts = cached ? getFacilityPortSlivers(cached).filter(fp => {
                if (!filterText) return true;
                return (
                  fp.name.toLowerCase().includes(lower) ||
                  (fp.site || '').toLowerCase().includes(lower) ||
                  String(fp.vlan || '').toLowerCase().includes(lower)
                );
              }) : [];
              const filteredPortMirrors = cached ? (cached.port_mirrors || []).filter(filterPortMirror) : [];
              const filteredErrors = cached ? (cached.error_messages || []).filter(err => {
                if (!filterText) return true;
                return (
                  (err.sliver || '').toLowerCase().includes(lower) ||
                  (err.message || '').toLowerCase().includes(lower)
                );
              }) : [];
              const visibleResourceCount = filteredNodes.length + filteredNets.length + filteredFacilityPorts.length + filteredPortMirrors.length + filteredErrors.length;

              return [
                // Slice row
                <tr
                  key={rk}
                  className={`slice-row ${sliceChecked ? 'multi-selected' : ''} ${selectedSliceId === slice.id ? 'active-slice' : ''} ${readOnly ? 'read-only-slice' : ''}`}
                  data-testid="fabric-slice-row"
                  data-slice-id={slice.id}
                  data-slice-name={slice.name}
                  data-slice-state={slice.state}
                  data-read-only={readOnly ? 'true' : undefined}
                  onContextMenu={(e) => handleSliceContextMenu(e, rk, readOnly)}
                  onDoubleClick={() => onSliceSelect(slice.id, cached)}
                >
                  <td className="sliver-checkbox-col" onClick={e => e.stopPropagation()}>
                    {!readOnly && (
                      <input
                        type="checkbox"
                        checked={sliceChecked}
                        onChange={() => toggleItem(sk)}
                      />
                    )}
                  </td>
                  <td className="slice-expand-col">
                    <button
                      className={`slice-expand-btn ${isExpanded ? 'expanded' : ''}`}
                      onClick={(e) => { e.stopPropagation(); toggleExpand(rk); }}
                      title={isExpanded ? 'Collapse' : 'Expand'}
                      aria-label={isExpanded ? `Collapse ${slice.name}` : `Expand ${slice.name}`}
                      data-testid="fabric-slice-expand"
                    >
                      {isLoading ? '\u21BB' : (isExpanded ? '\u25BE' : '\u25B8')}
                    </button>
                  </td>
                  <td className="slice-name-cell" onClick={() => onSliceSelect(slice.id, cached)} title={slice.name}>
                    {slice.name}
                    {federatedLink && (
                      <button
                        type="button"
                        className="slice-federated-link-btn"
                        onClick={(e) => {
                          e.stopPropagation();
                          onFederatedSliceOpen?.(federatedLink.id);
                        }}
                        title={`Open federated slice ${federatedLink.name}`}
                        data-testid="fabric-slice-federated-link"
                        data-federated-slice-id={federatedLink.id}
                      >
                        Federated: {federatedLink.name}
                      </button>
                    )}
                  </td>
                  <td>
                    <span className={`sliver-state-badge ${stateClass(slice.state)}`}>{slice.state}</span>
                  </td>
                  <td>{(cached?.lease_end || slice.lease_end) ? formatLeaseEnd(cached?.lease_end || slice.lease_end || '') : <span className="sliver-cell-muted">{'\u2014'}</span>}</td>
                  <td>{nodeCount}</td>
                  <td>{netCount}</td>
                  {showOwner && (
                    <td className="slice-owner-cell" title={readOnly ? `Read-only: owned by ${slice.owner_email || 'another project member'}` : 'Your slice'}>
                      {readOnly ? (slice.owner_email || 'project member') : <span className="sliver-cell-muted">you</span>}
                    </td>
                  )}
                  <td>
                    {errorCount === 0 ? (
                      <span className="sliver-cell-muted">0</span>
                    ) : (
                      <span className="sliver-error-count">{errorCount}</span>
                    )}
                    <button
                      className="slice-refresh-btn"
                      onClick={(e) => { e.stopPropagation(); refreshSliceCache(rk, true); }}
                      title="Refresh slice data"
                      disabled={isLoading}
                      data-testid="fabric-slice-refresh-row"
                    >
                      {'\u21BB'}
                    </button>
                  </td>
                </tr>,

                // Expanded child rows
                ...(isExpanded ? [
                  <tr key={`${rk}-detail`} className={`fabric-slice-detail-row ${groupClass}`}>
                    <td colSpan={colCount}>
                      <div className="fabric-slice-detail">
                        {isLoading && !cached ? (
                          <div className="fabric-slice-detail-message">Loading FABRIC resources...</div>
                        ) : cached ? (
                          <table className="fabric-slice-resource-table" data-testid="fabric-resource-table" data-slice-id={slice.id} data-slice-name={slice.name}>
                            <thead>
                              <tr>
                                <th style={{ width: 86 }}>Type</th>
                                <th onClick={() => handleSliverHeaderClick('name')}>Name {sortArrow('name', sliverSort, sliverSortDir)}</th>
                                <th onClick={() => handleSliverHeaderClick('site')}>Site {sortArrow('site', sliverSort, sliverSortDir)}</th>
                                <th onClick={() => handleSliverHeaderClick('host')}>Host/Subnet {sortArrow('host', sliverSort, sliverSortDir)}</th>
                                <th onClick={() => handleSliverHeaderClick('state')}>State {sortArrow('state', sliverSort, sliverSortDir)}</th>
                                <th onClick={() => handleSliverHeaderClick('resources')}>Resources {sortArrow('resources', sliverSort, sliverSortDir)}</th>
                                <th onClick={() => handleSliverHeaderClick('ip')}>IP/Interfaces {sortArrow('ip', sliverSort, sliverSortDir)}</th>
                              </tr>
                            </thead>
                            <tbody>
                              {filteredNodes.map(node => {
                                const nk = nodeKey(rk, node.name);
                                const checked = selectedItems.has(nk);
                                const displayState = TERMINAL_STATES.has(slice.state) ? slice.state : node.reservation_state;
                                const clickData: Record<string, string> = {
                                  element_type: 'node',
                                  name: node.name,
                                  site: node.site || '',
                                  cores: String(node.cores ?? ''),
                                  ram: String(node.ram ?? ''),
                                  disk: String(node.disk ?? ''),
                                  image: node.image || '',
                                  reservation_state: node.reservation_state || '',
                                  management_ip: node.management_ip || '',
                                };
                                return (
                                  <tr
                                    key={`${rk}-node-${node.name}`}
                                    className={checked ? 'multi-selected' : ''}
                                    data-testid="fabric-resource-row"
                                    data-resource-type="node"
                                    data-slice-name={slice.name}
                                    data-resource-name={node.name}
                                    onContextMenu={(e) => handleResourceContextMenu(e, target, clickData, readOnly)}
                                  >
                                    <td>
                                      {!readOnly && <input type="checkbox" checked={checked} onChange={() => toggleItem(nk)} onClick={e => e.stopPropagation()} />}
                                      <span className="sliver-type-badge node">VM</span>
                                    </td>
                                    <td className="fabric-slice-resource-name" title={node.name}>{node.name}</td>
                                    <td>{node.site || <span className="sliver-cell-muted">{'\u2014'}</span>}</td>
                                    <td title={node.host || ''}>{node.host || <span className="sliver-cell-muted">{'\u2014'}</span>}</td>
                                    <td>
                                      {displayState ? (
                                        <span className={`sliver-state-badge ${stateClass(displayState)}`}>{displayState}</span>
                                      ) : (
                                        <span className="sliver-cell-muted">{'\u2014'}</span>
                                      )}
                                    </td>
                                    <td>{node.cores ?? ''}{node.ram ? ` / ${node.ram}G` : ''}{node.disk ? ` / ${node.disk}G` : ''}</td>
                                    <td title={node.management_ip || ''}>
                                      {node.management_ip && onContextAction && (
                                        <button
                                          type="button"
                                          className="fabric-slice-ssh-btn"
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            onContextAction({ type: 'terminal', elements: [clickData], sliceNames: [target] });
                                          }}
                                          title={`Open SSH terminal to ${node.name}`}
                                          data-testid="fabric-resource-open-terminal"
                                        >
                                          SSH
                                        </button>
                                      )}
                                      {node.management_ip || <span className="sliver-cell-muted">{'\u2014'}</span>}
                                    </td>
                                  </tr>
                                );
                              })}
                              {filteredNets.map(net => {
                                const nk = netKey(rk, net.name);
                                const checked = selectedItems.has(nk);
                                const clickData: Record<string, string> = {
                                  element_type: 'network',
                                  name: net.name,
                                  layer: net.layer || '',
                                  type: net.type || '',
                                  subnet: net.subnet || '',
                                  gateway: net.gateway || '',
                                  slice_name: slice.name,
                                };
                                return (
                                  <tr
                                    key={`${rk}-net-${net.name}`}
                                    className={checked ? 'multi-selected' : ''}
                                    data-testid="fabric-resource-row"
                                    data-resource-type="network"
                                    data-slice-name={slice.name}
                                    data-resource-name={net.name}
                                    onContextMenu={(e) => handleResourceContextMenu(e, target, clickData, readOnly)}
                                  >
                                    <td>
                                      {!readOnly && <input type="checkbox" checked={checked} onChange={() => toggleItem(nk)} onClick={e => e.stopPropagation()} />}
                                      <span className="sliver-type-badge network">Network</span>
                                    </td>
                                    <td className="fabric-slice-resource-name" title={net.name}>{net.name}</td>
                                    <td>{[net.layer, net.type].filter(Boolean).join(' / ') || <span className="sliver-cell-muted">{'\u2014'}</span>}</td>
                                    <td>{net.subnet || <span className="sliver-cell-muted">{'\u2014'}</span>}</td>
                                    <td>{net.gateway || <span className="sliver-cell-muted">{'\u2014'}</span>}</td>
                                    <td></td>
                                    <td>{net.interfaces?.length ?? 0} interface{(net.interfaces?.length ?? 0) === 1 ? '' : 's'}</td>
                                  </tr>
                                );
                              })}
                              {filteredFacilityPorts.map(fp => {
                                const fk = fpKey(rk, fp.name);
                                const checked = selectedItems.has(fk);
                                const apiManaged = !fp.derived_from_graph;
                                const clickData: Record<string, string> = {
                                  element_type: 'facility-port',
                                  name: fp.name,
                                  site: fp.site || '',
                                  vlan: fp.vlan || '',
                                  bandwidth: fp.bandwidth || '',
                                  slice_name: slice.name,
                                };
                                return (
                                  <tr
                                    key={`${rk}-fp-${fp.name}`}
                                    className={checked ? 'multi-selected' : ''}
                                    data-testid="fabric-resource-row"
                                    data-resource-type="facility-port"
                                    data-slice-name={slice.name}
                                    data-resource-name={fp.name}
                                    onContextMenu={apiManaged && !readOnly ? (e) => handleResourceContextMenu(e, target, clickData, readOnly) : undefined}
                                  >
                                    <td>
                                      {apiManaged && !readOnly && <input type="checkbox" checked={checked} onChange={() => toggleItem(fk)} onClick={e => e.stopPropagation()} />}
                                      <span className="sliver-type-badge facility-port">Facility Port</span>
                                    </td>
                                    <td className="fabric-slice-resource-name" title={fp.name}>{fp.name}</td>
                                    <td>{fp.site || <span className="sliver-cell-muted">{'\u2014'}</span>}</td>
                                    <td>VLAN {fp.vlan || <span className="sliver-cell-muted">{'\u2014'}</span>}</td>
                                    <td></td>
                                    <td>{fp.bandwidth || <span className="sliver-cell-muted">{'\u2014'}</span>}</td>
                                    <td>{fp.interfaces?.length ?? 0} interface{(fp.interfaces?.length ?? 0) === 1 ? '' : 's'}</td>
                                  </tr>
                                );
                              })}
                              {filteredPortMirrors.map(pm => {
                                const pk = pmKey(rk, pm.name);
                                const checked = selectedItems.has(pk);
                                const clickData: Record<string, string> = {
                                  element_type: 'port-mirror',
                                  name: pm.name,
                                  mirror_interface_name: pm.mirror_interface_name || '',
                                  receive_interface_name: pm.receive_interface_name || '',
                                  mirror_direction: pm.mirror_direction || '',
                                  slice_name: slice.name,
                                };
                                return (
                                  <tr
                                    key={`${rk}-pm-${pm.name}`}
                                    className={checked ? 'multi-selected' : ''}
                                    data-testid="fabric-resource-row"
                                    data-resource-type="port-mirror"
                                    data-slice-name={slice.name}
                                    data-resource-name={pm.name}
                                    onContextMenu={(e) => handleResourceContextMenu(e, target, clickData, readOnly)}
                                  >
                                    <td>
                                      {!readOnly && <input type="checkbox" checked={checked} onChange={() => toggleItem(pk)} onClick={e => e.stopPropagation()} />}
                                      <span className="sliver-type-badge port-mirror">Port Mirror</span>
                                    </td>
                                    <td className="fabric-slice-resource-name" title={pm.name}>{pm.name}</td>
                                    <td><span className="sliver-cell-muted">{'\u2014'}</span></td>
                                    <td title={`${pm.mirror_interface_name || ''} -> ${pm.receive_interface_name || ''}`}>
                                      {[pm.mirror_interface_name, pm.receive_interface_name].filter(Boolean).join(' -> ') || <span className="sliver-cell-muted">{'\u2014'}</span>}
                                    </td>
                                    <td>{pm.mirror_direction || <span className="sliver-cell-muted">{'\u2014'}</span>}</td>
                                    <td></td>
                                    <td>{pm.mirror_interface_name && pm.receive_interface_name ? '2 interfaces' : <span className="sliver-cell-muted">{'\u2014'}</span>}</td>
                                  </tr>
                                );
                              })}
                              {(() => {
                                // One "Explain this failure" button per slice, on its root-cause error.
                                const rootErr = pickRootError(filteredErrors);
                                return filteredErrors.map((err, idx) => (
                                  <tr key={`${rk}-error-${idx}`} data-testid="fabric-resource-row" data-resource-type="error" data-slice-name={slice.name} data-resource-name={err.sliver || 'Slice'}>
                                    <td><span className="sliver-type-badge error">Error</span></td>
                                    <td className="fabric-slice-resource-name">{err.sliver || 'Slice'}</td>
                                    <td colSpan={5} className="fabric-slice-error-message">
                                      <FailureExplanationCard
                                        raw={err.message}
                                        explanation={err.explanation}
                                        source="slice"
                                        slice={{ id: slice.id, name: slice.name, state: slice.state }}
                                        showExplainButton={err === rootErr}
                                        compact
                                        data-testid="fabric-error-card"
                                      />
                                    </td>
                                  </tr>
                                ));
                              })()}
                              {visibleResourceCount === 0 && (
                                <tr>
                                  <td colSpan={7} className="fabric-slice-detail-message">
                                    {cached.nodes.length === 0 && cached.networks.length === 0 && getFacilityPortSlivers(cached).length === 0 && (cached.port_mirrors || []).length === 0 && (cached.error_messages || []).length === 0
                                      ? 'No FABRIC resources in this slice.'
                                      : 'No matches in this slice.'}
                                  </td>
                                </tr>
                              )}
                            </tbody>
                          </table>
                        ) : null}
                      </div>
                    </td>
                  </tr>,
                ] : []),
              ];
            })}
          </tbody>
        </table>
      </div>

      {/* Context menu */}
      {renderContextMenu()}
    </div>
  );
});
