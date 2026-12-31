'use client';
import InAppSelect from './InAppSelect';
import React, { useState, useEffect } from 'react';
import type { SliceData, SliceNode, SliceNetwork, SiteDetail, SiteMetrics, LinkMetrics } from '../types/fabric';
import { getSiteDetail } from '../api/client';
import FailureExplanationCard from './FailureExplanationCard';
import { pickRootError } from '../utils/assistantHandoff';
import '../styles/editor.css';

import { isExtNetworkType } from '../utils/extNetwork';
interface DragHandleProps {
  draggable: boolean;
  onDragStart: (e: React.DragEvent) => void;
  onDragEnd: (e: React.DragEvent) => void;
}

interface DetailPanelProps {
  sliceData: SliceData | null;
  selectedElement: Record<string, string> | null;
  onCollapse?: () => void;
  siteMetricsCache: Record<string, SiteMetrics>;
  linkMetricsCache: Record<string, LinkMetrics>;
  metricsRefreshRate: number;
  onMetricsRefreshRateChange: (rate: number) => void;
  onRefreshMetrics: () => void;
  metricsLoading: boolean;
  dragHandleProps?: DragHandleProps;
  panelIcon?: string;
}

export default React.memo(function DetailPanel({
  sliceData, selectedElement, onCollapse,
  siteMetricsCache, linkMetricsCache,
  metricsRefreshRate, onMetricsRefreshRateChange, onRefreshMetrics, metricsLoading,
  dragHandleProps, panelIcon,
}: DetailPanelProps) {
  if (!selectedElement) {
    return (
      <div className="detail-panel" data-help-id="detail.panel">
        <div className="detail-header" {...(dragHandleProps || {})}>
          <span style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
            <span className="panel-drag-handle">{'\u283F'}</span>
            Details
          </span>
          {onCollapse && <button className="collapse-btn" onClick={(e) => { e.stopPropagation(); onCollapse(); }} title="Close panel">{'\u2715'}</button>}
        </div>
        <div className="detail-body">
          <div className="detail-empty">Click an element to view details</div>
        </div>
      </div>
    );
  }

  const elementType = selectedElement.element_type;

  const typeLabels: Record<string, string> = {
    node: 'Node',
    network: 'Network',
    interface: 'Interface',
    slice: 'Slice',
    site: 'Site',
    infra_link: 'Link',
    'port-mirror': 'Port Mirror',
    chameleon_instance: 'Chameleon Instance',
    chameleon_site: 'Chameleon Site',
    chameleon_node: 'Chameleon Node',
  };

  const hasTabs = elementType === 'site' || elementType === 'infra_link';

  return (
    <div className="detail-panel" data-help-id="detail.panel">
      <div className="detail-header" {...(dragHandleProps || {})}>
        <span style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
          <span className="panel-drag-handle">{'\u283F'}</span>
          {typeLabels[elementType] ?? elementType}
          {' — '}
          {selectedElement.name || selectedElement.label}
        </span>
        {onCollapse && <button className="collapse-btn" onClick={(e) => { e.stopPropagation(); onCollapse(); }} title="Close panel">{'\u2715'}</button>}
      </div>
      <div className="detail-body">
        {elementType === 'node' && sliceData && <NodeDetail node={findNode(sliceData, selectedElement.name)} data={selectedElement} sliceData={sliceData} />}
        {elementType === 'network' && sliceData && <NetworkDetail network={findNetwork(sliceData, selectedElement.name)} data={selectedElement} />}
        {elementType === 'interface' && <InterfaceDetail data={selectedElement} />}
        {elementType === 'port-mirror' && <PortMirrorDetail data={selectedElement} />}
        {elementType === 'slice' && sliceData && <SliceDetailView data={selectedElement} sliceData={sliceData} />}
        {elementType === 'site' && (
          <SiteTabbedDetail
            data={selectedElement}
            metrics={siteMetricsCache[selectedElement.name] ?? null}
            metricsRefreshRate={metricsRefreshRate}
            onMetricsRefreshRateChange={onMetricsRefreshRateChange}
            onRefreshMetrics={onRefreshMetrics}
            metricsLoading={metricsLoading}
          />
        )}
        {elementType === 'infra_link' && (
          <LinkTabbedDetail
            data={selectedElement}
            metrics={linkMetricsCache[`${selectedElement.site_a}-${selectedElement.site_b}`] ?? null}
            metricsRefreshRate={metricsRefreshRate}
            onMetricsRefreshRateChange={onMetricsRefreshRateChange}
            onRefreshMetrics={onRefreshMetrics}
            metricsLoading={metricsLoading}
          />
        )}
        {elementType === 'chameleon_instance' && (
          <PropTable rows={[
            ['Name', selectedElement.name],
            ['Site', selectedElement.site],
            ['Status', selectedElement.status],
            ['Image', selectedElement.image || '\u2014'],
            ['IP Addresses', selectedElement.ip || '\u2014'],
            ['Floating IP', selectedElement.floating_ip || '\u2014'],
            ['Created', selectedElement.created || '\u2014'],
            ['Instance ID', selectedElement.instance_id || '\u2014'],
          ]} />
        )}
        {elementType === 'chameleon_site' && (
          <PropTable rows={[
            ['Name', selectedElement.name],
            ['Provider', selectedElement.provider || 'Chameleon Cloud'],
            ['Location', selectedElement.city || '\u2014'],
          ]} />
        )}
        {elementType === 'chameleon_node' && (
          <PropTable rows={[
            ['Name', selectedElement.name],
            ['Site', selectedElement.site],
            ['Node Type', selectedElement.node_type || '\u2014'],
            ['Image', selectedElement.image || '\u2014'],
          ]} />
        )}
      </div>
    </div>
  );
});

function PropTable({ rows }: { rows: [string, string | number | undefined][] }) {
  return (
    <table>
      <tbody>
        {rows.map(([label, value]) => (
          <tr key={label}>
            <td className="label-cell">{label}</td>
            <td>{value ?? '—'}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function NodeDetail({ node, data, sliceData }: { node: SliceNode | null; data: Record<string, string>; sliceData: SliceData }) {
  const errorMessage = node?.error_message || '';
  return (
    <>
      <PropTable rows={[
        ['Name', data.name],
        ['Site', data.site],
        ['Host', data.host || '—'],
        ['State', data.state],
        ['Cores', data.cores],
        ['RAM', `${data.ram} GB`],
        ['Disk', `${data.disk} GB`],
        ['Image', data.image || '—'],
        ['Mgmt IP', data.management_ip || '—'],
        ['Username', data.username || '—'],
      ]} />

      {errorMessage && (
        <FailureExplanationCard
          raw={errorMessage}
          explanation={node?.error_explanation}
          source="slice"
          slice={{ id: sliceData.id, name: sliceData.name, state: sliceData.state }}
          sliver={node?.name}
          data-testid="node-error-card"
        />
      )}

      {node?.components && node.components.length > 0 && (
        <>
          <div className="section-title">Components</div>
          <table>
            <thead>
              <tr><th>Name</th><th>Model</th></tr>
            </thead>
            <tbody>
              {node.components.map((c) => (
                <tr key={c.name}>
                  <td>{c.name}</td>
                  <td>{c.model}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      {node?.interfaces && node.interfaces.length > 0 && (
        <>
          <div className="section-title">Interfaces</div>
          <table>
            <thead>
              <tr><th>Name</th><th>Network</th><th>VLAN</th></tr>
            </thead>
            <tbody>
              {node.interfaces.map((i) => (
                <tr key={i.name}>
                  <td>{i.name}</td>
                  <td>{i.network_name || '—'}</td>
                  <td>{i.vlan || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </>
  );
}

function NetworkDetail({ network, data }: { network: SliceNetwork | null; data: Record<string, string> }) {
  return (
    <>
      <PropTable rows={[
        ['Name', data.name],
        ['Type', data.type],
        ['Layer', data.layer],
        ['Subnet', data.subnet || '—'],
        ['Gateway', data.gateway || '—'],
        ...(isExtNetworkType(data.type)
          ? [['Public IPs', (network?.public_ips?.length ? network.public_ips.join(', ') : data.public_ips) || 'none requested'] as [string, string]]
          : []),
      ]} />

      {network?.interfaces && network.interfaces.length > 0 && (
        <>
          <div className="section-title">Connected Interfaces</div>
          <table>
            <thead>
              <tr><th>Interface</th><th>Node</th><th>IP</th></tr>
            </thead>
            <tbody>
              {network.interfaces.map((i) => (
                <tr key={i.name}>
                  <td>{i.name}</td>
                  <td>{i.node_name}</td>
                  <td>{i.ip_addr || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </>
  );
}

function InterfaceDetail({ data }: { data: Record<string, string> }) {
  return (
    <PropTable rows={[
      ['Interface', data.interface_name],
      ['Node', data.node_name],
      ['Network', data.network_name],
      ['VLAN', data.vlan || '—'],
      ['MAC', data.mac || '—'],
      ['IP', data.ip_addr || '—'],
      ['Bandwidth', data.bandwidth || '—'],
    ]} />
  );
}

function PortMirrorDetail({ data }: { data: Record<string, string> }) {
  return (
    <PropTable rows={[
      ['Name', data.name],
      ['Mirror Interface', data.mirror_interface_name || '—'],
      ['Receive Interface', data.receive_interface_name || '—'],
      ['Direction', data.mirror_direction || 'both'],
    ]} />
  );
}

const TERMINAL_STATES = new Set(['Dead', 'Closing', 'StableError']);

function SliceDetailView({ data, sliceData }: { data: Record<string, string>; sliceData: SliceData }) {
  const isTerminal = TERMINAL_STATES.has(sliceData.state);
  const hasErrors = sliceData.error_messages && sliceData.error_messages.length > 0;

  return (
    <>
      <PropTable rows={[
        ['Name', sliceData.name],
        ['ID', sliceData.id],
        ['State', sliceData.state],
        ['Lease End', sliceData.lease_end || '—'],
        ['Nodes', String(sliceData.nodes.length)],
        ['Networks', String(sliceData.networks.length)],
      ]} />

      {isTerminal && !hasErrors && (
        <div className="slice-terminal-notice">
          This slice is <strong>{sliceData.state}</strong> — it has been shut down and resources have been released. No errors were reported.
        </div>
      )}

      {hasErrors && (() => {
        const root = pickRootError(sliceData.error_messages);
        if (!root) return null;
        return (
          <>
            <div className="slice-terminal-notice" style={{ borderLeftColor: '#e25241', color: '#e25241' }}>
              This slice has failed — the <strong>Slice Errors</strong> tab in the console lists every error.
            </div>
            <FailureExplanationCard
              raw={root.message}
              explanation={root.explanation}
              source="slice"
              slice={{ id: sliceData.id, name: sliceData.name, state: sliceData.state }}
              sliver={root.sliver}
              data-testid="slice-root-error-card"
            />
          </>
        );
      })()}
    </>
  );
}

/* ============ Metrics Refresh Controls ============ */

function MetricsControls({
  metricsRefreshRate, onMetricsRefreshRateChange, onRefreshMetrics, metricsLoading,
}: {
  metricsRefreshRate: number;
  onMetricsRefreshRateChange: (rate: number) => void;
  onRefreshMetrics: () => void;
  metricsLoading: boolean;
}) {
  return (
    <div className="metrics-controls">
      <button onClick={onRefreshMetrics} disabled={metricsLoading} title="Refresh metrics now">
        {metricsLoading ? '↻...' : '↻'}
      </button>
      <InAppSelect
        value={metricsRefreshRate}
        onChange={(e) => onMetricsRefreshRateChange(Number(e.target.value))}
        title="How often to refresh site and link metrics (seconds)"
      >
        <option value={0}>Manual</option>
        <option value={5}>5s</option>
        <option value={10}>10s</option>
        <option value={30}>30s</option>
        <option value={60}>1 min</option>
        <option value={300}>5 min</option>
        <option value={600}>10 min</option>
      </InAppSelect>
    </div>
  );
}

/* ============ Site Tabbed Detail ============ */

function SiteTabbedDetail({
  data, metrics, metricsRefreshRate, onMetricsRefreshRateChange, onRefreshMetrics, metricsLoading,
}: {
  data: Record<string, string>;
  metrics: SiteMetrics | null;
  metricsRefreshRate: number;
  onMetricsRefreshRateChange: (rate: number) => void;
  onRefreshMetrics: () => void;
  metricsLoading: boolean;
}) {
  const [tab, setTab] = useState<'resources' | 'metrics'>('resources');
  const elementKey = data.name;

  // Reset tab when site changes
  useEffect(() => { setTab('resources'); }, [elementKey]);

  return (
    <>
      <div className="detail-tabs">
        <button className={tab === 'resources' ? 'active' : ''} onClick={() => setTab('resources')}>Resources</button>
        <button className={tab === 'metrics' ? 'active' : ''} onClick={() => setTab('metrics')}>Metrics</button>
      </div>
      {tab === 'resources' && <SiteResourcesTab data={data} />}
      {tab === 'metrics' && (
        <SiteMetricsTab
          metrics={metrics}
          metricsRefreshRate={metricsRefreshRate}
          onMetricsRefreshRateChange={onMetricsRefreshRateChange}
          onRefreshMetrics={onRefreshMetrics}
          metricsLoading={metricsLoading}
        />
      )}
    </>
  );
}

function SiteResourcesTab({ data }: { data: Record<string, string> }) {
  const [siteDetail, setSiteDetail] = useState<SiteDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    getSiteDetail(data.name)
      .then((d) => { if (!cancelled) setSiteDetail(d); })
      .catch((e) => { if (!cancelled) setError(String(e)); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [data.name]);

  return (
    <>
      <PropTable rows={[
        ['Name', data.name],
        ['State', data.state || '—'],
        ['Hosts', data.hosts || '—'],
        ['Location', `${data.lat}, ${data.lon}`],
      ]} />
      <div className="section-title">Compute Resources</div>
      <PropTable rows={[
        ['Cores', `${data.cores_available} / ${data.cores_capacity} available`],
        ['RAM', `${data.ram_available} / ${data.ram_capacity} GB available`],
        ['Disk', `${data.disk_available} / ${data.disk_capacity} GB available`],
      ]} />

      {loading && <div className="detail-loading">Loading component details...</div>}
      {error && <div className="metrics-error">Failed to load components</div>}
      {siteDetail && Object.keys(siteDetail.components).length > 0 && (
        <>
          <div className="section-title">Components</div>
          <table>
            <thead>
              <tr><th>Type</th><th>Avail</th><th>Alloc</th><th>Total</th></tr>
            </thead>
            <tbody>
              {Object.entries(siteDetail.components).map(([name, res]) => (
                <tr key={name}>
                  <td>{name}</td>
                  <td>{res.available}</td>
                  <td>{res.allocated}</td>
                  <td>{res.capacity}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {siteDetail && Object.keys(siteDetail.components).length === 0 && (
        <div className="detail-loading">No specialized components at this site</div>
      )}
    </>
  );
}

function SiteMetricsTab({
  metrics, metricsRefreshRate, onMetricsRefreshRateChange, onRefreshMetrics, metricsLoading,
}: {
  metrics: SiteMetrics | null;
  metricsRefreshRate: number;
  onMetricsRefreshRateChange: (rate: number) => void;
  onRefreshMetrics: () => void;
  metricsLoading: boolean;
}) {
  if (!metrics) {
    return (
      <>
        <MetricsControls
          metricsRefreshRate={metricsRefreshRate}
          onMetricsRefreshRateChange={onMetricsRefreshRateChange}
          onRefreshMetrics={onRefreshMetrics}
          metricsLoading={metricsLoading}
        />
        <div className="detail-loading">Click ↻ to load metrics</div>
      </>
    );
  }

  // Build CPU load table: group by worker instance
  const workers = new Map<string, { load1?: string; load5?: string; load15?: string }>();
  for (const r of metrics.node_load1) {
    const instance = r.metric.instance || r.metric.job || 'unknown';
    if (!workers.has(instance)) workers.set(instance, {});
    workers.get(instance)!.load1 = parseFloat(r.value[1]).toFixed(2);
  }
  for (const r of metrics.node_load5) {
    const instance = r.metric.instance || r.metric.job || 'unknown';
    if (!workers.has(instance)) workers.set(instance, {});
    workers.get(instance)!.load5 = parseFloat(r.value[1]).toFixed(2);
  }
  for (const r of metrics.node_load15) {
    const instance = r.metric.instance || r.metric.job || 'unknown';
    if (!workers.has(instance)) workers.set(instance, {});
    workers.get(instance)!.load15 = parseFloat(r.value[1]).toFixed(2);
  }

  // Build network traffic table
  const destMap = new Map<string, { inBits?: string; outBits?: string }>();
  for (const r of metrics.dataplaneInBits) {
    const dest = r.metric.dst_rack || r.metric.destination || 'unknown';
    if (!destMap.has(dest)) destMap.set(dest, {});
    destMap.get(dest)!.inBits = formatBits(r.value[1]);
  }
  for (const r of metrics.dataplaneOutBits) {
    const dest = r.metric.dst_rack || r.metric.destination || 'unknown';
    if (!destMap.has(dest)) destMap.set(dest, {});
    destMap.get(dest)!.outBits = formatBits(r.value[1]);
  }
  const traffic: { destination: string; inBits: string; outBits: string }[] = [];
  for (const [dest, vals] of destMap) {
    traffic.push({ destination: dest.toUpperCase(), inBits: vals.inBits || '—', outBits: vals.outBits || '—' });
  }

  return (
    <>
      <MetricsControls
        metricsRefreshRate={metricsRefreshRate}
        onMetricsRefreshRateChange={onMetricsRefreshRateChange}
        onRefreshMetrics={onRefreshMetrics}
        metricsLoading={metricsLoading}
      />

      {workers.size > 0 && (
        <>
          <div className="section-title">CPU Load</div>
          <table>
            <thead>
              <tr><th>Worker</th><th>1m</th><th>5m</th><th>15m</th></tr>
            </thead>
            <tbody>
              {[...workers.entries()].map(([instance, loads]) => (
                <tr key={instance}>
                  <td>{shortenInstance(instance)}</td>
                  <td>{loads.load1 ?? '—'}</td>
                  <td>{loads.load5 ?? '—'}</td>
                  <td>{loads.load15 ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      {traffic.length > 0 && (
        <>
          <div className="section-title">Network Traffic</div>
          <table>
            <thead>
              <tr><th>Destination</th><th>In</th><th>Out</th></tr>
            </thead>
            <tbody>
              {traffic.map((t) => (
                <tr key={t.destination}>
                  <td>{t.destination}</td>
                  <td>{t.inBits}</td>
                  <td>{t.outBits}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      {workers.size === 0 && traffic.length === 0 && (
        <div className="detail-loading">No metrics available for this site</div>
      )}
    </>
  );
}

/* ============ Link Tabbed Detail ============ */

function LinkTabbedDetail({
  data, metrics, metricsRefreshRate, onMetricsRefreshRateChange, onRefreshMetrics, metricsLoading,
}: {
  data: Record<string, string>;
  metrics: LinkMetrics | null;
  metricsRefreshRate: number;
  onMetricsRefreshRateChange: (rate: number) => void;
  onRefreshMetrics: () => void;
  metricsLoading: boolean;
}) {
  const [tab, setTab] = useState<'resources' | 'metrics'>('resources');
  const elementKey = `${data.site_a}-${data.site_b}`;
  const pairCapacity = parseLinkCapacity(data);
  const linkCapacities = parsePhysicalLinkCapacities(data.links_json);

  useEffect(() => { setTab('resources'); }, [elementKey]);

  return (
    <>
      <div className="detail-tabs">
        <button className={tab === 'resources' ? 'active' : ''} onClick={() => setTab('resources')}>Info</button>
        <button className={tab === 'metrics' ? 'active' : ''} onClick={() => setTab('metrics')}>Metrics</button>
      </div>
      {tab === 'resources' && <LinkResourcesTab data={data} pairCapacity={pairCapacity} linkCapacities={linkCapacities} />}
      {tab === 'metrics' && (
        <LinkMetricsTab
          siteA={data.site_a}
          siteB={data.site_b}
          pairCapacity={pairCapacity}
          linkCapacities={linkCapacities}
          metrics={metrics}
          metricsRefreshRate={metricsRefreshRate}
          onMetricsRefreshRateChange={onMetricsRefreshRateChange}
          onRefreshMetrics={onRefreshMetrics}
          metricsLoading={metricsLoading}
        />
      )}
    </>
  );
}

function LinkResourcesTab({
  data,
  pairCapacity,
  linkCapacities,
}: {
  data: Record<string, string>;
  pairCapacity: LinkCapacitySummary;
  linkCapacities: PhysicalLinkCapacity[];
}) {
  return (
    <>
      <PropTable rows={[
        ['Name', data.name],
        ['From', data.site_a],
        ['To', data.site_b],
        ['Layer', data.layer || '—'],
        ['Capacity', formatOptionalGbps(pairCapacity.bandwidth)],
        ['Available', formatOptionalGbps(pairCapacity.availableBandwidth)],
        ['Allocated', formatOptionalGbps(pairCapacity.allocatedBandwidth)],
      ]} />
      <LinkCapacityTable links={linkCapacities} />
    </>
  );
}

function LinkMetricsTab({
  siteA, siteB, pairCapacity, linkCapacities, metrics, metricsRefreshRate, onMetricsRefreshRateChange, onRefreshMetrics, metricsLoading,
}: {
  siteA: string;
  siteB: string;
  pairCapacity: LinkCapacitySummary;
  linkCapacities: PhysicalLinkCapacity[];
  metrics: LinkMetrics | null;
  metricsRefreshRate: number;
  onMetricsRefreshRateChange: (rate: number) => void;
  onRefreshMetrics: () => void;
  metricsLoading: boolean;
}) {
  if (!metrics) {
    return (
      <>
        <LinkCapacityTable links={linkCapacities} />
        <MetricsControls
          metricsRefreshRate={metricsRefreshRate}
          onMetricsRefreshRateChange={onMetricsRefreshRateChange}
          onRefreshMetrics={onRefreshMetrics}
          metricsLoading={metricsLoading}
        />
        <div className="detail-loading">Click ↻ to load metrics</div>
      </>
    );
  }

  const hasData = metrics.a_to_b_in.length > 0 || metrics.a_to_b_out.length > 0 ||
                  metrics.b_to_a_in.length > 0 || metrics.b_to_a_out.length > 0;

  return (
    <>
      <PropTable rows={[
        ['Capacity', formatOptionalGbps(pairCapacity.bandwidth)],
        ['Available', formatOptionalGbps(pairCapacity.availableBandwidth)],
        ['Allocated', formatOptionalGbps(pairCapacity.allocatedBandwidth)],
        ['Min Available (Single Link)', formatOptionalGbps(pairCapacity.minAvailableBandwidth)],
      ]} />
      <LinkCapacityTable links={linkCapacities} />
      <MetricsControls
        metricsRefreshRate={metricsRefreshRate}
        onMetricsRefreshRateChange={onMetricsRefreshRateChange}
        onRefreshMetrics={onRefreshMetrics}
        metricsLoading={metricsLoading}
      />

      {!hasData ? (
        <div className="detail-loading">No traffic metrics available for this link</div>
      ) : (
        <>
          <div className="section-title">{siteA} → {siteB}</div>
          <PropTable rows={[
            ['In', metrics.a_to_b_in.length > 0 ? formatBits(metrics.a_to_b_in[0].value[1]) : '—'],
            ['Out', metrics.a_to_b_out.length > 0 ? formatBits(metrics.a_to_b_out[0].value[1]) : '—'],
          ]} />

          <div className="section-title">{siteB} → {siteA}</div>
          <PropTable rows={[
            ['In', metrics.b_to_a_in.length > 0 ? formatBits(metrics.b_to_a_in[0].value[1]) : '—'],
            ['Out', metrics.b_to_a_out.length > 0 ? formatBits(metrics.b_to_a_out[0].value[1]) : '—'],
          ]} />
        </>
      )}
    </>
  );
}

type LinkCapacitySummary = {
  bandwidth: number | null;
  availableBandwidth: number | null;
  allocatedBandwidth: number | null;
  minAvailableBandwidth: number | null;
};

type PhysicalLinkCapacity = {
  name: string;
  ports: string;
  bandwidth: number | null;
  availableBandwidth: number | null;
  allocatedBandwidth: number | null;
  reservableBandwidth: number | null;
};

function LinkCapacityTable({ links }: { links: PhysicalLinkCapacity[] }) {
  if (links.length === 0) {
    return null;
  }
  return (
    <>
      <div className="section-title">Link Capacity</div>
      <table>
        <thead>
          <tr><th>Link</th><th>Ports</th><th>Capacity</th><th>Available</th><th>Allocated</th><th title="What one new reservation can get on this link; — when unknown">Usable</th></tr>
        </thead>
        <tbody>
          {links.map((link) => (
            <tr key={`${link.name}-${link.ports}`}>
              <td>{link.name}</td>
              <td>{link.ports}</td>
              <td>{formatOptionalGbps(link.bandwidth)}</td>
              <td>{formatOptionalGbps(link.availableBandwidth)}</td>
              <td>{formatOptionalGbps(link.allocatedBandwidth)}</td>
              <td>{formatOptionalGbps(link.reservableBandwidth)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

function parseLinkCapacity(data: Record<string, string>): LinkCapacitySummary {
  return {
    bandwidth: parseOptionalNumber(data.bandwidth),
    availableBandwidth: parseOptionalNumber(data.available_bandwidth),
    allocatedBandwidth: parseOptionalNumber(data.allocated_bandwidth),
    minAvailableBandwidth: parseOptionalNumber(data.min_available_bandwidth),
  };
}

function parsePhysicalLinkCapacities(rawJson: string | undefined): PhysicalLinkCapacity[] {
  if (!rawJson) return [];
  try {
    const parsed = JSON.parse(rawJson);
    if (!Array.isArray(parsed)) return [];
    return parsed.map((entry: unknown, idx) => {
      const item = (entry && typeof entry === 'object') ? (entry as Record<string, unknown>) : {};
      const endpoints = Array.isArray(item.endpoints) ? item.endpoints : [];
      const ports = endpoints
        .map((endpoint: unknown) => (endpoint && typeof endpoint === 'object') ? (endpoint as Record<string, unknown>).port : null)
        .filter((port: unknown): port is string => typeof port === 'string' && port.length > 0)
        .join(' ↔ ');
      return {
        name: (typeof item.name === 'string' && item.name.length > 0) ? item.name : `Link ${idx + 1}`,
        ports: ports || '—',
        bandwidth: parseOptionalNumber(item.bandwidth as string | number | null | undefined),
        availableBandwidth: parseOptionalNumber(item.available_bandwidth as string | number | null | undefined),
        allocatedBandwidth: parseOptionalNumber(item.allocated_bandwidth as string | number | null | undefined),
        reservableBandwidth: parseOptionalNumber(item.reservable_bandwidth as string | number | null | undefined),
      };
    });
  } catch {
    return [];
  }
}

/* ============ Helpers ============ */

function parseOptionalNumber(value: string | number | null | undefined): number | null {
  if (value === null || value === undefined || value === '') return null;
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  const parsed = Number.parseFloat(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function formatOptionalGbps(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—';
  return `${value} Gbps`;
}

function formatBits(value: string): string {
  const bits = parseFloat(value);
  if (isNaN(bits)) return '—';
  if (bits >= 1e9) return `${(bits / 1e9).toFixed(2)} Gbps`;
  if (bits >= 1e6) return `${(bits / 1e6).toFixed(2)} Mbps`;
  if (bits >= 1e3) return `${(bits / 1e3).toFixed(2)} Kbps`;
  return `${bits.toFixed(0)} bps`;
}

function shortenInstance(instance: string): string {
  // Extract hostname from "host:port" format
  const host = instance.split(':')[0];
  // Further shorten if it's a FQDN
  const short = host.split('.')[0];
  return short || instance;
}

function findNode(slice: SliceData, name: string): SliceNode | null {
  return slice.nodes.find((n) => n.name === name) ?? null;
}

function findNetwork(slice: SliceData, name: string): SliceNetwork | null {
  return slice.networks.find((n) => n.name === name) ?? null;
}
