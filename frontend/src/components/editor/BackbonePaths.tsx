import { useEffect, useState, type ReactNode } from 'react';
import type { BackbonePath, BackbonePathsResult } from '../../types/fabric';
import * as api from '../../api/client';

/** Site pairs shown before the rest are summarised; each pair is one request. */
const MAX_PAIRS = 6;
const MUTED = { fontSize: 11, color: 'var(--fabric-text-muted)' } as const;
const WARN = { fontSize: 11, color: '#b45309' } as const;

function gbps(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value) ? `${value} Gbps` : 'unknown';
}

function sameHops(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((site, i) => site === b[i]);
}

/** Distinct sites in first-seen order, then every unordered pair of them. */
export function sitePairs(sites: string[]): Array<[string, string]> {
  const unique = Array.from(new Set(sites.filter(Boolean)));
  const pairs: Array<[string, string]> = [];
  for (let i = 0; i < unique.length; i += 1) {
    for (let j = i + 1; j < unique.length; j += 1) pairs.push([unique[i], unique[j]]);
  }
  return pairs;
}

function PathRow({ path, action }: { path: BackbonePath; action?: ReactNode }) {
  return (
    <details data-testid="backbone-path" style={{ fontSize: 11, marginBottom: 4 }}>
      <summary style={{ cursor: 'pointer' }}>
        <span>{path.path.join(' → ')}</span>
        <span style={{ color: 'var(--fabric-text-muted)' }}>
          {' · '}{path.bottleneck === null ? 'capacity unknown' : `up to ${gbps(path.bottleneck)}`}
        </span>
        {action && <span style={{ marginLeft: 6 }}>{action}</span>}
      </summary>
      <ul style={{ margin: '2px 0 4px 16px', padding: 0, listStyle: 'none', color: 'var(--fabric-text-muted)' }}>
        {path.hops.map((hop) => (
          <li key={`${hop.from}-${hop.to}`}>
            {hop.from} – {hop.to}:{' '}
            {hop.link === null
              ? 'no direct backbone link'
              : `${gbps(hop.usable)} free of ${gbps(hop.capacity)}`}
            {hop.unknown_alternative && ' (a parallel link of unknown capacity may carry more)'}
          </li>
        ))}
      </ul>
    </details>
  );
}

function PairPaths({
  source, dest, selectable, bandwidth, routeHops, onSelectRoute,
}: {
  source: string;
  dest: string;
  selectable: boolean;
  bandwidth?: number;
  routeHops: string[];
  onSelectRoute?: (hops: string[]) => void;
}) {
  const [result, setResult] = useState<BackbonePathsResult | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const hopsKey = routeHops.join(',');
  const askHops = routeHops.length > 0;

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    // Wait for typing in the bandwidth box to settle before asking.
    const timer = setTimeout(() => {
      api.findLinkPaths(source, dest, {
        ...(bandwidth !== undefined ? { bandwidth } : {}),
        ...(askHops ? { hops: hopsKey.split(',') } : {}),
        ...(selectable ? {} : { limit: 3 }),
      }).then((data) => {
        if (cancelled) return;
        setResult(data);
        setError('');
      }).catch((e: unknown) => {
        if (cancelled) return;
        setResult(null);
        setError(e instanceof Error && e.message ? e.message : 'Could not load backbone paths');
      }).finally(() => {
        if (!cancelled) setLoading(false);
      });
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [source, dest, selectable, bandwidth, askHops, hopsKey]);

  const pickButton = (path: BackbonePath) => {
    if (!selectable || !onSelectRoute) return undefined;
    if (sameHops(path.route_hops, routeHops)) {
      // With no hops set nothing is selected: FABRIC chooses the path.
      return routeHops.length > 0 ? <em>selected</em> : undefined;
    }
    return (
      <button
        type="button"
        data-testid="backbone-path-use"
        style={{ fontSize: 10, padding: '0 6px', lineHeight: '16px' }}
        onClick={(e) => {
          e.preventDefault();
          onSelectRoute(path.route_hops);
        }}
      >
        {path.route_hops.length === 0 ? 'Clear hops' : 'Use'}
      </button>
    );
  };

  const selected = askHops ? result?.selected ?? null : null;
  const pickable = [...(result?.paths ?? []), ...(result?.unknown ?? [])].some((p) => p.route_hops.length > 0);
  const missingLink = selected?.hops.find((hop) => hop.link === null);

  return (
    <div data-testid="backbone-pair" style={{ marginBottom: 8 }}>
      <div style={{ fontSize: 11, fontWeight: 600 }}>{source} ↔ {dest}</div>
      {loading && !result && <div style={MUTED}>Loading paths…</div>}
      {error && <div style={WARN}>{error}</div>}
      {result && (
        <>
          {selectable && routeHops.length === 0 && (
            <div style={MUTED}>
              No route hops set, so FABRIC chooses the path.
              {pickable && ' Use a path below to set its hops.'}
            </div>
          )}
          {selected && (
            <>
              <div style={MUTED}>Your route</div>
              <PathRow path={selected} />
              {missingLink && (
                <div style={WARN} data-testid="backbone-route-warning">
                  {missingLink.from} and {missingLink.to} have no direct backbone link, so this route is not valid.
                </div>
              )}
              {!missingLink && selected.bottleneck === null && (
                <div style={WARN} data-testid="backbone-route-warning">
                  A hop on this route has unknown capacity, so {gbps(bandwidth)} cannot be confirmed.
                </div>
              )}
              {selected.bottleneck !== null && bandwidth !== undefined && bandwidth > selected.bottleneck && (
                <div style={WARN} data-testid="backbone-route-warning">
                  Requested {gbps(bandwidth)} is more than this route can carry now ({gbps(selected.bottleneck)}).
                </div>
              )}
            </>
          )}
          {selectable && result.paths.length > 0 && (
            <div style={MUTED}>
              {bandwidth !== undefined ? `Paths that can carry ${gbps(bandwidth)} now` : 'Paths'}
            </div>
          )}
          {result.paths.map((path) => (
            <PathRow key={path.path.join('>')} path={path} action={pickButton(path)} />
          ))}
          {result.paths.length === 0 && (
            <div style={selectable ? WARN : MUTED} data-testid="backbone-no-paths">
              {selectable && bandwidth !== undefined
                ? `No path of known capacity can carry ${gbps(bandwidth)} now.`
                : 'No path of known capacity.'}
              {result.widest && ` The widest is ${result.widest.path.join(' → ')} (${gbps(result.widest.bottleneck)}).`}
            </div>
          )}
          {result.unknown.length > 0 && (
            <>
              <div style={MUTED}>Capacity unknown on a hop</div>
              {result.unknown.map((path) => (
                <PathRow key={path.path.join('>')} path={path} action={pickButton(path)} />
              ))}
            </>
          )}
        </>
      )}
    </div>
  );
}

/**
 * Backbone paths between the sites a network connects.
 *
 * With `selectable` (L2PTP between two sites) a path can be picked as the
 * route hops and the chosen route is checked against the requested bandwidth.
 * Otherwise the paths are information only: FABRIC chooses the route.
 */
export default function BackbonePaths({
  sites, selectable = false, bandwidth, routeHops = [], onSelectRoute,
}: {
  sites: string[];
  selectable?: boolean;
  bandwidth?: number;
  routeHops?: string[];
  onSelectRoute?: (hops: string[]) => void;
}) {
  const pairs = sitePairs(sites);
  if (pairs.length === 0) return null;
  const shown = pairs.slice(0, MAX_PAIRS);
  const canSelect = selectable && pairs.length === 1;

  return (
    <div className="form-group" data-testid="backbone-paths" data-help-id="editor.net.backbone-paths">
      <label>Backbone paths</label>
      {!canSelect && (
        <div style={{ ...MUTED, marginBottom: 4 }}>
          FABRIC chooses the route for this network. These are the backbone paths between its sites and what each can carry now.
        </div>
      )}
      {shown.map(([a, b]) => (
        <PairPaths
          key={`${a}-${b}`}
          source={a}
          dest={b}
          selectable={canSelect}
          bandwidth={canSelect ? bandwidth : undefined}
          routeHops={canSelect ? routeHops : []}
          onSelectRoute={onSelectRoute}
        />
      ))}
      {pairs.length > shown.length && (
        <div style={MUTED}>
          {pairs.length - shown.length} more site pairs are not shown. The map shows every backbone link.
        </div>
      )}
    </div>
  );
}
