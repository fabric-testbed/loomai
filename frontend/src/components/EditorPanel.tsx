'use client';
import InAppSelect from './InAppSelect';
import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import type { SliceData, SiteInfo, ComponentModel, SliceNode, SliceNetwork, SlicePortMirror, BootConfig, BootUpload, BootCommand, BootExecResult, FileEntry, SliceKeySet, VMTemplateSummary, HostInfo, IpHint, L3Config, FacilityPortInfo } from '../types/fabric';
import * as api from '../api/client';
import Tooltip from './Tooltip';
import SliverComboBox from './editor/SliverComboBox';
import ImageComboBox from './editor/ImageComboBox';
import AddSliverMenu, { type AddSliverType } from './editor/AddSliverMenu';
import { alertDialog, confirmDialog } from './AppDialogProvider';
import { getFacilityPortSlivers, type FabricFacilityPortSliver } from '../utils/fabricSlivers';
import { isExtNetworkType } from '../utils/extNetwork';
import PublicIpModal from './PublicIpModal';
import SshKeyModal from './SshKeyModal';
import BackbonePaths from './editor/BackbonePaths';
import '../styles/editor.css';

/** Return the first available name like "prefix1", "prefix2", etc. */
function nextName(prefix: string, existingNames: string[]): string {
  const used = new Set(existingNames);
  for (let i = 1; ; i++) {
    const candidate = `${prefix}${i}`;
    if (!used.has(candidate)) return candidate;
  }
}

/**
 * Names a node's components already use, for suggesting the next one.
 *
 * FABlib names a submitted node's components ``<node>-<name>`` (``vm1-nic1``),
 * while the add form takes the short name (``nic1``), so both are counted.
 */
export function usedComponentNames(node?: { name: string; components: Array<{ name: string }> } | null): string[] {
  if (!node) return [];
  const prefix = `${node.name}-`;
  return node.components.flatMap((c) =>
    c.name.startsWith(prefix) ? [c.name, c.name.slice(prefix.length)] : [c.name]);
}

interface DragHandleProps {
  draggable: boolean;
  onDragStart: (e: React.DragEvent) => void;
  onDragEnd: (e: React.DragEvent) => void;
}

interface EditorPanelProps {
  sliceData: SliceData | null;
  sliceName: string;
  onSliceUpdated: (data: SliceData) => void;
  onCollapse: () => void;
  sites: SiteInfo[];
  images: string[];
  componentModels: ComponentModel[];
  selectedElement?: Record<string, string> | null;
  dragHandleProps?: DragHandleProps;
  panelIcon?: string;
  vmTemplates?: VMTemplateSummary[];
  onSaveVmTemplate?: (nodeName: string) => void;
  onBootConfigErrors?: (errors: Array<{ node: string; type: string; id: string; detail: string }>) => void;
  onRunBootConfig?: () => void;
  bootRunning?: boolean;
  facilityPorts?: FacilityPortInfo[];
  chameleonEnabled?: boolean;
  chameleonSites?: Array<{ name: string; configured: boolean }>;
  viewContext?: 'fabric' | 'composite' | 'chameleon';
}

export default React.memo(function EditorPanel({ sliceData, sliceName, onSliceUpdated, onCollapse, sites, images, componentModels, selectedElement, dragHandleProps, panelIcon, vmTemplates = [], onSaveVmTemplate, onBootConfigErrors, onRunBootConfig, bootRunning, facilityPorts = [], chameleonEnabled, chameleonSites, viewContext }: EditorPanelProps) {
  const [selectedSliverKey, setSelectedSliverKey] = useState('');
  const [addMode, setAddMode] = useState<AddSliverType | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  // Context-aware tab labels
  const experimentLabel = viewContext === 'fabric' ? 'Slice' : viewContext === 'chameleon' ? 'Lease' : 'Experiment';
  const fabricLabel = viewContext === 'fabric' ? 'Slivers' : viewContext === 'chameleon' ? 'Resources' : 'FABRIC';

  // Chameleon node form state
  const [chiSite, setChiSite] = useState('');
  const [chiNodeType, setChiNodeType] = useState('');
  const [chiImage, setChiImage] = useState('');
  const [chiConnType, setChiConnType] = useState<'fabnet_v4' | 'l2_stitch'>('fabnet_v4');
  const [chiNodeTypes, setChiNodeTypes] = useState<Array<{node_type: string; total: number; reservable: number; cpu_arch: string}>>([]);
  const [chiImages, setChiImages] = useState<Array<{id: string; name: string}>>([]);
  const [chiNodeTypesLoading, setChiNodeTypesLoading] = useState(false);
  const [chiImagesLoading, setChiImagesLoading] = useState(false);
  const [addingChiNode, setAddingChiNode] = useState(false);
  const [editorTab, setEditorTab] = useState<'experiment' | 'fabric' | 'chameleon'>('experiment');

  // L2 Stitch VLAN negotiation state
  const [chiVlanFabricSite, setChiVlanFabricSite] = useState('');
  const [chiVlanNegotiating, setChiVlanNegotiating] = useState(false);
  const [chiVlanResult, setChiVlanResult] = useState<{ suggested_vlan: number | null; error?: string } | null>(null);
  const [chiVlan, setChiVlan] = useState('');

  // Chameleon network / floating IP form state
  const [chiNetName, setChiNetName] = useState('');
  const [chiNetCidr, setChiNetCidr] = useState('192.168.1.0/24');
  const [chiFloatingIpNode, setChiFloatingIpNode] = useState('');
  const [chiNetworks, setChiNetworks] = useState<Array<{name: string; cidr: string}>>([]);
  const [chiFloatingIps, setChiFloatingIps] = useState<string[]>([]);

  // Per-slice key assignment
  const [keySets, setKeySets] = useState<SliceKeySet[]>([]);
  const [sliceKeyId, setSliceKeyId] = useState('');

  useEffect(() => {
    api.listSliceKeySets().then(setKeySets).catch(() => {});
  }, []);

  useEffect(() => {
    if (!sliceName) { setSliceKeyId(''); return; }
    api.getSliceKeyAssignment(sliceName).then((r) => setSliceKeyId(r.slice_key_id || '')).catch(() => setSliceKeyId(''));
  }, [sliceName]);

  const handleSliceKeyChange = async (keyId: string) => {
    setSliceKeyId(keyId);
    if (sliceName) {
      try { await api.setSliceKeyAssignment(sliceName, keyId); } catch { /* ignore */ }
    }
  };

  // Fetch Chameleon node types and images when site changes
  useEffect(() => {
    if (!chiSite) { setChiNodeTypes([]); setChiImages([]); return; }
    setChiNodeTypesLoading(true);
    api.getChameleonNodeTypes(chiSite)
      .then(r => setChiNodeTypes(r.node_types || []))
      .catch(() => setChiNodeTypes([]))
      .finally(() => setChiNodeTypesLoading(false));
    setChiImagesLoading(true);
    api.getChameleonImages(chiSite)
      .then(r => setChiImages(r || []))
      .catch(() => setChiImages([]))
      .finally(() => setChiImagesLoading(false));
  }, [chiSite]);

  // Handler for adding a Chameleon node
  const handleAddChameleonNode = useCallback(async () => {
    if (!sliceName || !chiSite || !chiNodeType || !chiImage) return;
    setAddingChiNode(true);
    try {
      const existingChi = sliceData?.chameleon_nodes || [];
      const name = nextName('chi-', existingChi.map(n => n.name));
      const nodePayload: { name: string; site: string; node_type: string; image_id: string; connection_type: string; vlan?: string; fabric_site?: string } = {
        name,
        site: chiSite,
        node_type: chiNodeType,
        image_id: chiImage,
        connection_type: chiConnType,
      };
      if (chiConnType === 'l2_stitch') {
        if (chiVlan) nodePayload.vlan = chiVlan;
        if (chiVlanFabricSite) nodePayload.fabric_site = chiVlanFabricSite;
      }
      if (viewContext === 'composite') {
        // Federated view: editing happens in the testbed views, not here.
        return;
      } else {
        await api.addChameleonSliceNode(sliceName, nodePayload);
        // Refresh slice data — try full slice (includes graph), fall back to node list only
        try {
          const updated = await api.refreshSlice(sliceName);
          onSliceUpdated(updated);
        } catch {
          try {
            const updated = await api.getSlice(sliceName);
            onSliceUpdated(updated);
          } catch {
            const chiNodes = await api.getChameleonSliceNodes(sliceName);
            if (sliceData) {
              onSliceUpdated({ ...sliceData, chameleon_nodes: chiNodes as any });
            }
          }
        }
      }
      setAddMode(null);
      setChiSite('');
      setChiNodeType('');
      setChiImage('');
      setChiVlan('');
      setChiVlanFabricSite('');
      setChiVlanResult(null);
    } catch (err: any) {
      setError(err.message || 'Failed to add Chameleon node');
    } finally {
      setAddingChiNode(false);
    }
  }, [sliceName, chiSite, chiNodeType, chiImage, chiConnType, chiVlan, chiVlanFabricSite, sliceData, onSliceUpdated]);

  // Handler for adding a Chameleon network (stored locally, included in federated submit).
  const handleAddChameleonNetwork = useCallback(() => {
    if (!chiNetName) return;
    setChiNetworks(prev => [...prev, { name: chiNetName, cidr: chiNetCidr }]);
    setAddMode(null);
    setChiNetName('');
    setChiNetCidr('192.168.1.0/24');
  }, [chiNetName, chiNetCidr]);

  // Handler for adding a Chameleon floating IP — persists the flag on the
  // backend so the federated submit can honor it during deployment.
  const handleAddChameleonFloatingIp = useCallback(async () => {
    if (!chiFloatingIpNode || !sliceName) return;
    try {
      await api.updateChameleonSliceNode(sliceName, chiFloatingIpNode, { floating_ip: true });
      setChiFloatingIps(prev => prev.includes(chiFloatingIpNode) ? prev : [...prev, chiFloatingIpNode]);
      setAddMode(null);
      setChiFloatingIpNode('');
      // Refresh slice data so the new flag is visible
      try {
        const updated = await api.getSlice(sliceName);
        onSliceUpdated(updated);
      } catch { /* ignore */ }
    } catch (e: any) {
      await alertDialog(`Failed to set floating IP: ${e?.message || e}`, {
        title: 'Floating IP Failed',
      });
    }
  }, [chiFloatingIpNode, sliceName, onSliceUpdated]);

  // When selectedElement changes from graph click, auto-select in combo box
  useEffect(() => {
    if (!selectedElement) return;
    const type = selectedElement.element_type;
    const name = selectedElement.name;
    if (!name) return;
    if (type === 'node') {
      setSelectedSliverKey(`node:${name}`);
      setAddMode(null);
      setEditorTab('fabric');
    } else if (type === 'network') {
      setSelectedSliverKey(`net:${name}`);
      setAddMode(null);
      setEditorTab('fabric');
    } else if (type === 'facility-port') {
      setSelectedSliverKey(`fp:${name}`);
      setAddMode(null);
      setEditorTab('fabric');
    } else if (type === 'port-mirror') {
      setSelectedSliverKey(`pm:${name}`);
      setAddMode(null);
      setEditorTab('fabric');
    } else if (type === 'chameleon_instance') {
      setSelectedSliverKey(`chi:${name}`);
      setAddMode(null);
      setEditorTab('chameleon');
    }
  }, [selectedElement]);

  // Guard: if chameleon tab active but chameleon disabled, switch to fabric
  useEffect(() => {
    if (editorTab === 'chameleon' && !chameleonEnabled) setEditorTab('fabric');
  }, [chameleonEnabled, editorTab]);

  // If the selected sliver no longer exists, clear selection
  useEffect(() => {
    if (!selectedSliverKey || !sliceData) return;
    const [prefix, ...rest] = selectedSliverKey.split(':');
    const name = rest.join(':');
    if (prefix === 'node' && !sliceData.nodes.find((n) => n.name === name)) {
      setSelectedSliverKey('');
    } else if (prefix === 'net' && !sliceData.networks.find((n) => n.name === name)) {
      setSelectedSliverKey('');
    } else if (prefix === 'fp' && !getFacilityPortSlivers(sliceData).find((f) => f.name === name)) {
      setSelectedSliverKey('');
    } else if (prefix === 'pm' && !(sliceData.port_mirrors ?? []).find((p) => p.name === name)) {
      setSelectedSliverKey('');
    } else if (prefix === 'chi' && !(sliceData.chameleon_nodes ?? []).find((c) => c.name === name)) {
      setSelectedSliverKey('');
    }
  }, [sliceData, selectedSliverKey]);

  const handleAddSelect = (type: AddSliverType) => {
    setAddMode(type);
    setSelectedSliverKey('');
  };

  const handleSliverSelect = (key: string) => {
    setSelectedSliverKey(key);
    setAddMode(null);
  };

  // Parse selected sliver
  const [sliverPrefix, ...sliverNameParts] = selectedSliverKey.split(':');
  const sliverName = sliverNameParts.join(':');
  const selectedNode: SliceNode | undefined = sliverPrefix === 'node' ? sliceData?.nodes.find((n) => n.name === sliverName) : undefined;
  const selectedNetwork: SliceNetwork | undefined = sliverPrefix === 'net' ? sliceData?.networks.find((n) => n.name === sliverName) : undefined;
  const facilityPortSlivers = getFacilityPortSlivers(sliceData);
  const selectedFP: FabricFacilityPortSliver | undefined = sliverPrefix === 'fp' ? facilityPortSlivers.find((f) => f.name === sliverName) : undefined;
  const selectedPM: SlicePortMirror | undefined = sliverPrefix === 'pm' ? (sliceData?.port_mirrors ?? []).find((p) => p.name === sliverName) : undefined;
  const selectedChi = sliverPrefix === 'chi' ? (sliceData?.chameleon_nodes ?? []).find((c) => c.name === sliverName) : undefined;

  // Determine if slice has site groups (from template)
  const hasSiteGroups = sliceData?.nodes.some(n => n.site_group) ?? false;
  const isDraft = sliceData?.state === 'Draft';
  const isTerminal = sliceData?.state !== undefined && ['Dead', 'Closing', 'StableError'].includes(sliceData.state);
  // Another project member's slice: shown for viewing and SSH only.
  const readOnly = !!sliceData?.read_only;
  const isActive = !readOnly && sliceData?.state !== undefined && ['StableOK', 'Active', 'ModifyOK'].includes(sliceData.state);
  const handleRunBootConfig = () => {
    if (!sliceName) return;
    if (onRunBootConfig) {
      onRunBootConfig();
    }
  };

  const [remapping, setRemapping] = useState(false);

  const handleRemapSites = async () => {
    setRemapping(true);
    setError('');
    try {
      const result = await api.resolveSites(sliceName, {}, true);
      onSliceUpdated(result);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setRemapping(false);
    }
  };

  const apiCall = async (fn: () => Promise<SliceData>) => {
    setLoading(true);
    setError('');
    try {
      const result = await fn();
      onSliceUpdated(result);
      return result;
    } catch (e: any) {
      setError(e.message);
      return null;
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="editor-panel" data-testid="editor-panel" data-view-context={viewContext || 'composite'}>
      <div className="editor-header" {...(dragHandleProps || {})} data-testid="editor-panel-header">
        <span style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
          <span className="panel-drag-handle">{'\u283F'}</span>
          Editor
        </span>
        <button className="collapse-btn" onClick={(e) => { e.stopPropagation(); onCollapse(); }} title="Close panel" data-testid="editor-panel-close">
          {'\u2715'}
        </button>
      </div>

      {/* Top-level Experiment / FABRIC / Chameleon tab bar */}
      <div className="editor-top-tabs" data-testid="editor-tabs">
        <button className={editorTab === 'experiment' ? 'active' : ''} onClick={() => setEditorTab('experiment')} data-testid="editor-tab" data-editor-tab="experiment">{experimentLabel}</button>
        <button className={editorTab === 'fabric' ? 'active' : ''} onClick={() => setEditorTab('fabric')} data-testid="editor-tab" data-editor-tab="fabric">{fabricLabel}</button>
        {chameleonEnabled && viewContext !== 'fabric' && (
          <button className={`${editorTab === 'chameleon' ? 'active chameleon-tab-active' : ''}`} onClick={() => setEditorTab('chameleon')} data-testid="editor-tab" data-editor-tab="chameleon">Chameleon</button>
        )}
      </div>

      {/* ── Experiment tab (slice metadata) ── */}
      {editorTab === 'experiment' && (
        <div className="tab-content" data-testid="editor-tab-panel" data-editor-tab-panel="experiment">
          {error && <div style={{ color: 'var(--fabric-coral)', fontSize: 12, marginBottom: 8 }}>{error}</div>}

          {/* Slice info — name, UUID, state, dates */}
          {sliceData && (
            <div className="editor-slice-info" style={{ border: 'none', background: 'transparent', padding: '0 0 8px' }}>
              <span className="slice-info-name" title={sliceData.name}>{sliceData.name}</span>
              <span className={`slice-info-state state-${sliceData.state?.toLowerCase() || 'unknown'}`}>{sliceData.state || '\u2014'}</span>
              {sliceData.id && (
                <span className="slice-info-field" title={sliceData.id} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  UUID: {sliceData.id.slice(0, 8)}…
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      navigator.clipboard.writeText(sliceData.id!).then(() => {
                        const btn = e.currentTarget;
                        const prev = btn.textContent;
                        btn.textContent = '✓';
                        setTimeout(() => { btn.textContent = prev; }, 1200);
                      }).catch(() => {});
                    }}
                    title="Copy full UUID"
                    aria-label="Copy slice UUID"
                    style={{
                      background: 'transparent', border: '1px solid var(--fabric-border, #ccc)',
                      borderRadius: 3, padding: '0 4px', fontSize: 10, cursor: 'pointer',
                      lineHeight: '14px', color: 'inherit',
                    }}
                  >⧉</button>
                </span>
              )}
              {sliceData.lease_start && <span className="slice-info-field">Start: {new Date(sliceData.lease_start).toLocaleString()}</span>}
              {sliceData.lease_end && <span className="slice-info-field">Expires: {new Date(sliceData.lease_end).toLocaleString()}</span>}
            </div>
          )}

          {readOnly && sliceData && (
            <div className="editor-read-only-notice" data-testid="slice-read-only-notice">
              Owned by <strong>{sliceData.owner_email || 'another project member'}</strong>. This slice is
              read-only in LoomAI. Terminals, files and tunnels work only if the owner has added your
              slice public key to the VM.
            </div>
          )}

          {/* Lease renew (active slices) */}
          {isActive && sliceData && (
            <LeaseRenewSection sliceName={sliceName} leaseEnd={sliceData.lease_end} maxLeaseHours={sliceData.max_lease_hours} onSliceUpdated={onSliceUpdated} />
          )}

          {/* Run Boot Config (active slices) */}
          {isActive && (
            <div style={{ marginBottom: 12 }}>
              <Tooltip text="Run boot configuration (uploads, network config, commands) on all nodes">
                <button
                  className="site-mapping-auto-btn"
                  style={{ width: '100%', fontSize: 11, padding: '5px 0' }}
                  onClick={handleRunBootConfig}
                  disabled={bootRunning}
                >
                  {bootRunning ? '\u21BB Running...' : '\u25B6 Run Boot Config'}
                </button>
              </Tooltip>
            </div>
          )}

          {/* Auto-assign section — available for any draft with nodes */}
          {isDraft && sliceData && sliceData.nodes.length > 0 && (
            <div style={{ marginBottom: 12 }}>
              <div className="auto-assign-description">
                Automatically place each node on a FABRIC site and host with enough resources for your VMs.
              </div>
              <button
                className="site-mapping-auto-btn"
                style={{ width: '100%', fontSize: 11, padding: '5px 0' }}
                onClick={handleRemapSites}
                disabled={remapping || loading}
                data-help-id="editor.remap-sites"
              >
                {remapping ? 'Resolving...' : '\u21BB Auto-Assign Sites & Hosts'}
              </button>
            </div>
          )}

          {/* Per-slice SSH key selector */}
          {sliceName && keySets.length > 0 && (
            <div className="slice-key-select" style={{ border: 'none', padding: '0 0 8px' }}>
              <label>SSH Key:</label>
              <InAppSelect value={sliceKeyId} onChange={(e) => handleSliceKeyChange(e.target.value)}>
                <option value="">(default{keySets.find(k => k.is_default) ? `: ${keySets.find(k => k.is_default)!.name}` : ''})</option>
                {keySets.filter(k => !k.is_default).map((ks) => (
                  <option key={ks.name} value={ks.name}>{ks.name}</option>
                ))}
              </InAppSelect>
            </div>
          )}

          {/* Site Mapping (draft slices with @group tags) */}
          {hasSiteGroups && isDraft && sliceData && (
            <SiteMappingView
              sliceData={sliceData}
              sliceName={sliceName}
              sites={sites}
              loading={loading}
              onSliceUpdated={onSliceUpdated}
              setLoading={setLoading}
              setError={setError}
            />
          )}

          {/* Empty state when no slice loaded */}
          {!sliceData && (
            <div className="editor-empty">
              No slice loaded.
            </div>
          )}

        </div>
      )}

      {/* ── FABRIC tab (VMs, networks, components) ── */}
      {editorTab === 'fabric' && (
        <>
          {/* Sliver selector + Add button */}
          <div className="editor-sliver-bar" data-help-id="editor.sliver-selector" data-testid="fabric-sliver-bar">
            <SliverComboBox
              sliceData={sliceData}
              selectedSliverKey={selectedSliverKey}
              onSelect={handleSliverSelect}
              errorMessages={sliceData?.error_messages}
              tabFilter="fabric"
            />
            {!isTerminal && !readOnly && <AddSliverMenu onSelect={handleAddSelect} visibleTypes={['node', 'l2network', 'l3network', 'facility-port', 'port-mirror']} />}
          </div>

          <div className="tab-content" data-testid="editor-tab-panel" data-editor-tab-panel="fabric">
            {error && <div style={{ color: 'var(--fabric-coral)', fontSize: 12, marginBottom: 8 }}>{error}</div>}

            {/* Add mode forms */}
            {addMode === 'node' && (
              <NodeForm
                mode="add"
                sites={sites}
                images={images}
                componentModels={componentModels}
                sliceName={sliceName}
                loading={loading}
                sliceData={sliceData}
                vmTemplates={vmTemplates}
                onSubmit={async (data) => {
                  if (viewContext === 'composite') {
                    // Federated view: editing happens in the testbed views, not here.
                    return;
                  } else {
                    let result = await apiCall(() => api.addNode(sliceName, data));
                    if (result) {
                      if (data._pendingComponents?.length) {
                        for (const comp of data._pendingComponents) {
                          try {
                            result = await apiCall(() => api.addComponent(sliceName, data.name, comp)) || result;
                          } catch { /* ignore */ }
                        }
                      }
                      if (data._pendingBootConfig) {
                        try {
                          await api.saveBootConfig(sliceName, data.name, data._pendingBootConfig);
                        } catch { /* ignore */ }
                      }
                      setSelectedSliverKey(`node:${data.name}`);
                      setAddMode(null);
                    }
                  }
                }}
              />
            )}
            {addMode === 'l2network' && (
              <NetworkForm
                mode="add"
                defaultLayer="L2"
                sliceData={sliceData}
                sliceName={sliceName}
                loading={loading}
                sites={sites}
                onSubmit={async (data) => {
                  const result = await apiCall(() => api.addNetwork(sliceName, data));
                  if (result) {
                    setSelectedSliverKey(`net:${data.name}`);
                    setAddMode(null);
                  }
                }}
              />
            )}
            {addMode === 'l3network' && (
              <NetworkForm
                mode="add"
                defaultLayer="L3"
                sliceData={sliceData}
                sliceName={sliceName}
                loading={loading}
                sites={sites}
                onSubmit={async (data) => {
                  const result = await apiCall(() => api.addNetwork(sliceName, data));
                  if (result) {
                    setSelectedSliverKey(`net:${data.name}`);
                    setAddMode(null);
                  }
                }}
              />
            )}
            {addMode === 'facility-port' && (
              <FacilityPortForm
                mode="add"
                sites={sites}
                sliceName={sliceName}
                loading={loading}
                sliceData={sliceData}
                facilityPorts={facilityPorts}
                onSubmit={async (data) => {
                  const result = await apiCall(() => api.addFacilityPort(sliceName, data));
                  if (result) {
                    setSelectedSliverKey(`fp:${data.name}`);
                    setAddMode(null);
                  }
                }}
              />
            )}
            {addMode === 'port-mirror' && (
              <PortMirrorForm
                sliceData={sliceData}
                loading={loading}
                onSubmit={async (data) => {
                  const result = await apiCall(() => api.addPortMirror(sliceName, data));
                  if (result) {
                    setSelectedSliverKey(`pm:${data.name}`);
                    setAddMode(null);
                  }
                }}
              />
            )}
            {/* Chameleon node forms moved to Chameleon tab */}

            {/* Edit mode: selected node */}
            {!addMode && selectedNode && (
              <NodeForm
                key={`edit-node-${selectedNode.name}`}
                mode="edit"
                node={selectedNode}
                sites={sites}
                images={images}
                componentModels={componentModels}
                sliceName={sliceName}
                loading={loading}
                sliceData={sliceData}
                vmTemplates={vmTemplates}
                onSubmit={async (data) => {
                  await apiCall(() => api.updateNode(sliceName, selectedNode.name, data));
                }}
                onDelete={async () => {
                  if (!await confirmDialog(`Delete FABRIC node "${selectedNode.name}" and its attached components/interfaces from this slice?`, {
                    title: 'Delete FABRIC Node',
                    confirmLabel: 'Delete',
                    tone: 'danger',
                  })) return;
                  await apiCall(() => api.removeNode(sliceName, selectedNode.name));
                  setSelectedSliverKey('');
                }}
                onAddComponent={async (compData) => {
                  await apiCall(() => api.addComponent(sliceName, selectedNode.name, compData));
                }}
                onDeleteComponent={async (compName) => {
                  if (!await confirmDialog(`Delete component "${compName}" from node "${selectedNode.name}"? Attached network links using this component will be removed.`, {
                    title: 'Delete Component',
                    confirmLabel: 'Delete',
                    tone: 'danger',
                  })) return;
                  await apiCall(() => api.removeComponent(sliceName, selectedNode.name, compName));
                }}
                onAddFabnet={async (netType) => {
                  const result = await apiCall(() => api.addFabnetToNode(sliceName, selectedNode.name, netType));
                  if (result) setSelectedSliverKey(`node:${selectedNode.name}`);
                }}
                onSaveVmTemplate={onSaveVmTemplate ? (nodeName) => onSaveVmTemplate(nodeName) : undefined}
              />
            )}

            {/* Edit mode: selected network */}
            {!addMode && selectedNetwork && (
              <NetworkReadOnlyView
                network={selectedNetwork}
                sliceData={sliceData}
                loading={loading}
                isDraft={isDraft}
                sliceName={sliceName}
                sites={sites}
                onSliceUpdated={onSliceUpdated}
                onDelete={async () => {
                  const ifaceCount = selectedNetwork.interfaces.length;
                  if (!await confirmDialog(`Delete network "${selectedNetwork.name}"${ifaceCount ? ` and detach ${ifaceCount} interface${ifaceCount === 1 ? '' : 's'}` : ''}?`, {
                    title: 'Delete Network',
                    confirmLabel: 'Delete',
                    tone: 'danger',
                  })) return;
                  await apiCall(() => api.removeNetwork(sliceName, selectedNetwork.name));
                  setSelectedSliverKey('');
                }}
              />
            )}

            {/* Edit mode: selected facility port */}
            {!addMode && selectedFP && (
              <FacilityPortReadOnlyView
                fp={selectedFP}
                sliceName={sliceName}
                sliceData={sliceData}
                loading={loading}
                onUpdate={async (data) => {
                  await apiCall(() => api.updateFacilityPort(sliceName, selectedFP.name, data));
                }}
                onDelete={async () => {
                  if (!await confirmDialog(`Delete facility port "${selectedFP.name}" from this slice? Connected network links will be removed.`, {
                    title: 'Delete Facility Port',
                    confirmLabel: 'Delete',
                    tone: 'danger',
                  })) return;
                  await apiCall(() => api.removeFacilityPort(sliceName, selectedFP.name));
                  setSelectedSliverKey('');
                }}
              />
            )}

            {/* Edit mode: selected port mirror */}
            {!addMode && selectedPM && (
              <PortMirrorReadOnlyView
                pm={selectedPM}
                sliceData={sliceData}
                loading={loading}
                onUpdate={async (data) => {
                  await apiCall(() => api.updatePortMirror(sliceName, selectedPM.name, data));
                }}
                onDelete={async () => {
                  if (!await confirmDialog(`Delete port mirror "${selectedPM.name}"?`, {
                    title: 'Delete Port Mirror',
                    confirmLabel: 'Delete',
                    tone: 'danger',
                  })) return;
                  await apiCall(() => api.removePortMirror(sliceName, selectedPM.name));
                  setSelectedSliverKey('');
                }}
              />
            )}

            {/* Nothing selected, no add mode */}
            {!addMode && !selectedNode && !selectedNetwork && !selectedFP && !selectedPM && (
              <div className="editor-empty">
                Select a FABRIC resource to edit, or click <strong>+</strong> to add one.
              </div>
            )}
          </div>
        </>
      )}

      {/* ── Chameleon tab (bare-metal servers, networks) ── */}
      {editorTab === 'chameleon' && chameleonEnabled && (
        <>
          <div className="editor-sliver-bar" data-testid="chameleon-sliver-bar">
            <SliverComboBox
              sliceData={sliceData}
              selectedSliverKey={selectedSliverKey}
              onSelect={handleSliverSelect}
              errorMessages={sliceData?.error_messages}
              tabFilter="chameleon"
            />
            {!isTerminal && !readOnly && <AddSliverMenu onSelect={handleAddSelect} visibleTypes={['chameleon-node', 'chameleon-network', 'chameleon-floating-ip']} chameleonEnabled />}
          </div>
          <div className="tab-content" data-testid="editor-tab-panel" data-editor-tab-panel="chameleon">
            {error && <div style={{ color: 'var(--fabric-coral)', fontSize: 12, marginBottom: 8 }}>{error}</div>}

            {addMode === 'chameleon-node' && (
              <div className="editor-form" data-testid="chameleon-node-form">
                <h4 style={{ margin: '0 0 8px' }}>Add Chameleon Node</h4>
                {error && <div style={{ color: 'var(--fabric-coral)', fontSize: 12, marginBottom: 8 }}>{error}</div>}
                <label className="editor-label">Site</label>
                <InAppSelect className="editor-select" value={chiSite} onChange={e => { setChiSite(e.target.value); setChiNodeType(''); setChiImage(''); }}>
                  <option value="">-- Select Site --</option>
                  {(chameleonSites || []).filter(s => s.configured).map(s => (
                    <option key={s.name} value={s.name}>{s.name}</option>
                  ))}
                </InAppSelect>
                <label className="editor-label">Node Type</label>
                <InAppSelect className="editor-select" value={chiNodeType} onChange={e => setChiNodeType(e.target.value)} disabled={!chiSite || chiNodeTypesLoading}>
                  <option value="">{chiNodeTypesLoading ? 'Loading...' : '-- Select --'}</option>
                  {chiNodeTypes.map(nt => (
                    <option key={nt.node_type} value={nt.node_type}>{nt.node_type} ({nt.reservable ?? '?'}/{nt.total ?? '?'} avail)</option>
                  ))}
                </InAppSelect>
                <label className="editor-label">Image</label>
                <InAppSelect className="editor-select" value={chiImage} onChange={e => setChiImage(e.target.value)} disabled={!chiSite || chiImagesLoading}>
                  <option value="">{chiImagesLoading ? 'Loading...' : '-- Select --'}</option>
                  {chiImages.map(img => (
                    <option key={img.id} value={img.id}>{img.name}</option>
                  ))}
                </InAppSelect>
                <label className="editor-label">Connection to FABRIC</label>
                <div style={{ display: 'flex', gap: 12, fontSize: 12, marginBottom: 8 }}>
                  <label style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                    <input type="radio" name="chi-conn-tab" value="fabnet_v4" checked={chiConnType === 'fabnet_v4'} onChange={() => setChiConnType('fabnet_v4')} />
                    FABnet v4
                  </label>
                  <label style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                    <input type="radio" name="chi-conn-tab" value="l2_stitch" checked={chiConnType === 'l2_stitch'} onChange={() => setChiConnType('l2_stitch')} />
                    L2 Stitch
                  </label>
                </div>
                {chiConnType === 'l2_stitch' && (
                  <>
                    <label className="editor-label">FABRIC Facility Port Site</label>
                    <InAppSelect className="editor-select" value={chiVlanFabricSite} onChange={e => setChiVlanFabricSite(e.target.value)}>
                      <option value="">-- Select FABRIC site --</option>
                      {sites.map(s => <option key={s.name} value={s.name}>{s.name}</option>)}
                    </InAppSelect>
                    <div style={{ display: 'flex', gap: 8, marginTop: 4, alignItems: 'center' }}>
                      <button className="btn" disabled={!chiVlanFabricSite || !chiSite || chiVlanNegotiating}
                        onClick={async () => {
                          setChiVlanNegotiating(true);
                          try {
                            const result = await api.negotiateChameleonVlan(chiVlanFabricSite, chiSite);
                            setChiVlanResult(result);
                            if (result.suggested_vlan) setChiVlan(String(result.suggested_vlan));
                          } catch (e: any) { setChiVlanResult({ suggested_vlan: null, error: e.message }); }
                          finally { setChiVlanNegotiating(false); }
                        }}
                      >
                        {chiVlanNegotiating ? 'Negotiating...' : 'Negotiate VLAN'}
                      </button>
                      {chiVlanResult && (
                        chiVlanResult.suggested_vlan
                          ? <span style={{ fontSize: 11, color: '#008e7a' }}>Suggested: VLAN {chiVlanResult.suggested_vlan}</span>
                          : <span style={{ fontSize: 11, color: '#e25241' }}>{chiVlanResult.error || 'No common VLANs'}</span>
                      )}
                    </div>
                    <label className="editor-label">VLAN</label>
                    <input className="editor-input" type="number" value={chiVlan} onChange={e => setChiVlan(e.target.value)} placeholder="VLAN ID" />
                  </>
                )}
                <button className="btn" disabled={!chiSite || !chiNodeType || !chiImage || addingChiNode} onClick={handleAddChameleonNode}>
                  {addingChiNode ? 'Adding...' : 'Add Chameleon Node'}
                </button>
              </div>
            )}

            {addMode === 'chameleon-network' && (
              <div className="editor-form">
                <h4 style={{ margin: '0 0 8px' }}>Add Chameleon Network</h4>
                <label className="editor-label">Name</label>
                <input className="editor-input" value={chiNetName} onChange={e => setChiNetName(e.target.value)} placeholder="my-network" />
                <label className="editor-label">CIDR (optional)</label>
                <input className="editor-input" value={chiNetCidr} onChange={e => setChiNetCidr(e.target.value)} placeholder="192.168.1.0/24" />
                <button className="btn" disabled={!chiNetName || !chiSite} onClick={handleAddChameleonNetwork}>
                  Add Network
                </button>
                {chiNetworks.length > 0 && (
                  <div style={{ fontSize: 11, marginTop: 8, color: 'var(--fabric-text-muted)' }}>
                    <strong>Pending networks:</strong>
                    {chiNetworks.map((n, i) => (
                      <div key={i} style={{ display: 'flex', alignItems: 'center', gap: 4, marginTop: 2 }}>
                        <span>{n.name} ({n.cidr})</span>
                        <button style={{ background: 'none', border: 'none', color: '#b00020', cursor: 'pointer', fontSize: 11, padding: 0 }}
                          onClick={() => setChiNetworks(prev => prev.filter((_, j) => j !== i))}>remove</button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {addMode === 'chameleon-floating-ip' && (
              <div className="editor-form">
                <h4 style={{ margin: '0 0 8px' }}>Add Floating IP Reservation</h4>
                <p style={{ fontSize: 11, color: 'var(--fabric-text-muted)', margin: '0 0 8px' }}>
                  Reserve a floating IP for a Chameleon node. Select which node should receive it.
                </p>
                <label className="editor-label">Node</label>
                <InAppSelect className="editor-select" value={chiFloatingIpNode} onChange={e => setChiFloatingIpNode(e.target.value)}>
                  <option value="">-- Select node --</option>
                  {(sliceData?.chameleon_nodes || []).map(n => (
                    <option key={n.name} value={n.name}>{n.name}</option>
                  ))}
                </InAppSelect>
                <button className="btn" disabled={!chiFloatingIpNode} onClick={handleAddChameleonFloatingIp}>
                  Add Floating IP
                </button>
                {chiFloatingIps.length > 0 && (
                  <div style={{ fontSize: 11, marginTop: 8, color: 'var(--fabric-text-muted)' }}>
                    <strong>Pending floating IPs:</strong>
                    {chiFloatingIps.map((node, i) => (
                      <div key={i} style={{ display: 'flex', alignItems: 'center', gap: 4, marginTop: 2 }}>
                        <span>{node}</span>
                        <button style={{ background: 'none', border: 'none', color: '#b00020', cursor: 'pointer', fontSize: 11, padding: 0 }}
                          onClick={async () => {
                            if (sliceName) {
                              try {
                                await api.updateChameleonSliceNode(sliceName, node, { floating_ip: false });
                              } catch { /* ignore */ }
                            }
                            setChiFloatingIps(prev => prev.filter((_, j) => j !== i));
                          }}>remove</button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {!addMode && selectedChi && (
              <div className="editor-form">
                <h4 style={{ margin: '0 0 8px' }}>Chameleon Node</h4>
                <div style={{ fontSize: 12, display: 'flex', flexDirection: 'column', gap: 4 }}>
                  <div><strong>Name:</strong> {selectedChi.name}</div>
                  <div><strong>Site:</strong> {selectedChi.site}</div>
                  <div><strong>Node Type:</strong> {selectedChi.node_type}</div>
                  <div><strong>Connection:</strong> {selectedChi.connection_type === 'fabnet_v4' ? 'FABnet v4' : selectedChi.connection_type === 'l2_stitch' ? 'L2 Stitch' : selectedChi.connection_type || 'N/A'}</div>
                  <div><strong>Status:</strong> {selectedChi.status || 'draft'}</div>
                  {selectedChi.image_id && <div><strong>Image:</strong> {selectedChi.image_id}</div>}
                </div>
                <button className="btn" style={{ marginTop: 8, color: '#b00020', borderColor: '#b00020' }}
                  onClick={async () => {
                    if (!await confirmDialog(`Delete Chameleon node "${selectedChi.name}"?`, {
                      title: 'Delete Chameleon Node',
                      confirmLabel: 'Delete',
                      tone: 'danger',
                    })) return;
                    try {
                      await api.removeChameleonSliceNode(sliceName, selectedChi.name);
                      try {
                        const updated = await api.getSlice(sliceName);
                        onSliceUpdated(updated);
                      } catch {
                        const chiNodes = await api.getChameleonSliceNodes(sliceName);
                        if (sliceData) onSliceUpdated({ ...sliceData, chameleon_nodes: chiNodes as any });
                      }
                      setSelectedSliverKey('');
                    } catch (err: any) { setError(err.message || 'Failed to delete'); }
                  }}
                >Delete Node</button>
              </div>
            )}

            {!addMode && !selectedChi && (
              <div className="editor-empty">
                Add Chameleon bare-metal nodes to your experiment. Click <strong>+</strong> to add a node.
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
});


// --- Lease Renew Section ---
const HOUR_MS = 3600 * 1000;

// datetime-local renders its value as local wall-clock time, so build the
// string from local fields rather than from the UTC ISO form.
function toLocalInputValue(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// fetchJson throws "API error <status>: <body>"; surface the backend's
// structured detail.message instead of the raw JSON.
function renewErrorMessage(e: unknown): string {
  const raw = e instanceof Error ? e.message : String(e);
  const match = raw.match(/^API error \d+: ([\s\S]*)$/);
  if (!match) return raw;
  try {
    const detail = JSON.parse(match[1])?.detail;
    if (typeof detail === 'string') return detail;
    if (detail && typeof detail.message === 'string') return detail.message;
  } catch {
    // Body was not JSON; fall through to the raw text.
  }
  return match[1] || raw;
}

function LeaseRenewSection({ sliceName, leaseEnd, maxLeaseHours, onSliceUpdated }: {
  sliceName: string;
  leaseEnd: string;
  maxLeaseHours?: number;
  onSliceUpdated: (data: SliceData) => void;
}) {
  const leaseEndDate = leaseEnd ? new Date(leaseEnd) : null;
  const currentEnd = leaseEndDate && !isNaN(leaseEndDate.getTime()) ? leaseEndDate : null;
  // The cap is measured from now, so recompute it on every render.
  const policyEnd = maxLeaseHours ? new Date(Date.now() + maxLeaseHours * HOUR_MS) : null;
  // FABRIC cannot shorten a lease, so once the current end reaches the cap
  // there is nothing the policy lets us renew until time catches up.
  const atPolicyLimit = !!(policyEnd && currentEnd && currentEnd.getTime() >= policyEnd.getTime() - 60 * 1000);
  const renewableAt = atPolicyLimit && currentEnd && maxLeaseHours
    ? new Date(currentEnd.getTime() - maxLeaseHours * HOUR_MS)
    : null;

  const defaultDate = (() => {
    if (!currentEnd) return '';
    let d = new Date(currentEnd.getTime() + 24 * HOUR_MS);
    if (policyEnd && d > policyEnd) d = policyEnd;
    return toLocalInputValue(d);
  })();
  const [renewDate, setRenewDate] = useState(defaultDate);
  const [renewLoading, setRenewLoading] = useState(false);
  const [renewError, setRenewError] = useState('');
  const [renewSuccess, setRenewSuccess] = useState('');

  const requested = renewDate ? new Date(renewDate) : null;
  const overPolicy = !!(policyEnd && requested && requested.getTime() > policyEnd.getTime() + 60 * 1000);
  const beforeCurrent = !!(currentEnd && requested && requested.getTime() < currentEnd.getTime() - 60 * 1000);
  const inputError = overPolicy && policyEnd
    ? `Policy allows at most ${maxLeaseHours} h from now (until ${policyEnd.toLocaleString()}).`
    : beforeCurrent
      ? 'FABRIC leases cannot be shortened; pick a date after the current expiry.'
      : '';

  const handleRenew = async () => {
    if (!renewDate || inputError) return;
    setRenewLoading(true);
    setRenewError('');
    setRenewSuccess('');
    try {
      // renewDate is local wall-clock time; send an absolute UTC instant.
      const result = await api.renewLease(sliceName, new Date(renewDate).toISOString());
      onSliceUpdated(result);
      // FABRIC grants whole-hour leases, so a renewal can already cover the
      // requested end, and the policy can clamp it - say so rather than
      // claiming a renewal that did not happen as asked.
      const notice = result.warnings?.find((w) =>
        (result.lease_unchanged && w.code === 'LEASE_ALREADY_COVERS_REQUEST') || w.code === 'LEASE_CLAMPED_TO_POLICY');
      setRenewSuccess(notice ? notice.message : 'Lease renewed successfully');
    } catch (e: unknown) {
      setRenewError(renewErrorMessage(e));
    } finally {
      setRenewLoading(false);
    }
  };

  if (atPolicyLimit) {
    return (
      <div className="lease-renew-section">
        <div className="editor-section-label">Renew Lease</div>
        <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)' }}>
          This lease already runs past the {maxLeaseHours} h lease policy, and FABRIC leases can&apos;t be shortened.
          {renewableAt && <> Renewal opens after {renewableAt.toLocaleString()}.</>}
        </div>
      </div>
    );
  }

  return (
    <div className="lease-renew-section">
      <div className="editor-section-label">Renew Lease</div>
      <div className="form-group" style={{ marginBottom: 8 }}>
        <label style={{ fontSize: 11, color: 'var(--fabric-text-muted)' }}>New end date:</label>
        <input
          type="datetime-local"
          value={renewDate}
          min={currentEnd ? toLocalInputValue(currentEnd) : undefined}
          max={policyEnd ? toLocalInputValue(policyEnd) : undefined}
          onChange={(e) => setRenewDate(e.target.value)}
          style={{ width: '100%', fontSize: 12, padding: '4px 6px' }}
        />
        {policyEnd && !inputError && (
          <div style={{ fontSize: 10, color: 'var(--fabric-text-muted)', marginTop: 2 }}>
            Policy limit: {maxLeaseHours} h from now ({policyEnd.toLocaleString()})
          </div>
        )}
        {inputError && <div style={{ color: 'var(--fabric-coral)', fontSize: 11, marginTop: 4 }}>{inputError}</div>}
      </div>
      <button
        className="site-mapping-auto-btn"
        style={{ width: '100%', fontSize: 11, padding: '5px 0' }}
        onClick={handleRenew}
        disabled={renewLoading || !renewDate || !!inputError}
      >
        {renewLoading ? 'Renewing...' : 'Renew Lease'}
      </button>
      {renewError && <div style={{ color: 'var(--fabric-coral)', fontSize: 11, marginTop: 4 }}>{renewError}</div>}
      {renewSuccess && <div style={{ color: 'var(--fabric-teal)', fontSize: 11, marginTop: 4 }}>{renewSuccess}</div>}
    </div>
  );
}


// --- Site Mapping View ---
function SiteMappingView({
  sliceData, sliceName, sites, loading, onSliceUpdated, setLoading, setError,
}: {
  sliceData: SliceData;
  sliceName: string;
  sites: SiteInfo[];
  loading: boolean;
  onSliceUpdated: (data: SliceData) => void;
  setLoading: (v: boolean) => void;
  setError: (v: string) => void;
}) {
  const [resolving, setResolving] = useState(false);
  const [localOverrides, setLocalOverrides] = useState<Record<string, string>>({});

  // Build group data from nodes
  const groupMap: Record<string, { nodes: SliceNode[]; totalCores: number; totalRam: number; totalDisk: number; currentSite: string }> = {};
  for (const node of sliceData.nodes) {
    const grp = node.site_group;
    if (!grp) continue;
    if (!groupMap[grp]) {
      groupMap[grp] = { nodes: [], totalCores: 0, totalRam: 0, totalDisk: 0, currentSite: node.site };
    }
    groupMap[grp].nodes.push(node);
    groupMap[grp].totalCores += node.cores;
    groupMap[grp].totalRam += node.ram;
    groupMap[grp].totalDisk += node.disk;
    groupMap[grp].currentSite = node.site; // all nodes in group share same site
  }

  const groups = Object.entries(groupMap).sort((a, b) => a[0].localeCompare(b[0]));
  const activeSites = sites.filter(s => s.state === 'Active');

  const handleGroupSiteChange = async (group: string, newSite: string) => {
    const newOverrides = { ...localOverrides, [group]: newSite };
    setLocalOverrides(newOverrides);
    // Apply immediately
    setResolving(true);
    setError('');
    try {
      const result = await api.resolveSites(sliceName, newOverrides);
      onSliceUpdated(result);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setResolving(false);
    }
  };

  const handleAutoAssign = async () => {
    setResolving(true);
    setError('');
    try {
      // Pass only the manually overridden groups; everything else re-resolves
      const result = await api.resolveSites(sliceName, localOverrides);
      onSliceUpdated(result);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setResolving(false);
    }
  };

  const handleResetOverrides = async () => {
    setLocalOverrides({});
    setResolving(true);
    setError('');
    try {
      const result = await api.resolveSites(sliceName, {});
      onSliceUpdated(result);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setResolving(false);
    }
  };

  if (groups.length === 0) {
    return <div className="editor-empty">No site groups in this slice.</div>;
  }

  return (
    <div className="site-mapping-section">
      <div className="site-mapping-header">
        <span className="site-mapping-title">Site Mapping</span>
        <div style={{ display: 'flex', gap: 4 }}>
          {Object.keys(localOverrides).length > 0 && (
            <Tooltip text="Clear all manual site overrides and re-resolve every group using live resource availability">
              <button
                className="site-mapping-auto-btn"
                onClick={handleResetOverrides}
                disabled={resolving}
                style={{ background: 'transparent', color: 'var(--fabric-text-muted)', borderColor: 'var(--fabric-border)' }}
              >
                Reset
              </button>
            </Tooltip>
          )}
          <Tooltip text="Re-resolve site assignments using current resource availability. Pinned groups keep their assigned site.">
            <button
              className="site-mapping-auto-btn"
              onClick={handleAutoAssign}
              disabled={resolving}
              data-help-id="editor.auto-assign"
            >
              {resolving ? 'Resolving...' : 'Auto-Assign'}
            </button>
          </Tooltip>
        </div>
      </div>

      <div className="site-mapping-list">
        {groups.map(([group, info]) => {
          const currentSite = info.currentSite;
          const siteInfo = sites.find(s => s.name === currentSite);
          const insufficientResources = siteInfo && (
            siteInfo.cores_available < info.totalCores ||
            siteInfo.ram_available < info.totalRam ||
            siteInfo.disk_available < info.totalDisk
          );

          return (
            <div key={group} className={`site-mapping-row${insufficientResources ? ' warning' : ''}`}>
              <div className="site-mapping-group-header">
                <span className="site-mapping-group-tag">{group}</span>
                <span className="site-mapping-node-count">{info.nodes.length} node{info.nodes.length !== 1 ? 's' : ''}</span>
                {localOverrides[group] && (
                  <span style={{ fontSize: 9, color: 'var(--fabric-orange)', fontWeight: 600 }}>PINNED</span>
                )}
              </div>
              <div className="site-mapping-resources">
                {info.totalCores} cores, {info.totalRam} GB RAM, {info.totalDisk} GB disk
              </div>
              <div className="site-mapping-select-row">
                <InAppSelect
                  value={currentSite || ''}
                  onChange={(e) => handleGroupSiteChange(group, e.target.value)}
                  disabled={resolving}
                >
                  {!currentSite && (
                    <option value="" disabled>-- Not assigned --</option>
                  )}
                  {activeSites.map(s => (
                    <option key={s.name} value={s.name}>
                      {s.name} ({s.cores_available}c / {s.ram_available}G)
                    </option>
                  ))}
                </InAppSelect>
              </div>
              {insufficientResources && (
                <div className="site-mapping-warning">
                  {'\u26A0'} Site may lack sufficient resources for this group
                </div>
              )}
              <div className="site-mapping-nodes-list">
                {info.nodes.map(n => n.name).join(', ')}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}


// --- Feasibility helpers ---

/** Sum cores/ram/disk of other nodes at the same site (excluding `excludeNodeName`). */
function siblingUsageAtSite(sliceData: SliceData | null | undefined, siteName: string, excludeNodeName?: string): { cores: number; ram: number; disk: number } {
  if (!sliceData) return { cores: 0, ram: 0, disk: 0 };
  let cores = 0, ram = 0, disk = 0;
  for (const n of sliceData.nodes) {
    if (n.name === excludeNodeName) continue;
    if (n.site === siteName) {
      cores += n.cores; ram += n.ram; disk += n.disk;
    }
  }
  return { cores, ram, disk };
}

/** Sum cores/ram/disk of other nodes at the same host (excluding `excludeNodeName`). */
function siblingUsageAtHost(sliceData: SliceData | null | undefined, hostName: string, excludeNodeName?: string): { cores: number; ram: number; disk: number } {
  if (!sliceData) return { cores: 0, ram: 0, disk: 0 };
  let cores = 0, ram = 0, disk = 0;
  for (const n of sliceData.nodes) {
    if (n.name === excludeNodeName) continue;
    if (n.host === hostName) {
      cores += n.cores; ram += n.ram; disk += n.disk;
    }
  }
  return { cores, ram, disk };
}

/** Check if a site can fit the given resource needs after subtracting sibling usage. */
function siteCanFit(site: SiteInfo, cores: number, ram: number, disk: number, sibling: { cores: number; ram: number; disk: number }): boolean {
  return (site.cores_available - sibling.cores) >= cores &&
         (site.ram_available - sibling.ram) >= ram &&
         (site.disk_available - sibling.disk) >= disk;
}

/** Check if a host can fit the given resource needs after subtracting sibling usage. */
function hostCanFit(host: HostInfo, cores: number, ram: number, disk: number, sibling: { cores: number; ram: number; disk: number }): boolean {
  return (host.cores_available - sibling.cores) >= cores &&
         (host.ram_available - sibling.ram) >= ram &&
         (host.disk_available - sibling.disk) >= disk;
}

// --- Host ComboBox ---

function HostComboBox({ hosts, hostsLoading, value, onChange, disabled, cores, ram, disk, sliceData, excludeNodeName }: {
  hosts: HostInfo[];
  hostsLoading: boolean;
  value: string;
  onChange: (host: string) => void;
  disabled?: boolean;
  cores: number;
  ram: number;
  disk: number;
  sliceData?: SliceData | null;
  excludeNodeName?: string;
}) {
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState('');
  const ref = useRef<HTMLDivElement>(null);

  // Close on outside click
  useEffect(() => {
    if (!open) return;
    const handler = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, [open]);

  const filtered = hosts.filter(h => !filter || h.name.toLowerCase().includes(filter.toLowerCase()));
  const selectedHost = hosts.find(h => h.name === value);

  return (
    <div className="host-combo" ref={ref}>
      <div
        className={`host-combo-input${disabled ? ' disabled' : ''}`}
        onClick={() => { if (!disabled) { setOpen(!open); setFilter(''); } }}
      >
        {open && !disabled ? (
          <input
            className="host-combo-filter"
            autoFocus
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            onClick={(e) => e.stopPropagation()}
            placeholder="Filter hosts..."
          />
        ) : value ? (
          <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {value}
            {selectedHost && (() => {
              const sib = siblingUsageAtHost(sliceData, value, excludeNodeName);
              const fits = hostCanFit(selectedHost, cores, ram, disk, sib);
              return <span className={fits ? 'feasibility-ok' : 'feasibility-warn'}> {fits ? '\u2713' : '\u26A0'}</span>;
            })()}
          </span>
        ) : (
          <span className="host-combo-placeholder">
            {disabled ? 'Select a site first' : hostsLoading ? 'Loading...' : 'Any host (auto)'}
          </span>
        )}
        <span className="host-combo-arrow">{'\u25BC'}</span>
      </div>
      {open && !disabled && (
        <div className="host-combo-dropdown">
          {/* Auto option */}
          <div
            className={`host-combo-option${!value ? ' selected' : ''}`}
            onClick={() => { onChange(''); setOpen(false); }}
          >
            <span className="host-combo-opt-name" style={{ fontStyle: 'italic' }}>Any host (auto)</span>
          </div>
          {hostsLoading ? (
            <div className="host-combo-empty">Loading hosts...</div>
          ) : filtered.length === 0 ? (
            <div className="host-combo-empty">No hosts found</div>
          ) : filtered.map(h => {
            const sib = siblingUsageAtHost(sliceData, h.name, excludeNodeName);
            const adjCores = h.cores_available - sib.cores;
            const adjRam = h.ram_available - sib.ram;
            const adjDisk = h.disk_available - sib.disk;
            const fits = adjCores >= cores && adjRam >= ram && adjDisk >= disk;
            return (
              <div
                key={h.name}
                className={`host-combo-option${h.name === value ? ' selected' : ''}`}
                onClick={() => { onChange(h.name); setOpen(false); }}
              >
                <span className={fits ? 'feasibility-ok' : 'feasibility-warn'}>{fits ? '\u2713' : '\u26A0'}</span>
                <span className="host-combo-opt-name">{h.name}</span>
                <span className="host-combo-opt-resources">{adjCores}c / {adjRam}G / {adjDisk}G</span>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}


// --- Node Form (add + edit) ---
const MODIFIABLE_SLICE_STATES = new Set(['StableOK', 'ModifyOK']);

function NodeForm({
  mode, node, sites, images, componentModels, sliceName, loading,
  sliceData, vmTemplates = [], onSubmit, onDelete, onAddComponent, onDeleteComponent, onAddFabnet, onSaveVmTemplate,
}: {
  mode: 'add' | 'edit';
  node?: SliceNode;
  sites: SiteInfo[];
  images: string[];
  componentModels: ComponentModel[];
  sliceName: string;
  loading: boolean;
  sliceData?: SliceData | null;
  vmTemplates?: VMTemplateSummary[];
  onSubmit: (data: any) => void;
  onDelete?: () => void;
  onAddComponent?: (data: { name: string; model: string }) => void;
  onDeleteComponent?: (name: string) => void;
  onAddFabnet?: (netType: 'IPv4' | 'IPv6') => void;
  onSaveVmTemplate?: (nodeName: string) => void;
}) {
  // Pre-fill name for add mode
  const defaultName = mode === 'add' && sliceData
    ? nextName('vm', sliceData.nodes.map((n) => n.name))
    : (node?.name ?? '');
  const [name, setName] = useState(defaultName);
  const [site, setSite] = useState(node?.site ?? 'auto');
  const [host, setHost] = useState(node?.host ?? '');
  const [hosts, setHosts] = useState<HostInfo[]>([]);
  const [hostsLoading, setHostsLoading] = useState(false);
  const [cores, setCores] = useState(node?.cores ?? 2);
  const [ram, setRam] = useState(node?.ram ?? 8);
  const [disk, setDisk] = useState(node?.disk ?? 10);
  const [image, setImage] = useState(node?.image ?? 'default_ubuntu_22');
  const [imageType, setImageType] = useState(node?.image_type || 'qcow2');
  const [username, setUsername] = useState(node?.username || '');
  const [instanceType, setInstanceType] = useState('');

  // Fetch hosts when site changes
  useEffect(() => {
    if (!site || site === 'auto') {
      setHosts([]);
      setHost('');
      return;
    }
    let cancelled = false;
    setHostsLoading(true);
    api.listSiteHosts(site).then(h => {
      if (!cancelled) { setHosts(h); setHostsLoading(false); }
    }).catch(() => {
      if (!cancelled) { setHosts([]); setHostsLoading(false); }
    });
    return () => { cancelled = true; };
  }, [site]);
  const [pendingBootConfig, setPendingBootConfig] = useState<BootConfig | null>(null);
  const [appliedTemplateName, setAppliedTemplateName] = useState('');

  // Component add sub-form — pre-fill based on model prefix and node's existing components
  const compPrefix = useCallback((model: string) => {
    const m = model.toLowerCase();
    if (m.includes('gpu')) return 'gpu';
    if (m.includes('fpga')) return 'fpga';
    if (m.includes('nvme')) return 'nvme';
    return 'nic';
  }, []);
  const [compModel, setCompModel] = useState('NIC_Basic');
  const existingCompNames = usedComponentNames(node);
  const [compName, setCompName] = useState(() => nextName(compPrefix('NIC_Basic'), existingCompNames));
  // Re-suggest when another node is selected or its components change (an
  // add, a refresh after submit), unless the name typed is still free.
  const existingCompKey = `${node?.name ?? ''}|${existingCompNames.join(',')}`;
  useEffect(() => {
    setCompName((current) => (current && !existingCompNames.includes(current)
      ? current
      : nextName(compPrefix(compModel), existingCompNames)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [existingCompKey]);

  // Components to add with node in add mode
  const [pendingComponents, setPendingComponents] = useState<Array<{ name: string; model: string }>>([]);

  const handleImageSelect = useCallback(async (newImage: string, vmTemplate?: VMTemplateSummary) => {
    setImage(newImage);
    if (vmTemplate) {
      // Fetch full detail to get boot_config + node properties (cores, ram, disk, site, components)
      try {
        let bootConfig: import('../types/fabric').BootConfig | undefined;
        let detail: import('../types/fabric').VMTemplateDetail | undefined;
        if (vmTemplate.variant_count > 0) {
          const variant = await api.getVmTemplateVariant(vmTemplate.dir_name, newImage);
          bootConfig = variant.boot_config;
          // Also fetch full detail for node-level properties
          detail = await api.getVmTemplate(vmTemplate.dir_name);
        } else {
          detail = await api.getVmTemplate(vmTemplate.dir_name);
          bootConfig = detail.boot_config;
        }
        // Apply node-level properties from the template
        if (detail) {
          if (detail.cores) setCores(detail.cores);
          if (detail.ram) setRam(detail.ram);
          if (detail.disk) setDisk(detail.disk);
          if (detail.site) setSite(detail.site);
          if (mode === 'add' && detail.components?.length) {
            const usedNames = [...existingCompNames];
            setPendingComponents(detail.components.map(c => {
              const n = nextName(compPrefix(c.model), usedNames);
              usedNames.push(n);
              return { name: n, model: c.model };
            }));
          }
        }
        if (bootConfig) {
          if (mode === 'add') {
            setPendingBootConfig(bootConfig);
            setAppliedTemplateName(vmTemplate.name);
          } else if (mode === 'edit' && node) {
            await api.saveBootConfig(sliceName, node.name, bootConfig);
            setAppliedTemplateName(vmTemplate.name);
          }
        }
      } catch { /* ignore */ }
    } else {
      setPendingBootConfig(null);
      setAppliedTemplateName('');
    }
  }, [mode, node, sliceName, existingCompNames, compPrefix]);

  // Sync when node changes
  useEffect(() => {
    if (mode === 'edit' && node) {
      setName(node.name);
      setSite(node.site || 'auto');
      setHost(node.host || '');
      setCores(node.cores);
      setRam(node.ram);
      setDisk(node.disk);
      setImage(node.image || 'default_ubuntu_22');
      setImageType(node.image_type || 'qcow2');
      setUsername(node.username || '');
      setInstanceType('');
    }
  }, [mode, node]);

  const isLocked = sliceData?.state !== undefined && sliceData.state !== 'Draft';
  const isNodeActive = node?.reservation_state === 'Active';
  // A provisioned VM cannot be resized or moved, but components and networks
  // can be added or removed; the change applies when the slice is submitted
  // again (a FABRIC modify). Another member's slice stays read-only.
  const canModify = isLocked && !sliceData?.read_only && MODIFIABLE_SLICE_STATES.has(sliceData?.state || '');
  const canManageKeys = isLocked && !sliceData?.read_only && !!sliceData?.id && !!node?.management_ip;
  const [sshKeyOpen, setSshKeyOpen] = useState(false);

  const [nodeTab, setNodeTab] = useState<'edit' | 'components' | 'boot'>('edit');

  // Reset tab when switching nodes or modes
  useEffect(() => {
    setNodeTab('edit');
  }, [node?.name, mode]);

  const fabnetButtons = onAddFabnet && node && (
    <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
      <Tooltip text="Attach FABNetv4 using FABlib's per-node helper. Best for multi-site routed connectivity.">
        <button disabled={loading} onClick={() => onAddFabnet('IPv4')} style={{ flex: 1 }}>
          Add FABNetv4
        </button>
      </Tooltip>
      <Tooltip text="Attach FABNetv6 using FABlib's per-node helper.">
        <button disabled={loading} onClick={() => onAddFabnet('IPv6')} style={{ flex: 1 }}>
          Add FABNetv6
        </button>
      </Tooltip>
    </div>
  );

  // --- Add mode: plain form, no tabs ---
  if (mode === 'add') {
    return (
      <>
        <div className="editor-section-label" data-testid="node-form-title">Add VM Node</div>

        <div className="form-group" data-help-id="editor.node.name">
          <label><Tooltip text="Unique name for this VM within the slice">Name</Tooltip></label>
          <input type="text" value={name} onChange={(e) => setName(e.target.value)} placeholder="node1" data-testid="node-name-input" />
        </div>
        <div className="form-group" data-help-id="editor.node.site">
          <label><Tooltip text="FABRIC site where the VM will be deployed">Site</Tooltip></label>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <InAppSelect value={site} onChange={(e) => { setSite(e.target.value); setHost(''); }} style={{ flex: 1 }} data-testid="node-site-select">
              <option value="auto">auto</option>
              {sites.filter(s => s.state === 'Active').map((s) => {
                const sib = siblingUsageAtSite(sliceData, s.name, node?.name);
                const fits = siteCanFit(s, cores, ram, disk, sib);
                const adjCores = s.cores_available - sib.cores;
                const adjRam = s.ram_available - sib.ram;
                return <option key={s.name} value={s.name}>{fits ? '\u2713' : '\u26A0'} {s.name} ({adjCores}c / {adjRam}G)</option>;
              })}
            </InAppSelect>
            {node?.site_group && (
              <span style={{ color: '#008e7a', fontSize: '0.85em', whiteSpace: 'nowrap' }} title="Co-location group from template">group: {node.site_group}</span>
            )}
          </div>
        </div>
        <div className="form-group" data-help-id="editor.node.host">
          <label><Tooltip text="Pin VM to a specific physical host, or leave as auto">Host</Tooltip></label>
          <HostComboBox
            hosts={hosts}
            hostsLoading={hostsLoading}
            value={host}
            onChange={setHost}
            disabled={!site || site === 'auto'}
            cores={cores}
            ram={ram}
            disk={disk}
            sliceData={sliceData}
            excludeNodeName={node?.name}
          />
        </div>
        <div className="form-group" data-help-id="editor.node.cores">
          <label><Tooltip text="CPU cores (1-64)">Cores</Tooltip> <span className="range-value">{cores}</span></label>
          <input type="range" min={1} max={64} value={cores} onChange={(e) => setCores(+e.target.value)} data-testid="node-cores-input" />
        </div>
        <div className="form-group" data-help-id="editor.node.ram">
          <label><Tooltip text="RAM in GB (2-256)">RAM (GB)</Tooltip> <span className="range-value">{ram}</span></label>
          <input type="range" min={2} max={256} value={ram} onChange={(e) => setRam(+e.target.value)} data-testid="node-ram-input" />
        </div>
        <div className="form-group" data-help-id="editor.node.disk">
          <label><Tooltip text="Root disk in GB (10-500)">Disk (GB)</Tooltip> <span className="range-value">{disk}</span></label>
          <input type="range" min={10} max={500} value={disk} onChange={(e) => setDisk(+e.target.value)} data-testid="node-disk-input" />
        </div>
        <div className="form-group" data-help-id="editor.node.image">
          <label><Tooltip text="OS image or VM template">Image</Tooltip></label>
          <ImageComboBox
            images={images}
            vmTemplates={vmTemplates}
            value={image}
            onSelect={handleImageSelect}
          />
        </div>
        {appliedTemplateName && (
          <div style={{ fontSize: 10, color: 'var(--fabric-teal)', marginTop: -4, marginBottom: 4, paddingLeft: 2 }}>
            VM template applied: {appliedTemplateName}
          </div>
        )}
        {/* Components section for add mode */}
        <div className="editor-section-divider" style={{ margin: '12px 0 8px' }} />
        <div className="editor-section-label">Components</div>

        {pendingComponents.length > 0 && (
          <div className="component-list" style={{ marginBottom: 8 }} data-testid="node-pending-components">
            {pendingComponents.map((comp, idx) => (
              <div
                key={idx}
                className="component-row"
                data-testid="node-pending-component-row"
                data-component-name={comp.name}
                data-component-model={comp.model}
              >
                <span className="component-row-name">{comp.name}</span>
                <span className="component-row-model">{comp.model}</span>
                <button
                  className="component-row-delete"
                  data-testid="node-pending-component-remove"
                  onClick={() => {
                    setPendingComponents(pendingComponents.filter((_, i) => i !== idx));
                  }}
                  title={`Remove ${comp.name}`}
                >
                  {'\u2715'}
                </button>
              </div>
            ))}
          </div>
        )}

        {componentModels.length > 0 && (
          <div className="form-group" data-help-id="editor.comp.model">
            <label><Tooltip text="Hardware type to attach">Add Component</Tooltip></label>
            <InAppSelect value={compModel} onChange={(e) => {
              setCompModel(e.target.value);
              const allNames = [...usedComponentNames(node), ...pendingComponents.map((c) => c.name)];
              setCompName(nextName(compPrefix(e.target.value), allNames));
            }} style={{ marginBottom: 4 }} data-testid="node-component-model-select">
              {componentModels.map((c) => (
                <option key={c.model} value={c.model}>{c.model} — {c.description}</option>
              ))}
            </InAppSelect>
            <div style={{ display: 'flex', gap: 4 }}>
              <input
                type="text"
                value={compName}
                onChange={(e) => setCompName(e.target.value)}
                placeholder="nic1"
                style={{ flex: 1 }}
                data-testid="node-component-name-input"
              />
              <button
                disabled={!compName}
                data-testid="node-component-add"
                onClick={() => {
                  setPendingComponents([...pendingComponents, { name: compName, model: compModel }]);
                  const allNames = [...usedComponentNames(node), ...pendingComponents.map((c) => c.name), compName];
                  setCompName(nextName(compPrefix(compModel), allNames));
                }}
              >
                Add
              </button>
            </div>
          </div>
        )}

        <div className="form-actions">
          <button
            className="primary"
            disabled={loading || !name || !sliceName}
            data-testid="node-submit"
            onClick={() => onSubmit({
              name,
              site,
              host: host || undefined,
              cores,
              ram,
              disk,
              image,
              _pendingBootConfig: pendingBootConfig,
              _pendingComponents: pendingComponents,
            })}
          >
            Add Node
          </button>
        </div>
      </>
    );
  }

  // --- Edit mode: tabbed UI ---
  return (
    <>
      <div className="editor-section-label">Node: {node?.name}</div>

      <div className="node-edit-tabs">
        <button className={nodeTab === 'edit' ? 'active' : ''} onClick={() => setNodeTab('edit')}>Edit</button>
        <button className={nodeTab === 'components' ? 'active' : ''} onClick={() => setNodeTab('components')}>
          Components{node && node.components.length > 0 ? ` (${node.components.length})` : ''}
        </button>
        <button className={nodeTab === 'boot' ? 'active' : ''} onClick={() => setNodeTab('boot')} data-help-id="editor.boot-config">Boot Config</button>
      </div>

      {/* Edit tab */}
      {nodeTab === 'edit' && (
        <>
          {isLocked ? (
            <>
              <div className="readonly-field">
                <span className="readonly-label">Name</span>
                <span className="readonly-value">{node?.name}</span>
              </div>
              <div className="readonly-field">
                <span className="readonly-label">Site</span>
                <span className="readonly-value">{node?.site || 'auto'}</span>
              </div>
              {node?.host && (
                <div className="readonly-field">
                  <span className="readonly-label">Host</span>
                  <span className="readonly-value">{node.host}</span>
                </div>
              )}
              <div className="readonly-field">
                <span className="readonly-label">Cores</span>
                <span className="readonly-value">{node?.cores}</span>
              </div>
              <div className="readonly-field">
                <span className="readonly-label">RAM</span>
                <span className="readonly-value">{node?.ram} GB</span>
              </div>
              <div className="readonly-field">
                <span className="readonly-label">Disk</span>
                <span className="readonly-value">{node?.disk} GB</span>
              </div>
              <div className="readonly-field">
                <span className="readonly-label">Image</span>
                <span className="readonly-value">{node?.image}</span>
              </div>
              <div className="readonly-field">
                <span className="readonly-label">Image Type</span>
                <span className="readonly-value">{node?.image_type || 'qcow2'}</span>
              </div>
              {node?.username && (
                <div className="readonly-field">
                  <span className="readonly-label">Username</span>
                  <span className="readonly-value">{node.username}</span>
                </div>
              )}
              {node?.reservation_state && (
                <div className="readonly-field">
                  <span className="readonly-label">State</span>
                  <span className="readonly-value">{node.reservation_state}</span>
                </div>
              )}
              {node?.management_ip && (
                <div className="readonly-field">
                  <span className="readonly-label">Mgmt IP</span>
                  <span className="readonly-value">{node.management_ip}</span>
                </div>
              )}
              {canManageKeys && (
                <Tooltip text="Add or remove a collaborator's SSH key on this VM">
                  <button
                    style={{ width: '100%', marginTop: 8 }}
                    disabled={loading}
                    onClick={() => setSshKeyOpen(true)}
                    data-testid="editor-node-ssh-keys"
                  >
                    SSH Key Access…
                  </button>
                </Tooltip>
              )}
              {canModify && (
                <>
                  <div className="editor-section-divider" />
                  <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginBottom: 8 }} data-testid="editor-node-modify-hint">
                    This VM is provisioned, so its size and site are fixed. You can still add components (Components
                    tab) and networks; they are created when you submit the slice again.
                  </div>
                  {fabnetButtons}
                  {onDelete && (
                    <>
                      <div className="editor-section-divider" />
                      <button className="danger-btn" disabled={loading} onClick={onDelete}>
                        Delete Node
                      </button>
                    </>
                  )}
                </>
              )}
            </>
          ) : (
            <>
              <div className="form-group" data-help-id="editor.node.site">
                <label><Tooltip text="FABRIC site where the VM will be deployed">Site</Tooltip></label>
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <InAppSelect value={site} onChange={(e) => { setSite(e.target.value); setHost(''); }} style={{ flex: 1 }}>
                    <option value="auto">auto</option>
                    {sites.filter(s => s.state === 'Active').map((s) => {
                      const sib = siblingUsageAtSite(sliceData, s.name, node?.name);
                      const fits = siteCanFit(s, cores, ram, disk, sib);
                      const adjCores = s.cores_available - sib.cores;
                      const adjRam = s.ram_available - sib.ram;
                      return <option key={s.name} value={s.name}>{fits ? '\u2713' : '\u26A0'} {s.name} ({adjCores}c / {adjRam}G)</option>;
                    })}
                  </InAppSelect>
                  {node?.site_group && (
                    <span style={{ color: '#008e7a', fontSize: '0.85em', whiteSpace: 'nowrap' }} title="Co-location group from template">group: {node.site_group}</span>
                  )}
                </div>
              </div>
              <div className="form-group" data-help-id="editor.node.host">
                <label><Tooltip text="Pin VM to a specific physical host, or leave as auto">Host</Tooltip></label>
                <HostComboBox
                  hosts={hosts}
                  hostsLoading={hostsLoading}
                  value={host}
                  onChange={setHost}
                  disabled={!site || site === 'auto'}
                  cores={cores}
                  ram={ram}
                  disk={disk}
                  sliceData={sliceData}
                  excludeNodeName={node?.name}
                />
              </div>
              <div className="form-group" data-help-id="editor.node.cores">
                <label><Tooltip text="CPU cores (1-64)">Cores</Tooltip> <span className="range-value">{cores}</span></label>
                <input type="range" min={1} max={64} value={cores} onChange={(e) => setCores(+e.target.value)} />
              </div>
              <div className="form-group" data-help-id="editor.node.ram">
                <label><Tooltip text="RAM in GB (2-256)">RAM (GB)</Tooltip> <span className="range-value">{ram}</span></label>
                <input type="range" min={2} max={256} value={ram} onChange={(e) => setRam(+e.target.value)} />
              </div>
              <div className="form-group" data-help-id="editor.node.disk">
                <label><Tooltip text="Root disk in GB (10-500)">Disk (GB)</Tooltip> <span className="range-value">{disk}</span></label>
                <input type="range" min={10} max={500} value={disk} onChange={(e) => setDisk(+e.target.value)} />
              </div>
              <div className="form-group" data-help-id="editor.node.image">
                <label><Tooltip text="OS image or VM template">Image</Tooltip></label>
                <ImageComboBox
                  images={images}
                  vmTemplates={vmTemplates}
                  value={image}
                  onSelect={handleImageSelect}
                />
              </div>
              {appliedTemplateName && (
                <div style={{ fontSize: 10, color: 'var(--fabric-teal)', marginTop: -4, marginBottom: 4, paddingLeft: 2 }}>
                  VM template applied: {appliedTemplateName}
                </div>
              )}
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 }}>
                <div className="form-group">
                  <label><Tooltip text="FABRIC image format, usually qcow2">Image Type</Tooltip></label>
                  <InAppSelect value={imageType} onChange={(e) => setImageType(e.target.value)}>
                    <option value="qcow2">qcow2</option>
                    <option value="docker">docker</option>
                    <option value="raw">raw</option>
                  </InAppSelect>
                </div>
                <div className="form-group">
                  <label><Tooltip text="SSH username override. Leave blank for image default.">Username</Tooltip></label>
                  <input type="text" value={username} onChange={(e) => setUsername(e.target.value)} placeholder="image default" />
                </div>
              </div>
              <div className="form-group">
                <label><Tooltip text="Optional FABRIC instance type/capacity hint">Instance Type</Tooltip></label>
                <input type="text" value={instanceType} onChange={(e) => setInstanceType(e.target.value)} placeholder="optional" />
              </div>

              <div className="form-actions">
                <button
                  className="primary"
                  disabled={loading || !sliceName}
                  onClick={() => onSubmit({
                    site,
                    host: host || '',
                    cores,
                    ram,
                    disk,
                    image,
                    image_type: imageType || undefined,
                    username: username || undefined,
                    instance_type: instanceType || undefined,
                  })}
                >
                  Update Node
                </button>
                {onSaveVmTemplate && node && (
                  <Tooltip text="Save this node's image and boot config as a reusable VM template">
                    <button
                      disabled={loading}
                      onClick={() => onSaveVmTemplate(node.name)}
                      data-help-id="editor.node.vm-template"
                    >
                      Save VM Template
                    </button>
                  </Tooltip>
                )}
              </div>
              {fabnetButtons}

              {onDelete && (
                <>
                  <div className="editor-section-divider" />
                  <button className="danger-btn" disabled={loading} onClick={onDelete}>
                    Delete Node
                  </button>
                </>
              )}
            </>
          )}
        </>
      )}

      {/* Components tab */}
      {nodeTab === 'components' && node && (
        <>
          {node.components.length === 0 ? (
            <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', fontStyle: 'italic', marginBottom: 8 }}>
              No components attached.
            </div>
          ) : (
            <div className="component-list">
              {node.components.map((comp) => (
                <div key={comp.name} className="component-row">
                  <span className="component-row-name">{comp.name}</span>
                  <span className="component-row-model">{comp.model}</span>
                  {(!isLocked || canModify) && (
                    <button
                      className="component-row-delete"
                      onClick={() => onDeleteComponent?.(comp.name)}
                      disabled={loading}
                      title={`Remove ${comp.name}`}
                    >
                      {'\u2715'}
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}

          {(!isLocked || canModify) && (
            <div className="form-group" style={{ marginTop: 8 }} data-help-id="editor.comp.model">
              <label><Tooltip text="Hardware type to attach">Add Component</Tooltip></label>
              <InAppSelect value={compModel} onChange={(e) => {
                setCompModel(e.target.value);
                const curCompNames = usedComponentNames(node);
                setCompName(nextName(compPrefix(e.target.value), curCompNames));
              }} style={{ marginBottom: 4 }}>
                {componentModels.map((c) => (
                  <option key={c.model} value={c.model}>{c.model} — {c.description}</option>
                ))}
              </InAppSelect>
              <div style={{ display: 'flex', gap: 4 }}>
                <input
                  type="text"
                  value={compName}
                  onChange={(e) => setCompName(e.target.value)}
                  placeholder="nic1"
                  style={{ flex: 1 }}
                />
                <button
                  disabled={!compName || loading}
                  onClick={() => {
                    onAddComponent?.({ name: compName, model: compModel });
                    const updatedNames = [...usedComponentNames(node), compName];
                    setCompName(nextName(compPrefix(compModel), updatedNames));
                  }}
                >
                  Add
                </button>
              </div>
            </div>
          )}
        </>
      )}

      {/* Boot Config tab */}
      {nodeTab === 'boot' && node && (
        <BootConfigSection sliceName={sliceName} nodeName={node.name} loading={loading} isLocked={isLocked} isNodeActive={isNodeActive} />
      )}

      {sshKeyOpen && node && sliceData?.id && (
        <SshKeyModal
          sliceId={sliceData.id}
          sliceName={sliceData.name || sliceName}
          nodeNames={[node.name]}
          onClose={() => setSshKeyOpen(false)}
        />
      )}
    </>
  );
}


// --- Boot Config Section ---
function BootConfigSection({ sliceName, nodeName, loading: parentLoading, isLocked = false, isNodeActive = false }: {
  sliceName: string;
  nodeName: string;
  loading: boolean;
  isLocked?: boolean;
  isNodeActive?: boolean;
}) {
  const [bootConfig, setBootConfig] = useState<BootConfig | null>(null);
  const [dirty, setDirty] = useState(false);
  const [bootLoading, setBootLoading] = useState(false);
  const [bootError, setBootError] = useState('');
  const [execResults, setExecResults] = useState<BootExecResult[] | null>(null);

  // Upload add form
  const [newSource, setNewSource] = useState('');
  const [newDest, setNewDest] = useState('');

  // Command add form
  const [newCommand, setNewCommand] = useState('');

  // File picker
  const [showPicker, setShowPicker] = useState(false);
  const [pickerPath, setPickerPath] = useState('');
  const [pickerFiles, setPickerFiles] = useState<FileEntry[]>([]);
  const [pickerLoading, setPickerLoading] = useState(false);
  const [pickerSelected, setPickerSelected] = useState('');

  const loadBootConfig = useCallback(async () => {
    if (!sliceName || !nodeName) return;
    setBootLoading(true);
    setBootError('');
    try {
      const cfg = await api.getBootConfig(sliceName, nodeName);
      setBootConfig(cfg);
      setDirty(false);
      setExecResults(null);
    } catch (e: any) {
      // If no config exists yet, start with empty
      setBootConfig({ uploads: [], commands: [], network: [] });
      setDirty(false);
    } finally {
      setBootLoading(false);
    }
  }, [sliceName, nodeName]);

  // Load immediately when mounted or node changes
  useEffect(() => {
    setBootConfig(null);
    setDirty(false);
    setExecResults(null);
    loadBootConfig();
  }, [nodeName, loadBootConfig]);

  const genId = () => crypto.randomUUID?.() ?? Math.random().toString(36).slice(2, 10);

  // --- Upload management ---
  const addUpload = () => {
    if (!newSource || !newDest || !bootConfig) return;
    const upload: BootUpload = { id: genId(), source: newSource, dest: newDest };
    setBootConfig({ ...bootConfig, uploads: [...bootConfig.uploads, upload] });
    setNewSource('');
    setNewDest('');
    setDirty(true);
  };

  const removeUpload = (id: string) => {
    if (!bootConfig) return;
    setBootConfig({ ...bootConfig, uploads: bootConfig.uploads.filter((u) => u.id !== id) });
    setDirty(true);
  };

  // --- Command management ---
  const addCommand = () => {
    if (!newCommand || !bootConfig) return;
    const order = bootConfig.commands.length;
    const cmd: BootCommand = { id: genId(), command: newCommand, order };
    setBootConfig({ ...bootConfig, commands: [...bootConfig.commands, cmd] });
    setNewCommand('');
    setDirty(true);
  };

  const removeCommand = (id: string) => {
    if (!bootConfig) return;
    const cmds = bootConfig.commands.filter((c) => c.id !== id).map((c, i) => ({ ...c, order: i }));
    setBootConfig({ ...bootConfig, commands: cmds });
    setDirty(true);
  };

  const moveCommand = (id: string, dir: -1 | 1) => {
    if (!bootConfig) return;
    const cmds = [...bootConfig.commands];
    const idx = cmds.findIndex((c) => c.id === id);
    if (idx < 0) return;
    const newIdx = idx + dir;
    if (newIdx < 0 || newIdx >= cmds.length) return;
    [cmds[idx], cmds[newIdx]] = [cmds[newIdx], cmds[idx]];
    setBootConfig({ ...bootConfig, commands: cmds.map((c, i) => ({ ...c, order: i })) });
    setDirty(true);
  };

  // --- Save & Execute ---
  const handleSave = async () => {
    if (!bootConfig) return;
    setBootLoading(true);
    setBootError('');
    try {
      const saved = await api.saveBootConfig(sliceName, nodeName, bootConfig);
      setBootConfig(saved);
      setDirty(false);
    } catch (e: any) {
      setBootError(e.message);
    } finally {
      setBootLoading(false);
    }
  };

  const handleExecute = async () => {
    setBootLoading(true);
    setBootError('');
    setExecResults(null);
    try {
      // Save first if dirty
      if (dirty && bootConfig) {
        await api.saveBootConfig(sliceName, nodeName, bootConfig);
        setDirty(false);
      }
      const results = await api.executeBootConfig(sliceName, nodeName);
      setExecResults(results);
    } catch (e: any) {
      setBootError(e.message);
    } finally {
      setBootLoading(false);
    }
  };

  // --- File Picker ---
  const openPicker = async () => {
    setShowPicker(true);
    setPickerPath('');
    setPickerSelected('');
    setPickerLoading(true);
    try {
      const files = await api.listFiles('');
      setPickerFiles(files);
    } catch {
      setPickerFiles([]);
    } finally {
      setPickerLoading(false);
    }
  };

  const navigatePicker = async (dir: string) => {
    const newPath = pickerPath ? `${pickerPath}/${dir}` : dir;
    setPickerLoading(true);
    setPickerSelected('');
    try {
      const files = await api.listFiles(newPath);
      setPickerFiles(files);
      setPickerPath(newPath);
    } catch {
      setPickerFiles([]);
    } finally {
      setPickerLoading(false);
    }
  };

  const pickerGoUp = async () => {
    const parts = pickerPath.split('/').filter(Boolean);
    parts.pop();
    const newPath = parts.join('/');
    setPickerLoading(true);
    setPickerSelected('');
    try {
      const files = await api.listFiles(newPath);
      setPickerFiles(files);
      setPickerPath(newPath);
    } catch {
      setPickerFiles([]);
    } finally {
      setPickerLoading(false);
    }
  };

  const confirmPicker = () => {
    if (pickerSelected) {
      const fullPath = pickerPath ? `${pickerPath}/${pickerSelected}` : pickerSelected;
      setNewSource(fullPath);
    }
    setShowPicker(false);
  };

  const isLoading = parentLoading || bootLoading;

  return (
    <>
      {bootLoading && !bootConfig && (
        <div className="boot-empty">Loading boot config...</div>
      )}

      {bootConfig && (
        <>
          {bootError && (
            <div style={{ color: 'var(--fabric-coral)', fontSize: 11, marginBottom: 8 }}>{bootError}</div>
          )}

          {/* File Uploads */}
          <div className="boot-section" style={{ marginTop: 0, paddingTop: 0, borderTop: 'none' }}>
            <div className="boot-section-header">
              <span>File Uploads</span>
            </div>
            {bootConfig.uploads.length === 0 ? (
              <div className="boot-empty">No upload rules configured.</div>
            ) : (
              <div className="boot-uploads-table">
                {bootConfig.uploads.map((u) => (
                  <div key={u.id} className="boot-upload-row">
                    <span className="boot-upload-source" title={u.source}>{u.source}</span>
                    <span style={{ fontSize: 10, color: 'var(--fabric-text-muted)' }}>{'\u2192'}</span>
                    <span className="boot-upload-source" title={u.dest} style={{ color: 'var(--fabric-teal)' }}>{u.dest}</span>
                    {!isLocked && <button className="boot-btn-remove" onClick={() => removeUpload(u.id)} disabled={isLoading}>{'\u2715'}</button>}
                  </div>
                ))}
              </div>
            )}
            {/* Add upload row */}
            {!isLocked && (
              <div style={{ marginTop: 6 }}>
                <div style={{ display: 'flex', gap: 4, marginBottom: 4 }}>
                  <input
                    type="text"
                    value={newSource}
                    onChange={(e) => setNewSource(e.target.value)}
                    placeholder="Source (container)"
                    style={{ flex: 1, fontSize: 11, padding: '3px 6px' }}
                  />
                  <button className="boot-btn-sm" onClick={openPicker} disabled={isLoading} title="Browse container storage">...</button>
                </div>
                <div style={{ display: 'flex', gap: 4 }}>
                  <input
                    type="text"
                    value={newDest}
                    onChange={(e) => setNewDest(e.target.value)}
                    placeholder="Dest (VM path)"
                    style={{ flex: 1, fontSize: 11, padding: '3px 6px' }}
                  />
                  <button className="boot-btn-sm" onClick={addUpload} disabled={isLoading || !newSource || !newDest}>Add</button>
                </div>
              </div>
            )}
          </div>

          {/* Post-Boot Commands */}
          <div className="boot-section">
            <div className="boot-section-header">
              <span>Post-Boot Commands</span>
            </div>
            {bootConfig.commands.length === 0 ? (
              <div className="boot-empty">No commands configured.</div>
            ) : (
              <div className="boot-commands-list">
                {bootConfig.commands.map((cmd, idx) => (
                  <div key={cmd.id} className="boot-command-row">
                    <input
                      className="boot-cmd-input"
                      type="text"
                      value={cmd.command}
                      readOnly
                    />
                    {!isLocked && (
                      <div className="boot-cmd-controls">
                        <button onClick={() => moveCommand(cmd.id, -1)} disabled={idx === 0 || isLoading} title="Move up">{'\u25B2'}</button>
                        <button onClick={() => moveCommand(cmd.id, 1)} disabled={idx === bootConfig.commands.length - 1 || isLoading} title="Move down">{'\u25BC'}</button>
                        <button className="boot-btn-remove" onClick={() => removeCommand(cmd.id)} disabled={isLoading}>{'\u2715'}</button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
            {/* Add command row */}
            {!isLocked && (
              <div style={{ display: 'flex', gap: 4, marginTop: 6 }}>
                <input
                  className="boot-cmd-input"
                  type="text"
                  value={newCommand}
                  onChange={(e) => setNewCommand(e.target.value)}
                  placeholder="Shell command..."
                  onKeyDown={(e) => { if (e.key === 'Enter') addCommand(); }}
                />
                <button className="boot-btn-sm" onClick={addCommand} disabled={isLoading || !newCommand}>Add</button>
              </div>
            )}
          </div>

          {/* Save & Execute */}
          <div className="boot-actions">
            {!isLocked && (
              <button
                className={dirty ? 'primary' : ''}
                disabled={isLoading || !dirty}
                onClick={handleSave}
              >
                {bootLoading ? 'Saving...' : 'Save'}
              </button>
            )}
            <button
              disabled={isLoading || !isNodeActive || (bootConfig.uploads.length === 0 && bootConfig.commands.length === 0)}
              onClick={handleExecute}
            >
              {bootLoading ? 'Running...' : 'Execute'}
            </button>
          </div>

          {/* Execution Results */}
          {execResults && (
            <div className="boot-results">
              {execResults.map((r) => (
                <div key={r.id} className={`boot-result-row ${r.status}`}>
                  <span className="boot-result-type">{r.type}</span>
                  <span className={`boot-result-status ${r.status}`}>{r.status}</span>
                  {r.detail && <span className="boot-result-detail">{r.detail}</span>}
                </div>
              ))}
            </div>
          )}

          {/* File Picker Modal */}
          {showPicker && (
            <div className="boot-file-picker-overlay" onClick={() => setShowPicker(false)}>
              <div className="boot-file-picker" onClick={(e) => e.stopPropagation()}>
                <div className="boot-fp-header">
                  <span>Select File or Folder</span>
                  <button onClick={() => setShowPicker(false)}>{'\u2715'}</button>
                </div>
                <div className="boot-fp-breadcrumb">
                  <button onClick={() => { setPickerPath(''); setPickerSelected(''); api.listFiles('').then(setPickerFiles); }}>root</button>
                  {pickerPath.split('/').filter(Boolean).map((seg, i, arr) => (
                    <span key={i}>
                      {' / '}
                      <button onClick={() => {
                        const p = arr.slice(0, i + 1).join('/');
                        setPickerPath(p);
                        setPickerSelected('');
                        api.listFiles(p).then(setPickerFiles);
                      }}>{seg}</button>
                    </span>
                  ))}
                </div>
                <div className="boot-fp-hint">
                  Click to select. Double-click folders to open.
                </div>
                <div className="boot-fp-list">
                  {pickerPath && (
                    <div className="boot-fp-entry" onClick={pickerGoUp}>
                      <span className="boot-fp-icon">{'\u2B06'}</span>
                      <span className="boot-fp-name">..</span>
                    </div>
                  )}
                  {pickerLoading ? (
                    <div className="boot-empty" style={{ padding: 20 }}>Loading...</div>
                  ) : pickerFiles.length === 0 ? (
                    <div className="boot-empty" style={{ padding: 20 }}>Empty directory</div>
                  ) : (
                    pickerFiles.map((f) => (
                      <div
                        key={f.name}
                        className={`boot-fp-entry ${pickerSelected === f.name ? 'selected' : ''}`}
                        onClick={() => setPickerSelected(f.name)}
                        onDoubleClick={() => {
                          if (f.type === 'dir') {
                            navigatePicker(f.name);
                          } else {
                            setPickerSelected(f.name);
                            const fullPath = pickerPath ? `${pickerPath}/${f.name}` : f.name;
                            setNewSource(fullPath);
                            setShowPicker(false);
                          }
                        }}
                      >
                        <span className="boot-fp-icon">{f.type === 'dir' ? '\uD83D\uDCC1' : '\uD83D\uDCC4'}</span>
                        <span className="boot-fp-name">{f.name}</span>
                        {f.type === 'file' ? (
                          <span className="boot-fp-size">{formatSize(f.size)}</span>
                        ) : (
                          <span className="boot-fp-size">folder</span>
                        )}
                      </div>
                    ))
                  )}
                </div>
                <div className="boot-fp-actions">
                  <button onClick={() => setShowPicker(false)}>Cancel</button>
                  <button className="primary" disabled={!pickerSelected} onClick={confirmPicker}>Select</button>
                </div>
              </div>
            </div>
          )}
        </>
      )}

    </>
  );
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}


// --- Network Form (add only) ---
function NetworkForm({
  mode, defaultLayer, sliceData, sliceName, loading, sites, onSubmit,
}: {
  mode: 'add';
  defaultLayer: 'L2' | 'L3';
  sliceData: SliceData | null;
  sliceName: string;
  loading: boolean;
  sites: SiteInfo[];
  onSubmit: (data: {
    name: string; type: string; interfaces: string[];
    subnet?: string; gateway?: string; ip_mode?: string;
    interface_ips?: Record<string, string>;
    vlan?: string;
    bandwidth?: number;
    route_hops?: string[];
  }) => void;
}) {
  const defaultNetName = sliceData
    ? nextName('net', sliceData.networks.map((n) => n.name))
    : '';
  const [name, setName] = useState(defaultNetName);
  const [layer, setLayer] = useState<'L2' | 'L3'>(defaultLayer);
  const [netType, setNetType] = useState(defaultLayer === 'L2' ? 'L2Bridge' : 'IPv4');
  const [selectedIfaces, setSelectedIfaces] = useState<string[]>([]);
  const [subnet, setSubnet] = useState('');
  const [gateway, setGateway] = useState('');
  const [ipMode, setIpMode] = useState<'none' | 'auto' | 'config'>('auto');
  const [interfaceIps, setInterfaceIps] = useState<Record<string, string>>({});
  const [vlan, setVlan] = useState('');
  const [bandwidthGbps, setBandwidthGbps] = useState(10);
  const [routeHops, setRouteHops] = useState<string[]>([]);

  const l2Types = ['L2Bridge', 'L2STS', 'L2PTP'];
  const l3Types = ['IPv4', 'IPv6', 'IPv4Ext', 'IPv6Ext', 'L3VPN'];
  const types = layer === 'L2' ? l2Types : l3Types;

  const l2TypeLabels: Record<string, string> = {
    'L2Bridge': 'L2Bridge (Local)',
    'L2STS': 'L2STS (Site-to-Site)',
    'L2PTP': 'L2PTP (Point-to-Point)',
  };
  const l3TypeLabels: Record<string, string> = {
    'IPv4': 'FABNetv4 (Private IPv4)',
    'IPv6': 'FABNetv6 (Private IPv6)',
    'IPv4Ext': 'FABNetv4Ext (Public IPv4)',
    'IPv6Ext': 'FABNetv6Ext (Public IPv6)',
    'L3VPN': 'L3VPN (Layer 3 VPN)',
  };
  const typeLabels = layer === 'L2' ? l2TypeLabels : l3TypeLabels;
  const isExtType = netType === 'IPv4Ext' || netType === 'IPv6Ext';

  const allIfaces: string[] = [];
  for (const node of sliceData?.nodes ?? []) {
    for (const iface of node.interfaces) {
      if (!iface.network_name) {
        allIfaces.push(iface.name);
      }
    }
  }
  for (const fp of sliceData?.facility_ports ?? []) {
    for (const iface of fp.interfaces) {
      if (!iface.network_name) {
        allIfaces.push(iface.name);
      }
    }
  }

  const ifaceSiteMap: Record<string, string> = {};
  for (const node of sliceData?.nodes ?? []) {
    for (const iface of node.interfaces ?? []) {
      ifaceSiteMap[iface.name] = node.site;
    }
  }
  for (const fp of sliceData?.facility_ports ?? []) {
    for (const iface of fp.interfaces ?? []) {
      ifaceSiteMap[iface.name] = fp.site;
    }
  }

  const endpointSites = selectedIfaces.map((ifaceName) => ifaceSiteMap[ifaceName] || '').filter(Boolean);
  const ptpReady = netType === 'L2PTP' && selectedIfaces.length === 2 && endpointSites.length === 2 && endpointSites[0] !== endpointSites[1];
  const routeHopOptions = sites
    .map((site) => site.name)
    .filter((siteName) => !endpointSites.includes(siteName));


  return (
    <>
      <div className="editor-section-label" data-testid="network-form-title">Add {layer} Network</div>

      <div className="form-group" data-help-id="editor.net.name">
        <label><Tooltip text="Unique name for this network">Name</Tooltip></label>
        <input type="text" value={name} onChange={(e) => setName(e.target.value)} placeholder="net1" data-testid="network-name-input" />
      </div>
      <div className="form-group" data-help-id="editor.net.layer">
        <label><Tooltip text="L2 = Ethernet switching. L3 = IP routed.">Layer</Tooltip></label>
        <span className="form-value">{layer}</span>
      </div>
      <div className="form-group" data-help-id="editor.net.type">
        <label><Tooltip text="Specific network service type">Type</Tooltip></label>
        <InAppSelect value={netType} onChange={(e) => {
          const t = e.target.value;
          setNetType(t);
          setVlan(t === 'L2PTP' ? '100' : '');
          if (t === 'L2PTP') {
            setSubnet('192.168.1.0/24');
            setGateway('');
            setIpMode('auto');
            setBandwidthGbps(10);
          } else {
            setSubnet('');
            setIpMode('auto');
            setRouteHops([]);
          }
        }} data-testid="network-type-select">
          {types.map((t) => <option key={t} value={t}>{typeLabels[t] || t}</option>)}
        </InAppSelect>
      </div>
      {isExtType && (
        <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginTop: 4, marginBottom: 8 }}>
          Provides publicly routable IPs. May require project-level allocation.
        </div>
      )}
      <div className="form-group" data-help-id="editor.net.interfaces">
        <label><Tooltip text="Select unattached NIC interfaces">Interfaces</Tooltip></label>
        <InAppSelect
          multiple
          value={selectedIfaces}
          data-testid="network-interfaces-select"
          onChange={(e) => setSelectedIfaces(Array.from(e.target.selectedOptions, (o) => o.value))}
        >
          {allIfaces.map((i) => <option key={i} value={i}>{i}</option>)}
        </InAppSelect>
        {allIfaces.length === 0 && (
          <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginTop: 4 }}>
            No unattached interfaces. Add components with NICs first.
          </div>
        )}
      </div>

      {layer === 'L3' && (
        <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginTop: 4, marginBottom: 8 }}>
          Subnet, gateway, and IPs are auto-assigned for L3 networks.
        </div>
      )}

      {layer === 'L2' && (
        <>
          <div className="form-group">
            <label><Tooltip text="VLAN tag for L2 interfaces. Leave blank for auto-assignment.">VLAN (optional)</Tooltip></label>
            <input type="text" value={vlan} onChange={(e) => setVlan(e.target.value)} placeholder="Auto" data-testid="network-vlan-input" />
          </div>
          <div className="form-group" data-help-id="editor.net.subnet">
            <label>
              <Tooltip text={netType === 'L2PTP' ? 'Subnet for the point-to-point link, e.g. 192.168.1.0/24' : 'Optional CIDR subnet, e.g. 192.168.1.0/24'}>Subnet{netType !== 'L2PTP' ? ' (optional)' : ''}</Tooltip>
              {' '}<span style={{ fontWeight: 400, color: 'var(--fabric-text-muted)', fontSize: 11 }}>e.g. 192.168.1.0/24</span>
            </label>
            <input type="text" value={subnet} onChange={(e) => setSubnet(e.target.value)} data-testid="network-subnet-input" />
          </div>
          {subnet && (
            <>
              {netType !== 'L2PTP' && (
                <div className="form-group" data-help-id="editor.net.gateway">
                  <label>
                    <Tooltip text="Gateway IP within the subnet, e.g. 192.168.1.1">Gateway (optional)</Tooltip>
                    {' '}<span style={{ fontWeight: 400, color: 'var(--fabric-text-muted)', fontSize: 11 }}>e.g. 192.168.1.1</span>
                  </label>
                  <input type="text" value={gateway} onChange={(e) => setGateway(e.target.value)} />
                </div>
              )}
              <div className="form-group" data-help-id="editor.net.ip-mode">
                <label><Tooltip text="How IPs are assigned">IP Assignment</Tooltip></label>
                <InAppSelect value={ipMode} onChange={(e) => setIpMode(e.target.value as 'none' | 'auto' | 'config')} data-testid="network-ip-mode-select">
                  <option value="none">None (configure after boot)</option>
                  <option value="auto">Auto (FABlib assigns)</option>
                  <option value="config">User-Defined (specify per interface)</option>
                </InAppSelect>
              </div>
              {ipMode === 'config' && selectedIfaces.length > 0 && (
                <div className="form-group" data-help-id="editor.net.interface-ips">
                  <label>
                    <Tooltip text="Assign an IP within the subnet to each interface, e.g. 192.168.1.10">Interface IPs</Tooltip>
                    {' '}<span style={{ fontWeight: 400, color: 'var(--fabric-text-muted)', fontSize: 11 }}>e.g. 192.168.1.10</span>
                  </label>
                  {selectedIfaces.map((ifName) => (
                    <div key={ifName} style={{ display: 'flex', gap: 4, marginBottom: 4, alignItems: 'center' }}>
                      <span style={{ fontSize: 11, minWidth: 80 }}>{ifName}</span>
                      <input
                        type="text"
                        value={interfaceIps[ifName] || ''}
                        onChange={(e) => setInterfaceIps((prev) => ({ ...prev, [ifName]: e.target.value }))}
                        style={{ flex: 1 }}
                      />
                    </div>
                  ))}
                </div>
              )}
            </>
          )}

          {netType === 'L2PTP' && (
            <>
              <div className="form-group">
                <label><Tooltip text="Requested point-to-point link bandwidth in Gbps">Bandwidth (Gbps)</Tooltip></label>
                <input
                  type="number"
                  min={1}
                  step={1}
                  value={bandwidthGbps}
                  onChange={(e) => setBandwidthGbps(Math.max(1, Number(e.target.value) || 1))}
                />
              </div>

              {ptpReady ? (
                <>
                  <div className="form-group">
                    <label><Tooltip text="Ordered intermediate sites for L2PTP route selection">Route hops (ordered)</Tooltip></label>
                    <InAppSelect
                      multiple
                      value={routeHops}
                      onChange={(e) => setRouteHops(Array.from(e.target.selectedOptions, (option) => option.value))}
                    >
                      {routeHopOptions.map((siteName) => <option key={siteName} value={siteName}>{siteName}</option>)}
                    </InAppSelect>
                  </div>
                  {routeHops.length > 0 && (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 4, marginBottom: 8 }}>
                      {routeHops.map((hop, index) => (
                        <div key={`${hop}-${index}`} style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                          <span style={{ minWidth: 20, color: 'var(--fabric-text-muted)', fontSize: 11 }}>{index + 1}.</span>
                          <span style={{ flex: 1 }}>{hop}</span>
                          <button type="button" disabled={index === 0} onClick={() => setRouteHops((prev) => {
                            const next = [...prev];
                            [next[index - 1], next[index]] = [next[index], next[index - 1]];
                            return next;
                          })}>↑</button>
                          <button type="button" disabled={index === routeHops.length - 1} onClick={() => setRouteHops((prev) => {
                            const next = [...prev];
                            [next[index], next[index + 1]] = [next[index + 1], next[index]];
                            return next;
                          })}>↓</button>
                        </div>
                      ))}
                    </div>
                  )}
                </>
              ) : (
                <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginBottom: 8 }}>
                  L2PTP options activate when exactly two interfaces on different sites are selected.
                </div>
              )}
            </>
          )}
        </>
      )}

      {netType !== 'L2Bridge' && (
        <BackbonePaths
          sites={endpointSites}
          selectable={ptpReady}
          bandwidth={bandwidthGbps}
          routeHops={routeHops}
          onSelectRoute={setRouteHops}
        />
      )}

      <div className="form-actions">
        <button
          className="primary"
          disabled={!name || loading}
          data-testid="network-submit"
          onClick={() => onSubmit({
            name,
            type: netType,
            interfaces: selectedIfaces,
            ...(layer === 'L2' && subnet ? { subnet, gateway: gateway || undefined, ip_mode: ipMode } : {}),
            ...(layer === 'L2' && ipMode === 'config' ? { interface_ips: interfaceIps } : {}),
            ...(layer === 'L2' && vlan ? { vlan } : {}),
            ...(layer === 'L2' && netType === 'L2PTP' ? { bandwidth: bandwidthGbps, route_hops: routeHops } : {}),
          })}
        >
          Add Network
        </button>
      </div>
    </>
  );
}


// --- Helpers for VLAN range expansion ---
function expandVlanRange(rangeStr: string): number[] {
  const parts = rangeStr.split('-');
  if (parts.length === 2) {
    const start = parseInt(parts[0], 10);
    const end = parseInt(parts[1], 10);
    if (!isNaN(start) && !isNaN(end) && end >= start && (end - start) <= 10000) {
      const result: number[] = [];
      for (let i = start; i <= end; i++) result.push(i);
      return result;
    }
  }
  const single = parseInt(rangeStr, 10);
  return isNaN(single) ? [] : [single];
}

function expandAllVlanRanges(ranges: string[]): number[] {
  const all: number[] = [];
  for (const r of ranges) {
    all.push(...expandVlanRange(r));
  }
  return all;
}

function asStringList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map((v) => String(v)).filter(Boolean);
  if (typeof value === 'string' && value) return [value];
  return [];
}

function getFacilityPortInterfaces(fp: FacilityPortInfo): FacilityPortInfo['interfaces'] {
  return Array.isArray(fp.interfaces) ? fp.interfaces : [];
}

function getFacilityPortVlanRanges(fp: FacilityPortInfo): string[] {
  return getFacilityPortInterfaces(fp).flatMap((iface) => asStringList(iface.vlan_range));
}

function getFacilityPortAllocatedVlans(fp: FacilityPortInfo): string[] {
  return getFacilityPortInterfaces(fp).flatMap((iface) => asStringList(iface.allocated_vlans));
}

function getFacilityPortInterfaceSummary(fp: FacilityPortInfo): string {
  const labels = getFacilityPortInterfaces(fp)
    .map((iface) => [iface.name, iface.local_name, iface.device_name].filter(Boolean).join(' / '))
    .filter(Boolean);
  return labels[0] || 'No interface metadata';
}

function getFacilityPortSearchText(fp: FacilityPortInfo): string {
  const parts = [fp.name, fp.site, ...getFacilityPortVlanRanges(fp), ...getFacilityPortAllocatedVlans(fp)];
  for (const iface of getFacilityPortInterfaces(fp)) {
    parts.push(iface.name, iface.local_name, iface.device_name, iface.region);
  }
  return parts.filter(Boolean).join(' ').toLowerCase();
}

// --- Facility Port Form (add only) ---
function FacilityPortForm({
  mode, sites, sliceName, loading, sliceData, facilityPorts, onSubmit,
}: {
  mode: 'add';
  sites: SiteInfo[];
  sliceName: string;
  loading: boolean;
  sliceData?: SliceData | null;
  facilityPorts?: FacilityPortInfo[];
  onSubmit: (data: { name: string; site: string; vlan?: string; bandwidth?: number }) => void;
}) {
  const defaultFpName = sliceData
    ? nextName('fp', (sliceData.facility_ports ?? []).map((f) => f.name))
    : '';
  const [name, setName] = useState(defaultFpName);
  const [nameEdited, setNameEdited] = useState(false);
  const [selectedFpName, setSelectedFpName] = useState('');
  const [fpSearch, setFpSearch] = useState('');
  const [fpDropdownOpen, setFpDropdownOpen] = useState(false);
  const [vlan, setVlan] = useState('');
  const [vlanSearch, setVlanSearch] = useState('');
  const [vlanDropdownOpen, setVlanDropdownOpen] = useState(false);
  const [bandwidth, setBandwidth] = useState(10);
  const [availableFacilityPorts, setAvailableFacilityPorts] = useState<FacilityPortInfo[]>(() => facilityPorts || []);
  const [facilityPortsLoading, setFacilityPortsLoading] = useState(false);
  const [facilityPortsError, setFacilityPortsError] = useState('');
  const fpDropdownRef = useRef<HTMLDivElement>(null);
  const vlanDropdownRef = useRef<HTMLDivElement>(null);
  const facilityPortsRequestedRef = useRef(false);

  const loadFacilityPorts = useCallback(async (forceFresh = false) => {
    setFacilityPortsLoading(true);
    setFacilityPortsError('');
    try {
      const ports = await api.listFacilityPorts(forceFresh ? 0 : undefined);
      setAvailableFacilityPorts(Array.isArray(ports) ? ports : []);
    } catch (e: any) {
      setFacilityPortsError(e?.message || 'Failed to load facility ports');
      setAvailableFacilityPorts([]);
    } finally {
      setFacilityPortsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (facilityPorts && facilityPorts.length > 0) {
      setAvailableFacilityPorts(facilityPorts);
    }
  }, [facilityPorts]);

  useEffect(() => {
    if ((facilityPorts || []).length > 0 || facilityPortsRequestedRef.current) return;
    facilityPortsRequestedRef.current = true;
    loadFacilityPorts();
  }, [facilityPorts, loadFacilityPorts]);

  // Close dropdowns on outside click
  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (fpDropdownRef.current && !fpDropdownRef.current.contains(e.target as Node)) {
        setFpDropdownOpen(false);
      }
      if (vlanDropdownRef.current && !vlanDropdownRef.current.contains(e.target as Node)) {
        setVlanDropdownOpen(false);
      }
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  // Filter and group facility ports by site for the dropdown.
  const fpSearchLower = fpSearch.trim().toLowerCase();
  const filteredFacilityPorts = useMemo(() => {
    return [...availableFacilityPorts]
      .filter((fp) => !fpSearchLower || getFacilityPortSearchText(fp).includes(fpSearchLower))
      .sort((a, b) => (a.site || '').localeCompare(b.site || '') || (a.name || '').localeCompare(b.name || ''));
  }, [availableFacilityPorts, fpSearchLower]);
  const fpBySite = filteredFacilityPorts.reduce<Record<string, FacilityPortInfo[]>>((acc, fp) => {
    const site = fp.site || 'Unknown site';
    (acc[site] = acc[site] || []).push(fp);
    return acc;
  }, {});
  const sortedSites = Object.keys(fpBySite).sort();

  // Selected facility port details
  const selectedFp = availableFacilityPorts.find(fp => fp.name === selectedFpName);
  const selectedSite = selectedFp?.site || '';

  // Expand VLAN ranges for the selected facility port
  const selectedVlanRanges = selectedFp ? getFacilityPortVlanRanges(selectedFp) : [];
  const availableVlans = Array.from(new Set(expandAllVlanRanges(selectedVlanRanges))).sort((a, b) => a - b);
  const allocatedVlans = new Set(
    selectedFp ? expandAllVlanRanges(getFacilityPortAllocatedVlans(selectedFp)) : []
  );

  // Filter VLANs by search
  const filteredVlans = vlanSearch
    ? availableVlans.filter(v => String(v).includes(vlanSearch))
    : availableVlans;

  return (
    <>
      <div className="editor-section-label" data-testid="facility-port-form-title">Add Facility Port</div>

      <div className="form-group" data-help-id="editor.facility-port">
        <label><Tooltip text="Unique name for this facility port">Name</Tooltip></label>
        <input
          type="text"
          value={name}
          onChange={(e) => {
            setName(e.target.value);
            setNameEdited(true);
          }}
          placeholder="fp1"
          data-testid="facility-port-name-input"
        />
      </div>

      {/* Searchable Facility Port Dropdown */}
      <div className="form-group">
        <label><Tooltip text="Select a FABRIC facility port">Facility Port</Tooltip></label>
        <div className="fp-dropdown-toolbar">
          <span data-testid="facility-port-list-count">
            {facilityPortsLoading && availableFacilityPorts.length === 0
              ? 'Loading facility ports...'
              : `${filteredFacilityPorts.length} of ${availableFacilityPorts.length} facility ports`}
          </span>
          <button
            type="button"
            className="fp-refresh-button"
            disabled={facilityPortsLoading}
            onClick={() => {
              facilityPortsRequestedRef.current = true;
              loadFacilityPorts(true);
            }}
          >
            {facilityPortsLoading ? 'Loading' : 'Refresh'}
          </button>
        </div>
        {facilityPortsError && (
          <div className="fp-dropdown-error" data-testid="facility-port-list-error">{facilityPortsError}</div>
        )}
        <div className="fp-searchable-dropdown" ref={fpDropdownRef}>
          <input
            type="text"
            className="fp-dropdown-input"
            placeholder="Search by name, site, VLAN, device, or interface..."
            value={fpDropdownOpen ? fpSearch : (selectedFpName ? `${selectedFpName} (${selectedSite})` : '')}
            data-testid="facility-port-search-input"
            onChange={(e) => { setFpSearch(e.target.value); setFpDropdownOpen(true); }}
            onFocus={() => { setFpDropdownOpen(true); setFpSearch(''); }}
          />
          <span className="fp-dropdown-arrow">{fpDropdownOpen ? '\u25B2' : '\u25BC'}</span>
          {fpDropdownOpen && (
            <div className="fp-dropdown-list" data-testid="facility-port-options">
              {facilityPortsLoading && availableFacilityPorts.length === 0 && (
                <div className="fp-dropdown-empty">Loading facility ports...</div>
              )}
              {!facilityPortsLoading && availableFacilityPorts.length === 0 && (
                <div className="fp-dropdown-empty">No facility ports loaded. Use Refresh to load project facility ports.</div>
              )}
              {!facilityPortsLoading && availableFacilityPorts.length > 0 && sortedSites.length === 0 && (
                <div className="fp-dropdown-empty">No matching facility ports</div>
              )}
              {sortedSites.map(site => {
                return (
                  <div key={site}>
                    <div className="fp-dropdown-site-header">{site}</div>
                    {fpBySite[site].map(fp => {
                      const vlanRanges = getFacilityPortVlanRanges(fp);
                      const interfaceSummary = getFacilityPortInterfaceSummary(fp);
                      return (
                        <div
                          key={fp.name}
                          className={`fp-dropdown-item ${fp.name === selectedFpName ? 'selected' : ''}`}
                          data-testid="facility-port-option"
                          data-facility-port-name={fp.name}
                          data-site={site}
                          title={`${fp.name} ${site} ${interfaceSummary} ${vlanRanges.join(', ')}`}
                          onClick={() => {
                            setSelectedFpName(fp.name);
                            if (!nameEdited || !name || name === defaultFpName) {
                              setName(fp.name);
                              setNameEdited(false);
                            }
                            setFpDropdownOpen(false);
                            setFpSearch('');
                            setVlan('');
                          }}
                        >
                          <span className="fp-dropdown-item-main">
                            <span className="fp-dropdown-item-name">{fp.name}</span>
                            <span className="fp-dropdown-item-detail">{interfaceSummary}</span>
                          </span>
                          <span className="fp-dropdown-item-vlan" title={vlanRanges.join(', ')}>
                            {vlanRanges.join(', ') || 'No VLANs'}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {/* Site (auto-filled, read-only) */}
      {selectedFp && (
        <div className="form-group">
          <label><Tooltip text="Site is determined by the selected facility port">Site</Tooltip></label>
          <input type="text" value={selectedSite} readOnly className="fp-readonly-input" />
        </div>
      )}

      {/* Searchable VLAN Dropdown */}
      {selectedFp && availableVlans.length > 0 && (
        <div className="form-group">
          <label><Tooltip text="Select an available VLAN for this facility port">VLAN</Tooltip></label>
          <div className="fp-searchable-dropdown" ref={vlanDropdownRef}>
            <input
              type="text"
              className="fp-dropdown-input"
              placeholder="Search VLANs..."
              value={vlanDropdownOpen ? vlanSearch : vlan}
              data-testid="facility-port-vlan-input"
              onChange={(e) => { setVlanSearch(e.target.value); setVlanDropdownOpen(true); }}
              onFocus={() => { setVlanDropdownOpen(true); setVlanSearch(''); }}
            />
            <span className="fp-dropdown-arrow">{vlanDropdownOpen ? '\u25B2' : '\u25BC'}</span>
            {vlanDropdownOpen && (
              <div className="fp-dropdown-list fp-vlan-list" data-testid="facility-port-vlan-options">
                {filteredVlans.length === 0 && (
                  <div className="fp-dropdown-empty">No matching VLANs</div>
                )}
                {filteredVlans.map(v => {
                  const isAllocated = allocatedVlans.has(v);
                  return (
                    <div
                      key={v}
                      className={`fp-dropdown-item fp-vlan-item ${isAllocated ? 'allocated' : ''} ${String(v) === vlan ? 'selected' : ''}`}
                      data-testid="facility-port-vlan-option"
                      data-vlan={v}
                      onClick={() => {
                        if (!isAllocated) {
                          setVlan(String(v));
                          setVlanDropdownOpen(false);
                          setVlanSearch('');
                        }
                      }}
                    >
                      <span>{v}</span>
                      {isAllocated && <span className="fp-vlan-allocated-label">in use</span>}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
          {selectedVlanRanges.length > 0 && (
            <div className="fp-vlan-range-hint">
              Range: {selectedVlanRanges.join(', ')}
            </div>
          )}
        </div>
      )}

      <div className="form-group">
        <label><Tooltip text="Bandwidth in Gbps">Bandwidth (Gbps)</Tooltip> <span className="range-value">{bandwidth}</span></label>
        <input type="range" min={1} max={100} value={bandwidth} onChange={(e) => setBandwidth(+e.target.value)} data-testid="facility-port-bandwidth-input" />
      </div>

      <div className="form-actions">
        <button
          className="primary"
          disabled={!name || !selectedSite || !sliceName || loading}
          data-testid="facility-port-submit"
          onClick={() => onSubmit({ name, site: selectedSite, vlan: vlan || undefined, bandwidth })}
        >
          Add Facility Port
        </button>
      </div>
    </>
  );
}


// --- Port Mirror Form (add only) ---
function PortMirrorForm({
  sliceData, loading, onSubmit,
}: {
  sliceData: SliceData | null;
  loading: boolean;
  onSubmit: (data: {
    name: string; mirror_interface_name: string;
    receive_interface_name: string; mirror_direction: string;
  }) => void;
}) {
  const defaultName = sliceData
    ? nextName('mirror', (sliceData.port_mirrors ?? []).map((p) => p.name))
    : '';
  const [name, setName] = useState(defaultName);
  const [mirrorIface, setMirrorIface] = useState('');
  const [receiveIface, setReceiveIface] = useState('');
  const [direction, setDirection] = useState('both');

  // Collect all interfaces across all nodes
  const allIfaces: { name: string; nodeName: string }[] = [];
  for (const node of sliceData?.nodes ?? []) {
    for (const comp of node.components) {
      for (const iface of comp.interfaces) {
        allIfaces.push({ name: iface.name, nodeName: node.name });
      }
    }
  }

  return (
    <>
      <div className="editor-section-label" data-testid="port-mirror-form-title">Add Port Mirror</div>

      <div className="form-group">
        <label><Tooltip text="Unique name for this port mirror service">Name</Tooltip></label>
        <input type="text" value={name} onChange={(e) => setName(e.target.value)} placeholder="mirror1" data-testid="port-mirror-name-input" />
      </div>
      <div className="form-group">
        <label><Tooltip text="Interface whose traffic will be mirrored">Mirror Interface (source)</Tooltip></label>
        <InAppSelect value={mirrorIface} onChange={(e) => setMirrorIface(e.target.value)} data-testid="port-mirror-source-select">
          <option value="">-- Select --</option>
          {allIfaces.map((i) => (
            <option key={i.name} value={i.name}>{i.name} ({i.nodeName})</option>
          ))}
        </InAppSelect>
      </div>
      <div className="form-group">
        <label><Tooltip text="Interface that receives the mirrored traffic for capture">Receive Interface (capture)</Tooltip></label>
        <InAppSelect value={receiveIface} onChange={(e) => setReceiveIface(e.target.value)} data-testid="port-mirror-receive-select">
          <option value="">-- Select --</option>
          {allIfaces.filter((i) => i.name !== mirrorIface).map((i) => (
            <option key={i.name} value={i.name}>{i.name} ({i.nodeName})</option>
          ))}
        </InAppSelect>
      </div>
      <div className="form-group">
        <label><Tooltip text="Which traffic direction to mirror">Direction</Tooltip></label>
        <InAppSelect value={direction} onChange={(e) => setDirection(e.target.value)} data-testid="port-mirror-direction-select">
          <option value="both">Both (ingress + egress)</option>
          <option value="ingress">Ingress only</option>
          <option value="egress">Egress only</option>
        </InAppSelect>
      </div>

      {allIfaces.length < 2 && (
        <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginTop: 4 }}>
          Port mirror requires at least 2 interfaces on different nodes. Add NIC components first.
        </div>
      )}

      <div className="form-actions">
        <button
          className="primary"
          disabled={!name || !mirrorIface || !receiveIface || loading}
          data-testid="port-mirror-submit"
          onClick={() => onSubmit({ name, mirror_interface_name: mirrorIface, receive_interface_name: receiveIface, mirror_direction: direction })}
        >
          Add Port Mirror
        </button>
      </div>
    </>
  );
}

// --- Port Mirror Read-Only View ---
function PortMirrorReadOnlyView({
  pm, sliceData, loading, onUpdate, onDelete,
}: {
  pm: SlicePortMirror;
  sliceData: SliceData | null;
  loading: boolean;
  onUpdate: (data: { mirror_interface_name: string; receive_interface_name: string; mirror_direction?: string }) => void;
  onDelete: () => void;
}) {
  const [mirrorIface, setMirrorIface] = useState(pm.mirror_interface_name || '');
  const [receiveIface, setReceiveIface] = useState(pm.receive_interface_name || '');
  const [direction, setDirection] = useState(pm.mirror_direction || 'both');
  useEffect(() => {
    setMirrorIface(pm.mirror_interface_name || '');
    setReceiveIface(pm.receive_interface_name || '');
    setDirection(pm.mirror_direction || 'both');
  }, [pm.name, pm.mirror_interface_name, pm.receive_interface_name, pm.mirror_direction]);
  const allIfaces: { name: string; nodeName: string }[] = [];
  for (const node of sliceData?.nodes ?? []) {
    for (const iface of node.interfaces ?? []) {
      allIfaces.push({ name: iface.name, nodeName: node.name });
    }
  }
  return (
    <>
      <div className="editor-section-label">Port Mirror: {pm.name}</div>
      <div className="form-group">
        <label>Mirror Interface</label>
        <InAppSelect value={mirrorIface} onChange={(e) => setMirrorIface(e.target.value)} disabled={loading}>
          <option value="">-- Select --</option>
          {allIfaces.map((i) => (
            <option key={i.name} value={i.name}>{i.name} ({i.nodeName})</option>
          ))}
        </InAppSelect>
      </div>
      <div className="form-group">
        <label>Receive Interface</label>
        <InAppSelect value={receiveIface} onChange={(e) => setReceiveIface(e.target.value)} disabled={loading}>
          <option value="">-- Select --</option>
          {allIfaces.filter((i) => i.name !== mirrorIface).map((i) => (
            <option key={i.name} value={i.name}>{i.name} ({i.nodeName})</option>
          ))}
        </InAppSelect>
      </div>
      <div className="form-group">
        <label>Direction</label>
        <InAppSelect value={direction} onChange={(e) => setDirection(e.target.value)} disabled={loading}>
          <option value="both">Both (ingress + egress)</option>
          <option value="ingress">Ingress only</option>
          <option value="egress">Egress only</option>
        </InAppSelect>
      </div>
      <div className="form-actions">
        <button
          className="primary"
          disabled={loading || !mirrorIface || !receiveIface}
          onClick={() => onUpdate({ mirror_interface_name: mirrorIface, receive_interface_name: receiveIface, mirror_direction: direction })}
        >
          Update Port Mirror
        </button>
        <button className="danger" disabled={loading} onClick={onDelete}>
          Delete Port Mirror
        </button>
      </div>
    </>
  );
}


// --- L3 IP Hints Editor (FABNetv4/v6 networks) ---
type HintMode = 'auto' | 'fixed' | 'range';

const DEFAULT_L3_CONFIG: L3Config = {
  mode: 'auto',
  route_mode: 'default_fabnet',
  custom_routes: [],
  default_fabnet_subnet: '10.128.0.0/10',
};

function L3ConfigEditor({
  network, sliceName, isDraft, loading,
}: {
  network: SliceNetwork;
  sliceName: string;
  isDraft: boolean;
  loading: boolean;
}) {
  const [l3, setL3] = useState<L3Config>(network.l3_config || DEFAULT_L3_CONFIG);
  const [hints, setHints] = useState<Record<string, IpHint>>(network.ip_hints || {});
  const [saving, setSaving] = useState(false);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState('');
  const [assignments, setAssignments] = useState<Record<string, string>>({});
  const [newRoute, setNewRoute] = useState('');

  // Fetch L3 config from backend on mount/network change
  useEffect(() => {
    setL3(network.l3_config || DEFAULT_L3_CONFIG);
    setHints(network.ip_hints || {});
    setError('');
    setAssignments({});
    // Load saved L3 config from backend
    api.getL3Config(sliceName, network.name).then(r => {
      if (r.l3_config && Object.keys(r.l3_config).length > 0) setL3(r.l3_config as L3Config);
    }).catch(() => {});
    // Load saved IP hints from backend
    api.getIpHints(sliceName, network.name).then(r => {
      if (r.hints && Object.keys(r.hints).length > 0) setHints(r.hints);
    }).catch(() => {});
  }, [sliceName, network.name]);

  const setIfaceIp = (iface: string, value: string) => {
    setHints(prev => {
      const next = { ...prev };
      next[iface] = { ...next[iface], ip: value || undefined };
      return next;
    });
  };

  // Generate suggested IPs from subnet for interfaces that don't have one yet
  const suggestIps = (): Record<string, string> => {
    const subnet = network.subnet || '';
    if (!subnet) return {};
    const parts = subnet.split('/');
    const octets = parts[0].split('.').map(Number);
    if (octets.length !== 4) return {};
    const prefix = `${octets[0]}.${octets[1]}.${octets[2]}`;
    const gw = network.gateway || '';
    const usedIps = new Set<string>();
    if (gw) usedIps.add(gw);
    for (const iface of network.interfaces) {
      if (iface.ip_addr) usedIps.add(iface.ip_addr);
    }
    // Also skip already-hinted IPs
    for (const h of Object.values(hints)) {
      if (h.ip) usedIps.add(h.ip);
    }
    const suggestions: Record<string, string> = {};
    let next = 2; // start from .2 (.1 is typically gateway)
    for (const iface of network.interfaces) {
      if (hints[iface.name]?.ip) {
        suggestions[iface.name] = hints[iface.name].ip!;
        continue;
      }
      while (next <= 254 && usedIps.has(`${prefix}.${next}`)) next++;
      if (next <= 254) {
        suggestions[iface.name] = `${prefix}.${next}`;
        usedIps.add(`${prefix}.${next}`);
        next++;
      }
    }
    return suggestions;
  };

  const handleSave = async () => {
    setSaving(true);
    setError('');
    try {
      await api.setL3Config(sliceName, network.name, l3);
      if (l3.mode === 'user_octet') {
        await api.setIpHints(sliceName, network.name, hints);
      }
    } catch (e: any) {
      setError(e.message || 'Failed to save');
    } finally {
      setSaving(false);
    }
  };

  const handleApply = async () => {
    setApplying(true);
    setError('');
    try {
      // Save first to ensure routes are stored
      await api.setL3Config(sliceName, network.name, l3);
      await api.setIpHints(sliceName, network.name, hints);
      const result = await api.applyIpHints(sliceName, network.name);
      setAssignments(result.assignments || {});
    } catch (e: any) {
      setError(e.message || 'Failed to apply');
    } finally {
      setApplying(false);
    }
  };

  const addCustomRoute = () => {
    const trimmed = newRoute.trim();
    if (!trimmed) return;
    setL3(prev => ({ ...prev, custom_routes: [...prev.custom_routes, trimmed] }));
    setNewRoute('');
  };

  const removeCustomRoute = (index: number) => {
    setL3(prev => ({ ...prev, custom_routes: prev.custom_routes.filter((_, i) => i !== index) }));
  };

  const hasSubnet = !!network.subnet;

  const modeButtonStyle = (active: boolean): React.CSSProperties => ({
    flex: 1,
    padding: '4px 6px',
    fontSize: '0.8em',
    border: `1px solid ${active ? 'var(--fabric-primary, #5798bc)' : 'var(--fabric-border, #ccc)'}`,
    borderRadius: 4,
    background: active ? 'var(--fabric-primary, #5798bc)' : 'transparent',
    color: active ? '#fff' : 'inherit',
    cursor: 'pointer',
  });

  return (
    <>
      {hasSubnet && (
        <>
          <div className="readonly-field">
            <span className="readonly-label">Subnet</span>
            <span className="readonly-value">{network.subnet}</span>
          </div>
          {network.gateway && (
            <div className="readonly-field">
              <span className="readonly-label">Gateway</span>
              <span className="readonly-value">{network.gateway}</span>
            </div>
          )}
        </>
      )}

      {!hasSubnet && isDraft && (
        <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginTop: 4, marginBottom: 8 }}>
          Subnet will be assigned by FABRIC at submit time.
        </div>
      )}

      {/* Section 1: Config Mode */}
      <div className="editor-section-divider" />
      <div className="editor-section-label">
        <Tooltip text="How IP addresses are assigned on this FABNet network">L3 Config Mode</Tooltip>
      </div>
      <div style={{ display: 'flex', gap: 4, marginBottom: 8 }}>
        <button style={modeButtonStyle(l3.mode === 'auto')} onClick={() => setL3(prev => ({ ...prev, mode: 'auto' }))} disabled={loading}>
          Auto
        </button>
        <button style={modeButtonStyle(l3.mode === 'manual')} onClick={() => setL3(prev => ({ ...prev, mode: 'manual' }))} disabled={loading}>
          Manual
        </button>
        <button style={modeButtonStyle(l3.mode === 'user_octet')} onClick={() => setL3(prev => ({ ...prev, mode: 'user_octet' }))} disabled={loading}>
          Per-Interface
        </button>
      </div>
      <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginBottom: 8 }}>
        {l3.mode === 'auto' && 'FABLib automatically assigns IPs and configures routing.'}
        {l3.mode === 'manual' && 'No automatic configuration. Configure in boot scripts.'}
        {l3.mode === 'user_octet' && 'Assign IP last octet (1-254) per interface.'}
      </div>

      {/* Section 2: Route Configuration (user_octet only) */}
      {l3.mode === 'user_octet' && (
        <>
          <div className="editor-section-divider" />
          <div className="editor-section-label">
            <Tooltip text="Subnet routes added to each interface after IP assignment">Route Configuration</Tooltip>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4, marginBottom: 8, fontSize: '0.82em' }}>
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
              <input
                type="radio"
                name={`route-mode-${network.name}`}
                checked={l3.route_mode === 'default_fabnet'}
                onChange={() => setL3(prev => ({ ...prev, route_mode: 'default_fabnet' }))}
                disabled={loading}
              />
              Default FABNet Subnet
            </label>
            {l3.route_mode === 'default_fabnet' && (
              <div style={{ marginLeft: 22 }}>
                <input
                  type="text"
                  value={l3.default_fabnet_subnet}
                  onChange={(e) => setL3(prev => ({ ...prev, default_fabnet_subnet: e.target.value }))}
                  style={{ width: 140, fontSize: '0.95em' }}
                  placeholder="10.128.0.0/10"
                  disabled={loading}
                />
              </div>
            )}
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
              <input
                type="radio"
                name={`route-mode-${network.name}`}
                checked={l3.route_mode === 'custom'}
                onChange={() => setL3(prev => ({ ...prev, route_mode: 'custom' }))}
                disabled={loading}
              />
              Custom Subnets
            </label>
            {l3.route_mode === 'custom' && (
              <div style={{ marginLeft: 22 }}>
                {l3.custom_routes.map((route, i) => (
                  <div key={i} style={{ display: 'flex', alignItems: 'center', gap: 4, marginBottom: 2 }}>
                    <span style={{ flex: 1 }}>{route}</span>
                    <button
                      style={{ background: 'none', border: 'none', cursor: 'pointer', color: 'var(--fabric-coral, #e25241)', fontSize: 14 }}
                      onClick={() => removeCustomRoute(i)}
                      title="Remove route"
                      disabled={loading}
                    >
                      {'\u2715'}
                    </button>
                  </div>
                ))}
                <div style={{ display: 'flex', gap: 4, marginTop: 2 }}>
                  <input
                    type="text"
                    value={newRoute}
                    onChange={(e) => setNewRoute(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') addCustomRoute(); }}
                    placeholder="e.g. 10.128.0.0/10"
                    style={{ flex: 1, fontSize: '0.95em' }}
                    disabled={loading}
                  />
                  <button className="primary-btn" onClick={addCustomRoute} disabled={loading || !newRoute.trim()} style={{ fontSize: '0.85em', padding: '2px 8px' }}>
                    Add
                  </button>
                </div>
              </div>
            )}
          </div>

          {/* Section 3: Interface Config */}
          {network.interfaces.length > 0 && (() => {
            const suggested = suggestIps();
            return (
              <>
                <div className="editor-section-divider" />
                <div className="editor-section-label">
                  <Tooltip text="Set IP address per interface (suggested from subnet)">Interface Config</Tooltip>
                </div>
                {network.interfaces.map((iface) => {
                  const h = hints[iface.name];
                  const assigned = assignments[iface.name];
                  const suggestion = suggested[iface.name] || '';
                  return (
                    <div key={iface.name} style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4, fontSize: '0.82em' }}>
                      <span style={{ minWidth: 80, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={iface.name}>
                        {iface.name}
                      </span>
                      <input
                        type="text"
                        value={h?.ip ?? ''}
                        onChange={(e) => setIfaceIp(iface.name, e.target.value)}
                        style={{ width: 120, fontSize: '0.95em', fontFamily: 'monospace' }}
                        placeholder={suggestion || '10.x.x.x'}
                        disabled={loading}
                      />
                      {assigned && (
                        <span style={{ color: 'var(--fabric-teal, #008e7a)', fontWeight: 600 }}>{assigned}</span>
                      )}
                      {!assigned && iface.ip_addr && (
                        <span style={{ color: 'var(--fabric-text-muted)' }}>{iface.ip_addr}</span>
                      )}
                    </div>
                  );
                })}
                {network.subnet && (
                  <button
                    style={{ fontSize: '0.78em', background: 'none', border: '1px solid var(--fabric-border)', borderRadius: 3, padding: '2px 8px', cursor: 'pointer', marginTop: 2, color: 'var(--fabric-primary, #5798bc)' }}
                    onClick={() => {
                      const s = suggestIps();
                      setHints(prev => {
                        const next = { ...prev };
                        for (const [iface, ip] of Object.entries(s)) {
                          if (!next[iface]?.ip) next[iface] = { ...next[iface], ip };
                        }
                        return next;
                      });
                    }}
                    disabled={loading}
                  >
                    Auto-fill suggested IPs
                  </button>
                )}
              </>
            );
          })()}
        </>
      )}

      {error && <div className="form-error" style={{ marginTop: 4 }}>{error}</div>}

      <div style={{ display: 'flex', gap: 6, marginTop: 6, marginBottom: 8 }}>
        <button
          className="primary-btn"
          disabled={saving || loading}
          onClick={handleSave}
          style={{ flex: 1 }}
        >
          {saving ? 'Saving…' : 'Save'}
        </button>
        {hasSubnet && l3.mode === 'user_octet' && (
          <button
            className="primary-btn"
            disabled={applying || loading}
            onClick={handleApply}
            style={{ flex: 1 }}
          >
            {applying ? 'Applying…' : 'Apply'}
          </button>
        )}
      </div>
    </>
  );
}


// --- Network read-only view (existing networks) ---
function NetworkReadOnlyView({
  network, sliceData, loading, isDraft, sliceName, sites, onSliceUpdated, onDelete,
}: {
  network: SliceNetwork;
  sliceData: SliceData | null;
  loading: boolean;
  isDraft: boolean;
  sliceName: string;
  sites: SiteInfo[];
  onSliceUpdated: (data: SliceData) => void;
  onDelete: () => void;
}) {
  // Derive current IP mode from interface modes
  const modes = network.interfaces.map(i => i.mode).filter(Boolean);
  const derivedMode: 'none' | 'auto' | 'config' =
    modes.length === 0 ? 'none'
    : modes.every(m => m === 'auto') ? 'auto'
    : modes.some(m => m === 'config') ? 'config'
    : 'none';

  const [ipMode, setIpMode] = useState<'none' | 'auto' | 'config'>(derivedMode);
  const [subnet, setSubnet] = useState(network.subnet || '');
  const [gateway, setGateway] = useState(network.gateway || '');
  const [interfaceIps, setInterfaceIps] = useState<Record<string, string>>(() => {
    const ips: Record<string, string> = {};
    for (const iface of network.interfaces) {
      if (iface.ip_addr) ips[iface.name] = iface.ip_addr;
    }
    return ips;
  });
  const [saving, setSaving] = useState(false);
  const [membershipSaving, setMembershipSaving] = useState(false);
  const [error, setError] = useState('');
  const [selectedIfaces, setSelectedIfaces] = useState<string[]>(() => network.interfaces.map(i => i.name));
  const [networkVlan, setNetworkVlan] = useState('');
  const [ptpBandwidth, setPtpBandwidth] = useState<number>(typeof network.bandwidth === 'number' ? network.bandwidth : 10);
  const [ptpRouteHops, setPtpRouteHops] = useState<string[]>(network.route_hops || []);

  // Reset local state when selected network changes
  useEffect(() => {
    const m = network.interfaces.map(i => i.mode).filter(Boolean);
    const dm: 'none' | 'auto' | 'config' =
      m.length === 0 ? 'none'
      : m.every(v => v === 'auto') ? 'auto'
      : m.some(v => v === 'config') ? 'config'
      : 'none';
    setIpMode(dm);
    setSubnet(network.subnet || '');
    setGateway(network.gateway || '');
    const ips: Record<string, string> = {};
    for (const iface of network.interfaces) {
      if (iface.ip_addr) ips[iface.name] = iface.ip_addr;
    }
    setInterfaceIps(ips);
    setSelectedIfaces(network.interfaces.map(i => i.name));
    const firstVlan = network.interfaces.find(i => i.vlan)?.vlan || '';
    setNetworkVlan(firstVlan);
    setPtpBandwidth(typeof network.bandwidth === 'number' ? network.bandwidth : 10);
    setPtpRouteHops(network.route_hops || []);
    setError('');
  }, [network.name, network.subnet, network.gateway, network.interfaces, network.bandwidth, network.route_hops]);

  const hasChanges = ipMode !== derivedMode || subnet !== (network.subnet || '') || gateway !== (network.gateway || '');
  const currentVlan = network.interfaces.find(i => i.vlan)?.vlan || '';
  const currentIfaceNames = network.interfaces.map(i => i.name).sort().join('|');
  const selectedIfaceNames = [...selectedIfaces].sort().join('|');
  const hasMembershipChanges = currentIfaceNames !== selectedIfaceNames;
  const hasVlanChanges = networkVlan !== currentVlan;

  const ifaceSiteMap: Record<string, string> = {};
  for (const node of sliceData?.nodes ?? []) {
    for (const iface of node.interfaces ?? []) {
      ifaceSiteMap[iface.name] = node.site;
    }
  }
  for (const fp of sliceData?.facility_ports ?? []) {
    for (const iface of fp.interfaces ?? []) {
      ifaceSiteMap[iface.name] = fp.site;
    }
  }

  const endpointSites = selectedIfaces.map((ifaceName) => ifaceSiteMap[ifaceName] || '').filter(Boolean);
  const ptpReady = network.type === 'L2PTP' && selectedIfaces.length === 2 && endpointSites.length === 2 && endpointSites[0] !== endpointSites[1];
  const routeHopOptions = sites
    .map((site) => site.name)
    .filter((siteName) => !endpointSites.includes(siteName));
  const currentRouteHopKey = (network.route_hops || []).join('|');
  const selectedRouteHopKey = ptpRouteHops.join('|');
  const currentBandwidth = typeof network.bandwidth === 'number' ? network.bandwidth : null;
  const hasPtpChanges = network.type === 'L2PTP' && (currentBandwidth !== ptpBandwidth || currentRouteHopKey !== selectedRouteHopKey);


  const allNetworkableIfaces = (() => {
    const rows: Array<{ name: string; label: string; attachedTo: string; kind: 'node' | 'facility-port' }> = [];
    for (const node of sliceData?.nodes ?? []) {
      for (const iface of node.interfaces ?? []) {
        rows.push({
          name: iface.name,
          label: `${iface.name} (${node.name})`,
          attachedTo: iface.network_name || '',
          kind: 'node',
        });
      }
    }
    for (const fp of sliceData?.facility_ports ?? []) {
      for (const iface of fp.interfaces ?? []) {
        rows.push({
          name: iface.name,
          label: `${iface.name} (${fp.name} facility port)`,
          attachedTo: iface.network_name || '',
          kind: 'facility-port',
        });
      }
    }
    return rows.filter(row => !row.attachedTo || row.attachedTo === network.name || selectedIfaces.includes(row.name));
  })();

  const handleSave = async () => {
    setSaving(true);
    setError('');
    try {
      const result = await api.updateNetwork(sliceName, network.name, {
        subnet: subnet || undefined,
        gateway: gateway || undefined,
        ip_mode: ipMode,
        ...(ipMode === 'config' ? { interface_ips: interfaceIps } : {}),
      });
      onSliceUpdated(result);
    } catch (e: any) {
      setError(e.message || 'Failed to update network');
    } finally {
      setSaving(false);
    }
  };

  const handleSaveMembership = async () => {
    setMembershipSaving(true);
    setError('');
    try {
      const result = await api.updateNetwork(sliceName, network.name, {
        interfaces: selectedIfaces,
        ...(networkVlan ? { vlan: networkVlan } : {}),
        ...(network.type === 'L2PTP' ? { bandwidth: ptpBandwidth, route_hops: ptpRouteHops } : {}),
      });
      onSliceUpdated(result);
    } catch (e: any) {
      setError(e.message || 'Failed to update network membership');
    } finally {
      setMembershipSaving(false);
    }
  };

  const isL2 = network.layer === 'L2';
  const canEdit = isDraft && isL2;

  return (
    <>
      <div className="editor-section-label">Network: {network.name}</div>

      <div className="readonly-field">
        <span className="readonly-label">Type</span>
        <span className="readonly-value">{network.type}</span>
      </div>
      <div className="readonly-field">
        <span className="readonly-label">Layer</span>
        <span className="readonly-value">{network.layer}</span>
      </div>
      {typeof network.bandwidth === 'number' && (
        <div className="readonly-field">
          <span className="readonly-label">Bandwidth</span>
          <span className="readonly-value">{network.bandwidth} Gbps</span>
        </div>
      )}
      {network.route_hops && network.route_hops.length > 0 && (
        <div className="readonly-field">
          <span className="readonly-label">Route Hops</span>
          <span className="readonly-value">{network.route_hops.join(' → ')}</span>
        </div>
      )}
      {network.type !== 'L2Bridge' && !(isDraft && network.type === 'L2PTP') && (
        <BackbonePaths sites={endpointSites} />
      )}

      {isDraft && (
        <>
          <div className="editor-section-divider" />
          <div className="editor-section-label">Interfaces</div>
          {allNetworkableIfaces.length === 0 ? (
            <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginBottom: 8 }}>
              No available interfaces. Add NIC components or facility ports first.
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4, marginBottom: 8 }}>
              {allNetworkableIfaces.map((iface) => {
                const checked = selectedIfaces.includes(iface.name);
                return (
                  <label key={iface.name} style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11 }}>
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={loading || membershipSaving}
                      onChange={() => {
                        setSelectedIfaces(prev => checked ? prev.filter(n => n !== iface.name) : [...prev, iface.name]);
                      }}
                    />
                    <span style={{ flex: 1 }}>{iface.label}</span>
                    <span style={{ color: 'var(--fabric-text-muted)' }}>{iface.kind === 'facility-port' ? 'facility' : 'node'}</span>
                  </label>
                );
              })}
            </div>
          )}
          {isL2 && (
            <div className="form-group">
              <label><Tooltip text="Optional VLAN tag to apply to this L2 network's interfaces">VLAN</Tooltip></label>
              <input type="text" value={networkVlan} onChange={(e) => setNetworkVlan(e.target.value)} placeholder="Auto" />
            </div>
          )}
          {isL2 && network.type === 'L2PTP' && (
            <>
              <div className="form-group">
                <label><Tooltip text="Requested point-to-point link bandwidth in Gbps">Bandwidth (Gbps)</Tooltip></label>
                <input
                  type="number"
                  min={1}
                  step={1}
                  value={ptpBandwidth}
                  onChange={(e) => setPtpBandwidth(Math.max(1, Number(e.target.value) || 1))}
                />
              </div>
              {ptpReady ? (
                <>
                  <div className="form-group">
                    <label><Tooltip text="Ordered intermediate sites for L2PTP route selection">Route hops (ordered)</Tooltip></label>
                    <InAppSelect
                      multiple
                      value={ptpRouteHops}
                      onChange={(e) => setPtpRouteHops(Array.from(e.target.selectedOptions, (option) => option.value))}
                    >
                      {routeHopOptions.map((siteName) => <option key={siteName} value={siteName}>{siteName}</option>)}
                    </InAppSelect>
                  </div>
                  {ptpRouteHops.length > 0 && (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 4, marginBottom: 8 }}>
                      {ptpRouteHops.map((hop, index) => (
                        <div key={`${hop}-${index}`} style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                          <span style={{ minWidth: 20, color: 'var(--fabric-text-muted)', fontSize: 11 }}>{index + 1}.</span>
                          <span style={{ flex: 1 }}>{hop}</span>
                          <button type="button" disabled={index === 0} onClick={() => setPtpRouteHops((prev) => {
                            const next = [...prev];
                            [next[index - 1], next[index]] = [next[index], next[index - 1]];
                            return next;
                          })}>↑</button>
                          <button type="button" disabled={index === ptpRouteHops.length - 1} onClick={() => setPtpRouteHops((prev) => {
                            const next = [...prev];
                            [next[index], next[index + 1]] = [next[index + 1], next[index]];
                            return next;
                          })}>↓</button>
                        </div>
                      ))}
                    </div>
                  )}
                </>
              ) : (
                <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginBottom: 8 }}>
                  L2PTP options activate when exactly two interfaces on different sites are selected.
                </div>
              )}
              {ptpReady && (
                <BackbonePaths
                  sites={endpointSites}
                  selectable
                  bandwidth={ptpBandwidth}
                  routeHops={ptpRouteHops}
                  onSelectRoute={setPtpRouteHops}
                />
              )}
            </>
          )}
          <button
            className="primary-btn"
            disabled={loading || membershipSaving || (!hasMembershipChanges && !hasVlanChanges && !hasPtpChanges)}
            onClick={handleSaveMembership}
            style={{ marginBottom: 8 }}
          >
            {membershipSaving ? 'Saving...' : 'Apply Interface Membership'}
          </button>
        </>
      )}

      {isL2 && canEdit ? (
        <>
          <div className="form-group" data-help-id="editor.net.ip-mode">
            <label><Tooltip text="How IPs are assigned to interfaces">IP Mode</Tooltip></label>
            <InAppSelect value={ipMode} onChange={(e) => setIpMode(e.target.value as 'none' | 'auto' | 'config')}>
              <option value="none">None (configure after boot)</option>
              <option value="auto">Auto (FABlib assigns)</option>
              <option value="config">User-Defined (specify per interface)</option>
            </InAppSelect>
          </div>

          {(ipMode === 'auto' || ipMode === 'config') && (
            <>
              <div className="form-group">
                <label>
                  <Tooltip text="CIDR subnet for the network, e.g. 192.168.1.0/24">Subnet</Tooltip>
                  {' '}<span style={{ fontWeight: 400, color: 'var(--fabric-text-muted)', fontSize: 11 }}>e.g. 192.168.1.0/24</span>
                </label>
                <input type="text" value={subnet} onChange={(e) => setSubnet(e.target.value)} />
              </div>
              <div className="form-group">
                <label>
                  <Tooltip text="Optional gateway address, e.g. 192.168.1.1">Gateway (optional)</Tooltip>
                  {' '}<span style={{ fontWeight: 400, color: 'var(--fabric-text-muted)', fontSize: 11 }}>e.g. 192.168.1.1</span>
                </label>
                <input type="text" value={gateway} onChange={(e) => setGateway(e.target.value)} />
              </div>
            </>
          )}

          {ipMode === 'config' && network.interfaces.length > 0 && (
            <div className="form-group" data-help-id="editor.net.interface-ips">
              <label>
                <Tooltip text="Assign an IP within the subnet to each interface, e.g. 192.168.1.10">Interface IPs</Tooltip>
                {' '}<span style={{ fontWeight: 400, color: 'var(--fabric-text-muted)', fontSize: 11 }}>e.g. 192.168.1.10</span>
              </label>
              {network.interfaces.map((iface) => (
                <div key={iface.name} style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4 }}>
                  <span style={{ fontSize: '0.82em', minWidth: 100 }}>{iface.name}</span>
                  <input
                    type="text"
                    value={interfaceIps[iface.name] || ''}
                    onChange={(e) => setInterfaceIps(prev => ({ ...prev, [iface.name]: e.target.value }))}
                    style={{ flex: 1 }}
                  />
                </div>
              ))}
            </div>
          )}

          {error && <div className="form-error">{error}</div>}

          <button
            className="primary-btn"
            disabled={saving || loading}
            onClick={handleSave}
            style={{ marginTop: 4, marginBottom: 8 }}
          >
            {saving ? 'Saving…' : 'Apply IP Settings'}
          </button>
        </>
      ) : isL2 ? (
        <>
          <div className="readonly-field">
            <span className="readonly-label">IP Mode</span>
            <span className="readonly-value">{derivedMode === 'auto' ? 'Auto' : derivedMode === 'config' ? 'User-Defined' : 'None'}</span>
          </div>
          {network.subnet && (
            <div className="readonly-field">
              <span className="readonly-label">Subnet</span>
              <span className="readonly-value">{network.subnet}</span>
            </div>
          )}
          {network.gateway && (
            <div className="readonly-field">
              <span className="readonly-label">Gateway</span>
              <span className="readonly-value">{network.gateway}</span>
            </div>
          )}
        </>
      ) : (
        <L3ConfigEditor
          network={network}
          sliceName={sliceName}
          isDraft={isDraft}
          loading={loading}
        />
      )}

      {network.interfaces.length > 0 && network.layer === 'L2' && !isDraft && (
        <>
          <div className="editor-section-divider" />
          <div className="editor-section-label">Interfaces</div>
          {network.interfaces.map((iface) => (
            <div key={iface.name} className="readonly-field">
              <span className="readonly-label">{iface.name}</span>
              <span className="readonly-value">
                {iface.node_name}
                {iface.mode ? ` [${iface.mode}]` : ''}
                {iface.ip_addr ? ` ${iface.ip_addr}` : ''}
              </span>
            </div>
          ))}
        </>
      )}

      {isExtNetworkType(network.type) && !sliceData?.read_only && (
        <ExtPublicIpSection
          network={network}
          sliceId={sliceData?.id || ''}
          isDraft={isDraft}
          onSliceUpdated={onSliceUpdated}
        />
      )}

      {!sliceData?.read_only && (
        <>
          <div className="editor-section-divider" />
          <button className="danger-btn" disabled={loading} onClick={onDelete}>
            Delete Network
          </button>
        </>
      )}
    </>
  );
}

// Public IPs on a FABNetv4Ext/FABNetv6Ext network: the same dialog the
// right-click menu opens, reachable from the editor too.
function ExtPublicIpSection({ network, sliceId, isDraft, onSliceUpdated }: {
  network: SliceNetwork;
  sliceId: string;
  isDraft: boolean;
  onSliceUpdated: (data: SliceData) => void;
}) {
  const [open, setOpen] = useState(false);
  const publicIps = network.public_ips || [];
  return (
    <>
      <div className="editor-section-divider" />
      <div className="editor-section-label">
        <Tooltip text="An Ext network is only reachable from the Internet once public IPs are requested and put on the VMs">Public IPs</Tooltip>
      </div>
      {isDraft || !sliceId ? (
        <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginBottom: 8 }}>
          Public IPs can be requested once the slice is submitted.
        </div>
      ) : (
        <>
          <div className="readonly-field" data-testid="editor-public-ips">
            <span className="readonly-label">Granted</span>
            <span className="readonly-value">{publicIps.length ? publicIps.join(', ') : 'None yet'}</span>
          </div>
          <button
            className="primary"
            style={{ width: '100%', marginTop: 4 }}
            data-testid="editor-public-ips-button"
            onClick={() => setOpen(true)}
          >
            {publicIps.length ? 'Manage Public IPs…' : 'Request Public IPs…'}
          </button>
        </>
      )}
      {open && (
        <PublicIpModal
          sliceId={sliceId}
          networkName={network.name}
          onClose={() => setOpen(false)}
          onSliceChanged={onSliceUpdated}
        />
      )}
    </>
  );
}


// --- Facility Port read-only view ---
function FacilityPortReadOnlyView({
  fp, sliceName, sliceData, loading, onUpdate, onDelete,
}: {
  fp: FabricFacilityPortSliver;
  sliceName: string;
  sliceData: SliceData | null;
  loading: boolean;
  onUpdate: (data: { site?: string; vlan?: string; bandwidth?: number }) => void;
  onDelete: () => void;
}) {
  const derived = !!fp.derived_from_graph;
  const [site, setSite] = useState(fp.site || '');
  const [vlan, setVlan] = useState(fp.vlan || '');
  const [bandwidth, setBandwidth] = useState(Number(fp.bandwidth) || 10);
  useEffect(() => {
    setSite(fp.site || '');
    setVlan(fp.vlan || '');
    setBandwidth(Number(fp.bandwidth) || 10);
  }, [fp.name, fp.site, fp.vlan, fp.bandwidth]);
  const connectedNetworks = (sliceData?.networks ?? []).filter(net =>
    net.interfaces.some(iface => fp.interfaces.some(fpIface => fpIface.name === iface.name))
  );
  return (
    <>
      <div className="editor-section-label">Facility Port: {fp.name}</div>

      <div className="form-group">
        <label><Tooltip text="FABRIC site for this facility port">Site</Tooltip></label>
        <input type="text" value={site} onChange={(e) => setSite(e.target.value)} disabled={loading || !sliceName || derived} />
      </div>
      <div className="form-group">
        <label><Tooltip text="VLAN tag for the facility port">VLAN</Tooltip></label>
        <input type="text" value={vlan} onChange={(e) => setVlan(e.target.value)} placeholder="Auto" disabled={loading || derived} />
      </div>
      <div className="form-group">
        <label><Tooltip text="Bandwidth in Gbps">Bandwidth (Gbps)</Tooltip> <span className="range-value">{bandwidth}</span></label>
        <input type="range" min={1} max={100} value={bandwidth} onChange={(e) => setBandwidth(+e.target.value)} disabled={loading || derived} />
      </div>
      {derived && (
        <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginBottom: 8 }}>
          This external endpoint is reported by FABRIC as a network interface and rendered as a facility port in the topology. It is shown here with the other slivers, but it cannot be updated or deleted through the facility-port API.
        </div>
      )}
      {!derived && connectedNetworks.length > 0 && (
        <div style={{ fontSize: 11, color: 'var(--fabric-text-muted)', marginBottom: 8 }}>
          Replacing this facility port will preserve attachment to {connectedNetworks.map(n => n.name).join(', ')}.
        </div>
      )}
      {!derived && (
        <button
          className="primary-btn"
          disabled={loading || !site}
          onClick={() => onUpdate({ site, vlan: vlan || undefined, bandwidth })}
          style={{ marginBottom: 8 }}
        >
          Update Facility Port
        </button>
      )}

      {fp.interfaces.length > 0 && (
        <>
          <div className="editor-section-divider" />
          <div className="editor-section-label">Interfaces</div>
          {fp.interfaces.map((iface) => (
            <div key={iface.name} className="readonly-field">
              <span className="readonly-label">{iface.name}</span>
              <span className="readonly-value">{iface.network_name || '(unconnected)'}</span>
            </div>
          ))}
        </>
      )}

      {!derived && (
        <>
          <div className="editor-section-divider" />
          <button className="danger-btn" disabled={loading} onClick={onDelete}>
            Delete Facility Port
          </button>
        </>
      )}
    </>
  );
}
