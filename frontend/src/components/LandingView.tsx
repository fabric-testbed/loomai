'use client';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import '../styles/landing-view.css';
import * as api from '../api/client';
import type { BackgroundRun, TemplateSummary } from '../api/client';
import type { FailureExplanation, SliceSummary } from '../types/fabric';
import { confirmDialog } from './AppDialogProvider';
import { FAILED_SLICE_STATES, explainFailureInAssistant, pickRootError, sendDraftToAssistant } from '../utils/assistantHandoff';

type TopView = 'landing' | 'slices' | 'artifacts' | 'infrastructure' | 'jupyter' | 'ai';

interface LandingViewProps {
  onNavigate: (view: TopView) => void;
  onOpenSettings: () => void;
  listLoaded: boolean;
  onLoadSlices: () => void;
  onStartTour: (tourId: string) => void;
  hasToken?: boolean;
  tokenExpired?: boolean;
  /** "Help Improve LoomAI" card, shown until the consent question is answered. */
  consentPrompt?: ReactNode;
  /** Running on the hosted hub (the hub injects the token). Defaults to window.__LOOMAI_BASE_PATH being set. */
  hosted?: boolean;
  projectName?: string;
  /** Open the project picker. */
  onSwitchProject?: () => void;
  /** Hosted: sign in again after the session expired. */
  onRelogin?: () => void;
  slices?: SliceSummary[];
  activeRuns?: BackgroundRun[];
  /** Select a slice and open it in the FABRIC view. */
  onOpenSlice?: (sliceId: string) => void;
  onShowAllSlices?: () => void;
  onNewSlice?: () => void;
  /** Open the console log for a weave run. */
  onViewRunLog?: (weaveDirName: string, weaveName: string) => void;
  onBrowseWeaves?: () => void;
  /** A slice changed here (lease renewed); refresh the slice list. */
  onSlicesChanged?: () => void;
}

/** Starter prompts for the assistant; each opens the chat with the prompt as an unsent draft. */
export const STARTER_PROMPTS: Array<{ title: string; hint: string; prompt: string }> = [
  { title: 'Find a site with 2 free GPUs', hint: 'Checks live host availability', prompt: 'Find a FABRIC site that has 2 free GPUs right now.' },
  { title: 'Build a 3-node slice on FABNetv4', hint: 'Creates a draft you can edit', prompt: 'Build a 3-node slice connected over FABNetv4.' },
  { title: 'Why did my slice fail?', hint: 'Reads the error and suggests a fix', prompt: 'Why did my slice fail? Explain the error and how to fix it.' },
  { title: 'Measure bandwidth between two sites', hint: 'Starts from a Marketplace weave', prompt: 'Measure the bandwidth between two FABRIC sites.' },
];

const ATTENTION_CAP = 5;
const RECENT_SLICES = 4;
const RECENT_WEAVES = 4;
const HOUR_MS = 3600_000;
const ENDED_STATES = new Set(['Dead', 'Closing']);

const KB_URL = 'https://learn.fabric-testbed.net';
const PORTAL_URL = 'https://portal.fabric-testbed.net';
const ARTIFACTS_URL = 'https://artifacts.fabric-testbed.net';

function isHostedDefault(): boolean {
  return typeof window !== 'undefined' && !!window.__LOOMAI_BASE_PATH;
}

/** Lease timestamps come as ISO or "YYYY-MM-DD HH:MM:SS +0000"; returns ms or NaN. */
export function parseLeaseEnd(lease?: string): number {
  if (!lease) return NaN;
  let t = Date.parse(lease);
  if (!isNaN(t)) return t;
  const m = lease.match(/^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?\s*([+-]\d{2}):?(\d{2})?$/);
  if (m) t = Date.parse(`${m[1]}T${m[2]}${m[3]}:${m[4] || '00'}`);
  return t;
}

function stateClass(state: string): string {
  if (state === 'StableOK' || state === 'ModifyOK') return 'ok';
  if (FAILED_SLICE_STATES.has(state)) return 'error';
  if (state === 'Draft') return 'draft';
  if (ENDED_STATES.has(state)) return 'ended';
  return 'busy';
}

function agoText(iso: string, now: number): string {
  const t = Date.parse(iso);
  if (isNaN(t)) return '';
  const mins = Math.max(0, Math.round((now - t) / 60_000));
  if (mins < 1) return 'started just now';
  if (mins < 60) return `started ${mins} min ago`;
  return `started ${Math.round(mins / 60)} h ago`;
}

function renewErrorMessage(e: unknown): string {
  const raw = e instanceof Error ? e.message : String(e);
  const match = raw.match(/^API error \d+: ([\s\S]*)$/);
  if (!match) return raw;
  try {
    const detail = JSON.parse(match[1])?.detail;
    if (typeof detail === 'string') return detail;
    if (detail && typeof detail.message === 'string') return detail.message;
  } catch { /* not JSON */ }
  return match[1] || raw;
}

type AttentionRow =
  | { kind: 'failed'; key: string; slice: SliceSummary }
  | { kind: 'expiring'; key: string; slice: SliceSummary; hours: number }
  | { kind: 'running'; key: string; run: BackgroundRun };

interface FailureDetail { raw: string; explanation?: FailureExplanation; sliver?: string }

export default function LandingView({
  onNavigate, onOpenSettings, listLoaded, onLoadSlices, onStartTour, hasToken, tokenExpired, consentPrompt,
  hosted = isHostedDefault(), projectName, onSwitchProject, onRelogin, slices = [], activeRuns = [],
  onOpenSlice, onShowAllSlices, onNewSlice, onViewRunLog, onBrowseWeaves, onSlicesChanged,
}: LandingViewProps) {
  const connected = !!hasToken && !tokenExpired;
  const [showAllAttention, setShowAllAttention] = useState(false);
  const [failures, setFailures] = useState<Record<string, FailureDetail | null>>({});
  const [renewing, setRenewing] = useState<string | null>(null);
  const [renewNotice, setRenewNotice] = useState<Record<string, { ok: boolean; text: string }>>({});
  const [weaves, setWeaves] = useState<TemplateSummary[] | null>(null);
  const now = Date.now();

  // Load the slice list once a token is usable (it is otherwise fetched on the FABRIC view).
  useEffect(() => {
    if (connected && !listLoaded) onLoadSlices();
  }, [connected, listLoaded]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    let cancelled = false;
    api.listTemplates()
      .then(list => { if (!cancelled) setWeaves(Array.isArray(list) ? list : []); })
      .catch(() => { if (!cancelled) setWeaves([]); });
    return () => { cancelled = true; };
  }, []);

  const attention = useMemo<AttentionRow[]>(() => {
    const live = slices.filter(s => !s.archived);
    const failed: AttentionRow[] = live
      .filter(s => FAILED_SLICE_STATES.has(s.state))
      .map(s => ({ kind: 'failed', key: `f:${s.id}`, slice: s }));
    const expiring = live
      .filter(s => !FAILED_SLICE_STATES.has(s.state) && s.state !== 'Draft' && !ENDED_STATES.has(s.state))
      .map(s => ({ s, ms: parseLeaseEnd(s.lease_end) - now }))
      .filter(x => !isNaN(x.ms) && x.ms > 0 && x.ms <= 24 * HOUR_MS)
      .sort((a, b) => a.ms - b.ms)
      .map<AttentionRow>(x => ({ kind: 'expiring', key: `e:${x.s.id}`, slice: x.s, hours: Math.max(1, Math.round(x.ms / HOUR_MS)) }));
    const running: AttentionRow[] = activeRuns
      .filter(r => r.status === 'running')
      .map(r => ({ kind: 'running', key: `r:${r.run_id}`, run: r }));
    return [...failed, ...expiring, ...running];
    // `now` changes every render; the rows only need the slice/run inputs.
  }, [slices, activeRuns]); // eslint-disable-line react-hooks/exhaustive-deps

  const visibleAttention = showAllAttention ? attention : attention.slice(0, ATTENTION_CAP);

  // Fetch the root error (with its plain-language explanation) for the failed rows shown.
  const failedIds = visibleAttention.filter(r => r.kind === 'failed').map(r => (r as { slice: SliceSummary }).slice.id);
  const failedKey = failedIds.join(',');
  // Not cancelled when the visible set changes ("Show all"), only on unmount,
  // so a fetch already in flight still fills its row.
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);
  useEffect(() => {
    for (const id of failedIds) {
      if (id in failures) continue;
      setFailures(prev => ({ ...prev, [id]: null }));
      api.getSlice(id)
        .then(data => {
          const root = pickRootError(data.error_messages || []);
          if (mountedRef.current && root) {
            setFailures(prev => ({ ...prev, [id]: { raw: root.message, explanation: root.explanation, sliver: root.sliver || undefined } }));
          }
        })
        .catch(() => { /* the row still offers the assistant */ });
    }
  }, [failedKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleExplain = (s: SliceSummary) => {
    const detail = failures[s.id];
    void explainFailureInAssistant({
      slice: { id: s.id, name: s.name, state: s.state },
      rawError: detail?.raw || '',
      explanation: detail?.explanation,
      sliver: detail?.sliver,
    });
  };

  const handleRenew = async (s: SliceSummary) => {
    const end = parseLeaseEnd(s.lease_end);
    const target = new Date(Math.max(isNaN(end) ? now : end, now) + 24 * HOUR_MS);
    const ok = await confirmDialog(
      `Extend the lease of "${s.name}" by 24 hours, to ${target.toLocaleString()}?`,
      { title: 'Renew lease', confirmLabel: 'Renew 24 h' },
    );
    if (!ok) return;
    setRenewing(s.id);
    setRenewNotice(prev => { const n = { ...prev }; delete n[s.id]; return n; });
    try {
      const result = await api.renewLease(s.id || s.name, target.toISOString());
      const notice = result.warnings?.find(w =>
        (result.lease_unchanged && w.code === 'LEASE_ALREADY_COVERS_REQUEST') || w.code === 'LEASE_CLAMPED_TO_POLICY');
      setRenewNotice(prev => ({ ...prev, [s.id]: { ok: true, text: notice ? notice.message : 'Lease renewed.' } }));
      onSlicesChanged?.();
    } catch (e) {
      setRenewNotice(prev => ({ ...prev, [s.id]: { ok: false, text: renewErrorMessage(e) } }));
    } finally {
      setRenewing(null);
    }
  };

  const recentSlices = useMemo(() => {
    const rank = (s: SliceSummary) => (ENDED_STATES.has(s.state) ? 1 : 0);
    // Drafts have no lease yet and are the newest work; then the latest lease end first.
    const leaseKey = (s: SliceSummary) => (s.state === 'Draft' ? Number.MAX_SAFE_INTEGER : (parseLeaseEnd(s.lease_end) || 0));
    return slices
      .filter(s => !s.archived)
      .map((s, i) => ({ s, i }))
      .sort((a, b) => rank(a.s) - rank(b.s) || (leaseKey(b.s) || 0) - (leaseKey(a.s) || 0) || a.i - b.i)
      .slice(0, RECENT_SLICES)
      .map(x => x.s);
  }, [slices]);

  const runningByDir = useMemo(() => {
    const m = new Map<string, BackgroundRun>();
    for (const r of activeRuns) if (r.status === 'running') m.set(r.weave_dir_name, r);
    return m;
  }, [activeRuns]);

  const recentWeaves = useMemo(() => {
    if (!weaves) return [];
    return [...weaves]
      .sort((a, b) => Number(runningByDir.has(b.dir_name)) - Number(runningByDir.has(a.dir_name)))
      .slice(0, RECENT_WEAVES);
  }, [weaves, runningByDir]);

  const tokenSteps = (
    <ol className="landing-token-steps">
      <li>
        Go to the{' '}
        <a href={`${PORTAL_URL}/experiments#managetokens`} target="_blank" rel="noopener noreferrer">FABRIC Portal</a>
        {' '}&rarr; Experiments &rarr; Manage Tokens.
      </li>
      <li>
        Open the{' '}
        <a href="https://cm.fabric-testbed.net" target="_blank" rel="noopener noreferrer">Credential Manager</a>
        {' '}and download your token.
      </li>
      <li>
        Upload it in{' '}
        <button type="button" className="landing-inline-link" onClick={onOpenSettings}>Settings</button>
        {' '}and click <strong>Configure</strong> to set up SSH keys, project and credentials.
      </li>
    </ol>
  );

  return (
    <div className="landing-root" data-testid="landing-view">
      <main className="landing-main">
        {/* Header */}
        <div className="landing-header">
          <div>
            <h1 className="landing-title">Welcome back</h1>
            {projectName ? (
              <p className="landing-project" data-testid="landing-project">
                Project <strong>{projectName}</strong>
                {onSwitchProject && (
                  <>
                    {' · '}
                    <button type="button" className="landing-inline-link" onClick={onSwitchProject} data-testid="landing-switch-project">switch</button>
                  </>
                )}
              </p>
            ) : connected && onSwitchProject ? (
              <p className="landing-project">
                <button type="button" className="landing-inline-link" onClick={onSwitchProject} data-testid="landing-switch-project">Choose a project</button>
              </p>
            ) : null}
          </div>
          {connected ? (
            <span className="landing-conn landing-conn-ok" data-testid="landing-connection" role="status">
              <span className="landing-conn-dot" aria-hidden="true" />Connected to FABRIC
            </span>
          ) : hosted ? (
            <span className="landing-conn landing-conn-warn" data-testid="landing-connection" role="status">
              <span className="landing-conn-dot" aria-hidden="true" />Session expired {'—'}{' '}
              {onRelogin ? (
                <button type="button" className="landing-inline-link" onClick={onRelogin} data-testid="landing-relogin">sign in again</button>
              ) : 'sign in again'}
            </span>
          ) : (
            <span className="landing-conn landing-conn-warn" data-testid="landing-connection" role="status">
              <span className="landing-conn-dot" aria-hidden="true" />{tokenExpired ? 'Token expired' : 'Not connected to FABRIC'}
            </span>
          )}
        </div>

        {consentPrompt && <section className="landing-consent">{consentPrompt}</section>}

        {/* Local installs only: token setup while no usable token exists. */}
        {!connected && !hosted && (
          <section className="landing-card" aria-labelledby="landing-setup-h" data-testid="landing-token-setup">
            <h2 id="landing-setup-h" className="landing-h2">{tokenExpired ? 'Refresh your FABRIC token' : 'Getting started'}</h2>
            <p className="landing-muted">
              {tokenExpired
                ? 'Your FABRIC token has expired. Download a fresh one and upload it; your configuration and keys are kept.'
                : 'LoomAI needs a FABRIC token before it can build slices.'}
            </p>
            {tokenSteps}
            {!tokenExpired && (
              <p className="landing-muted landing-small">
                New to FABRIC? <a href={PORTAL_URL} target="_blank" rel="noopener noreferrer">Create an account</a>, then take the{' '}
                <button type="button" className="landing-inline-link" onClick={() => onStartTour('hello-fabric')}>Hello, FABRIC</button> tour.
              </p>
            )}
          </section>
        )}

        {/* Needs attention */}
        <section className="landing-card" aria-labelledby="landing-att-h" data-testid="landing-attention">
          <h2 id="landing-att-h" className="landing-h2">Needs attention</h2>
          {attention.length === 0 ? (
            <p className="landing-muted landing-empty" data-testid="landing-attention-empty">Nothing needs attention.</p>
          ) : (
            <ul className="landing-rows">
              {visibleAttention.map(row => {
                if (row.kind === 'failed') {
                  const s = row.slice;
                  const detail = failures[s.id];
                  return (
                    <li key={row.key} className="landing-att-row" data-testid="landing-att-row" data-kind="failed">
                      <span className="landing-badge landing-badge-failed">Failed</span>
                      <div className="landing-att-body">
                        <p className="landing-att-title">{s.name} <span className="landing-att-meta">{'·'} {s.state}</span></p>
                        <p className="landing-att-desc">{detail?.explanation?.cause || 'The slice reported an error.'}</p>
                      </div>
                      <button type="button" className="landing-btn landing-btn-outline" onClick={() => handleExplain(s)}>Explain this failure</button>
                    </li>
                  );
                }
                if (row.kind === 'expiring') {
                  const s = row.slice;
                  const notice = renewNotice[s.id];
                  return (
                    <li key={row.key} className="landing-att-row" data-testid="landing-att-row" data-kind="expiring">
                      <span className="landing-badge landing-badge-expires">Expires</span>
                      <div className="landing-att-body">
                        <p className="landing-att-title">{s.name} <span className="landing-att-meta">{'·'} lease ends in {row.hours} h</span></p>
                        {notice && (
                          <p className={`landing-att-desc ${notice.ok ? '' : 'landing-att-error'}`} role="status">{notice.text}</p>
                        )}
                      </div>
                      <button
                        type="button"
                        className="landing-btn landing-btn-outline"
                        onClick={() => handleRenew(s)}
                        disabled={renewing === s.id}
                      >
                        {renewing === s.id ? 'Renewing…' : 'Renew 24 h'}
                      </button>
                    </li>
                  );
                }
                const r = row.run;
                return (
                  <li key={row.key} className="landing-att-row" data-testid="landing-att-row" data-kind="running">
                    <span className="landing-badge landing-badge-running">Running</span>
                    <div className="landing-att-body">
                      <p className="landing-att-title">{r.weave_name} weave <span className="landing-att-meta">{'·'} {agoText(r.started_at, now)}</span></p>
                      {r.slice_name && <p className="landing-att-desc">Slice {r.slice_name}</p>}
                    </div>
                    <button type="button" className="landing-btn landing-btn-outline" onClick={() => onViewRunLog?.(r.weave_dir_name, r.weave_name)}>View log</button>
                  </li>
                );
              })}
            </ul>
          )}
          {attention.length > ATTENTION_CAP && (
            <button type="button" className="landing-inline-link landing-show-all" onClick={() => setShowAllAttention(v => !v)}>
              {showAllAttention ? 'Show fewer' : `Show all (${attention.length})`}
            </button>
          )}
        </section>

        {/* Ask the assistant */}
        <section className="landing-ask" aria-labelledby="landing-ask-h">
          <h2 id="landing-ask-h" className="landing-h2">Ask the assistant</h2>
          <div className="landing-ask-grid">
            {STARTER_PROMPTS.map(p => (
              <button
                key={p.title}
                type="button"
                className="landing-ask-card"
                data-testid="landing-starter"
                onClick={() => sendDraftToAssistant({ text: p.prompt })}
                title="Opens the LoomAI assistant with this question filled in; edit it before sending"
              >
                <span className="landing-ask-title">{p.title}</span>
                <span className="landing-ask-hint">{p.hint}</span>
              </button>
            ))}
          </div>
        </section>

        {/* Your slices / Your weaves */}
        <div className="landing-two-col">
          <section className="landing-card" aria-labelledby="landing-slices-h" data-testid="landing-slices">
            <div className="landing-card-head">
              <h2 id="landing-slices-h" className="landing-h2">Your slices</h2>
              <button type="button" className="landing-inline-link" onClick={() => (onShowAllSlices ? onShowAllSlices() : onNavigate('infrastructure'))}>All slices</button>
            </div>
            {recentSlices.length === 0 ? (
              <p className="landing-muted landing-empty">{connected && !listLoaded ? 'Loading slices…' : 'No slices yet.'}</p>
            ) : (
              <ul className="landing-rows">
                {recentSlices.map(s => (
                  <li key={s.id || s.name}>
                    <button type="button" className="landing-list-row" onClick={() => onOpenSlice?.(s.id)}>
                      <span className="landing-list-name">{s.name}</span>
                      <span className={`landing-state landing-state-${stateClass(s.state)}`}>{s.state}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {onNewSlice && (
              <button type="button" className="landing-btn landing-btn-primary landing-card-action" onClick={onNewSlice}>New slice</button>
            )}
          </section>

          <section className="landing-card" aria-labelledby="landing-weaves-h" data-testid="landing-weaves">
            <div className="landing-card-head">
              <h2 id="landing-weaves-h" className="landing-h2">Your weaves</h2>
              <button type="button" className="landing-inline-link" onClick={() => onNavigate('artifacts')}>Marketplace</button>
            </div>
            {recentWeaves.length === 0 ? (
              <p className="landing-muted landing-empty">{weaves === null ? 'Loading weaves…' : 'No weaves installed yet.'}</p>
            ) : (
              <ul className="landing-rows">
                {recentWeaves.map(w => {
                  const run = runningByDir.get(w.dir_name);
                  return (
                    <li key={w.dir_name}>
                      <button
                        type="button"
                        className="landing-list-row"
                        onClick={() => (run && onViewRunLog ? onViewRunLog(run.weave_dir_name, run.weave_name) : onNavigate('artifacts'))}
                      >
                        <span className="landing-list-name">{w.name || w.dir_name}</span>
                        <span className={`landing-state ${run ? 'landing-state-running' : 'landing-state-draft'}`}>{run ? 'Running' : 'Installed'}</span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
            <button
              type="button"
              className="landing-btn landing-btn-outline landing-card-action"
              onClick={() => (onBrowseWeaves ? onBrowseWeaves() : onNavigate('artifacts'))}
            >
              Browse weaves
            </button>
          </section>
        </div>

        {/* Footer strip */}
        <section className="landing-footer" aria-label="Tours and resources">
          <div className="landing-footer-tours">
            <button type="button" className="landing-btn landing-btn-plain" onClick={() => onStartTour('discover-loomai')}>Discover LoomAI tour</button>
            <button type="button" className="landing-btn landing-btn-plain" onClick={() => onStartTour('hello-fabric')}>Hello, FABRIC tour</button>
          </div>
          <nav className="landing-footer-links" aria-label="FABRIC resources">
            <a href={KB_URL} target="_blank" rel="noopener noreferrer">Knowledge Base</a>
            <a href={PORTAL_URL} target="_blank" rel="noopener noreferrer">FABRIC Portal</a>
            <a href={ARTIFACTS_URL} target="_blank" rel="noopener noreferrer">Artifact Manager</a>
          </nav>
        </section>
      </main>
    </div>
  );
}
