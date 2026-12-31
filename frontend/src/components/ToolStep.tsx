'use client';
/**
 * One tool call as a step: where it acts, how it ended, and (expanded) the
 * explanation TACT asks for: what runs, why here, the FABlib code, the gate,
 * what to look for and what to do if it fails (WARP spec 04 §3).
 *
 * The scope tag, status chip, code, gate and the look-for / if-it-fails lines
 * are built by code (backend app/tool_steps.py and the effect classes). Only
 * "Why here" comes from the model, and it is labelled as the model's account.
 * The look of the chips follows Song's TACT mockups.
 */
import React, { useEffect, useRef, useState } from 'react';
import type { ToolGateDecision, ToolScope, ToolStatus } from '../api/client';
import { approveAndRun, denyApproval, getApproval } from '../api/client';
import type { ApprovalOutcome } from '../api/client';
import { EFFECT_LABELS, GateChip } from './AssistantProtection';

export interface StepCall {
  name: string;
  arguments: Record<string, unknown>;
  gate?: ToolGateDecision;
  reason?: string;
  scope?: ToolScope;
  code?: string;
  result?: string;
  status?: ToolStatus;
  summary?: string;
}

export const SCOPE_LABELS: Record<ToolScope, string> = {
  read: 'read only',
  draft: 'LoomAI draft',
  local: 'LoomAI files',
  fabric: 'FABRIC',
  chameleon: 'Chameleon',
  sphere: 'SPHERE',
  external: 'outside FABRIC',
};

const SCOPE_TITLES: Record<ToolScope, string> = {
  read: 'Reads only; changes nothing.',
  draft: 'Changes your draft in LoomAI; nothing is sent to FABRIC until you submit.',
  local: 'Changes files or processes in your LoomAI workspace.',
  fabric: 'Acts on the FABRIC testbed.',
  chameleon: 'Acts on Chameleon Cloud.',
  sphere: 'Acts on SPHERE.',
  external: 'Sends data outside FABRIC.',
};

export function ScopeTag({ scope }: { scope?: ToolScope }) {
  if (!scope || !SCOPE_LABELS[scope]) return null;
  return (
    <span className={`ai-step-scope ${scope}`} title={SCOPE_TITLES[scope]} data-testid="ai-step-scope">
      {SCOPE_LABELS[scope]}
    </span>
  );
}

export type StepState = 'running' | 'done' | 'failed' | 'timeout' | 'not_run' | 'waiting' | 'unknown';

/** How a step ended. Older backends send no status: read the result's error field. */
export function stepState(call: StepCall, streaming: boolean): StepState {
  if (call.result === undefined) return streaming ? 'running' : 'unknown';
  const status = call.status ?? legacyStatus(call.result);
  if (status === 'ok') return 'done';
  return status;
}

function legacyStatus(result: string): ToolStatus {
  try {
    const data = JSON.parse(result);
    if (data && typeof data === 'object' && data.error) return 'failed';
  } catch { /* plain text result */ }
  return 'ok';
}

const STATE_LABELS: Record<StepState, string> = {
  running: 'Running',
  done: 'Done',
  failed: 'Failed',
  timeout: 'Timed out',
  not_run: 'Not run',
  waiting: 'Waiting for you',
  unknown: 'No result',
};

const STATE_ICONS: Record<StepState, string> = {
  running: '⏳',
  done: '✓',
  failed: '✕',
  timeout: '✕',
  not_run: '⏸',
  waiting: '✋',
  unknown: '•',
};

export function stepIcon(state: StepState): string {
  return STATE_ICONS[state];
}

export function StatusChip({ state, call }: { state: StepState; call: StepCall }) {
  let title = '';
  if (state === 'not_run') {
    title = notRunReason(call.result);
  } else if (state === 'unknown') {
    title = 'The reply ended before this step reported a result.';
  } else if (state === 'waiting') {
    title = 'Not run yet: it runs only if you approve it.';
  }
  return (
    <span className={`ai-step-status ${state}`} title={title || undefined} data-testid="ai-step-status">
      {STATE_LABELS[state]}
    </span>
  );
}

function notRunReason(result?: string): string {
  try {
    const data = JSON.parse(result || '');
    if (data?.error === 'DESTRUCTIVE_ACTION_BLOCKED') return 'Stopped before it ran: it needs your confirmation in the chat.';
    if (data?.error === 'DUPLICATE_SLICE_GUARD') return 'Stopped before it ran: this chat already created that slice.';
    if (data?.error_code === 'TOOL_NOT_DECLARED') return 'Stopped before it ran: the tool has no effect declaration.';
    if (data?.error_code === 'GATE_DENIED') return 'Stopped before it ran: the gate refused it.';
    if (data?.error_code === 'APPROVAL_REQUIRED') return 'Stopped before it ran: it needs your approval, and this step could not ask.';
    if (data?.error_code === 'APPROVAL_NOT_VALID') return 'Stopped before it ran: the approval did not cover it, or was already used or expired.';
    if (data?.error_code === 'ANCHOR_UNAVAILABLE') return 'Stopped before it ran: LoomAI could not send its audit record to the anchor.';
    if (data?.error_code === 'RECORD_UNAVAILABLE') return 'Stopped before it ran: LoomAI could not write its audit record.';
    if (data?.error_code === 'ALREADY_RAN') return 'Not run again: this exact call already ran after your approval.';
    if (data?.approval_denied) return 'You denied it, so it was not run.';
  } catch { /* not JSON */ }
  return 'Stopped before it ran.';
}

/** The strongest effect class of a call, for the look-for and if-it-fails lines. */
const EFFECT_ORDER = ['X', 'W2', 'S', 'E', 'W1', 'R'];

const LOOK_FOR: Record<string, string> = {
  R: 'Nothing changes. What it found is in the result.',
  W1: 'The change shows in LoomAI (the topology editor for a draft). Nothing is sent to FABRIC.',
  S: 'The slice or lease shows as active, with its end time.',
  W2: 'It no longer appears in its list.',
  E: 'The result says what was sent and where.',
  X: 'The output and exit status are in the result.',
};

const IF_FAILS: Record<string, string> = {
  R: 'Nothing was changed. Ask again, or check your FABRIC token in Configure.',
  W1: 'Nothing has been sent to FABRIC. The draft can still be edited or discarded.',
  S: 'The result and the slice’s errors say what was and was not reserved.',
  W2: 'The result says what was and was not removed.',
  E: 'The result says whether anything was sent.',
  X: 'The node may be partly changed; the output shows how far it got.',
};

function strongestEffect(gate?: ToolGateDecision): string {
  const effects = new Set(gate?.effects || []);
  return EFFECT_ORDER.find(e => effects.has(e)) || 'R';
}

function prettyResult(result: string): string {
  try { return JSON.stringify(JSON.parse(result), null, 2); } catch { return result; }
}

export function argLine(args: Record<string, unknown>): string {
  const parts = Object.entries(args || {})
    .filter(([, v]) => v !== undefined && v !== null && v !== '')
    .map(([k, v]) => `${k}=${typeof v === 'object' ? JSON.stringify(v) : String(v)}`);
  return parts.join(' · ');
}

/** The explanation rows. Shown when the step is expanded, which "Explain every step" does for every step. */
export function StepDetails({ call }: { call: StepCall }) {
  const effect = strongestEffect(call.gate);
  const effects = (call.gate?.effects || []).map(e => EFFECT_LABELS[e] || e).join(', ');
  const args = argLine(call.arguments);
  return (
    <div className="ai-step-details" data-testid="ai-step-details">
      <div className="ai-step-row">
        <span className="ai-step-label">What</span>
        <span className="ai-step-value">
          <code>{call.name}</code>{args && <> {'—'} {args}</>}
        </span>
      </div>
      <div className="ai-step-row">
        <span className="ai-step-label">Why here</span>
        <span className="ai-step-value">
          {call.reason
            ? <><span className="ai-step-narrative">{call.reason}</span> <span className="ai-step-source">(the assistant&rsquo;s own account)</span></>
            : <span className="ai-step-source">The assistant gave no reason.</span>}
        </span>
      </div>
      {call.code && (
        <div className="ai-step-row">
          <span className="ai-step-label">Code</span>
          <pre className="ai-step-code">{call.code}</pre>
        </div>
      )}
      {call.gate && (
        <div className="ai-step-row">
          <span className="ai-step-label">Gate</span>
          <span className="ai-step-value">
            {effects ? `This call ${effects}. ` : ''}<GateChip gate={call.gate} state={stepState(call, false)} />
          </span>
        </div>
      )}
      <div className="ai-step-row">
        <span className="ai-step-label">Look for</span>
        <span className="ai-step-value">{LOOK_FOR[effect]}</span>
      </div>
      <div className="ai-step-row">
        <span className="ai-step-label">If it fails</span>
        <span className="ai-step-value">{IF_FAILS[effect]}</span>
      </div>
      <details className="ai-step-raw">
        <summary>{call.result !== undefined ? 'Raw arguments and result' : 'Raw arguments'}</summary>
        <pre>{JSON.stringify(call.arguments, null, 2)}</pre>
        {call.result !== undefined && <pre>{prettyResult(call.result)}</pre>}
      </details>
    </div>
  );
}

/** How often the panel asks whether an approved call has finished. */
export const APPROVAL_POLL_MS = 2000;
/** Sent on window when an approval is decided outside its card (the approvals tray); detail is the approval id. */
export const APPROVAL_DECIDED_EVENT = 'loomai:approval-decided';
/** Longer than the longest call (a submit that waits: 31 minutes). */
export const APPROVAL_MAX_WAIT_MS = 35 * 60 * 1000;
const CLOSED_UNRUN = new Set(['denied', 'expired', 'voided']);
const DENIED_RESULT = JSON.stringify({ approval_denied: true, error: 'Denied by you; not run.', error_code: 'APPROVAL_DENIED' });

/** The pending approval a waiting step carries (the backend's ``approval_required`` result). */
export function pendingApproval(call: StepCall): { id: string; effects: string[]; resource?: string; expires?: number } | null {
  if (call.status !== 'waiting' || !call.result) return null;
  try {
    const data = JSON.parse(call.result);
    if (data?.approval_required === true && typeof data.approval_id === 'string') {
      return { id: data.approval_id, effects: data.effects || [], resource: data.resource_id || undefined, expires: data.expires };
    }
  } catch { /* not JSON */ }
  return null;
}

/**
 * Approve and Deny for one waiting call (WARP spec 04 §1). The buttons are bound
 * to the approval for exactly this call: Approve runs that call, nothing the
 * model sends later. What the call does is shown from the call itself, not the
 * model's text.
 */
export function ApprovalButtons({ call, onDone }: {
  call: StepCall;
  /** The step after the decision: its new result and status. */
  onDone: (patch: { result: string; status: ToolStatus }) => void;
}) {
  const approval = pendingApproval(call);
  const approvalId = approval?.id;
  const [busy, setBusy] = useState<'approve' | 'deny' | null>(null);
  const [error, setError] = useState('');
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);

  /** Wait for an approved call's result, then settle the step. Bounded by APPROVAL_MAX_WAIT_MS. */
  const follow = async (id: string, first: ApprovalOutcome) => {
    let out = first;
    let misses = 0;
    const deadline = Date.now() + APPROVAL_MAX_WAIT_MS;
    while (alive.current && out.state !== 'pending' && !out.result_status && !CLOSED_UNRUN.has(out.state)) {
      if (Date.now() > deadline) {
        throw new Error('No result yet after 35 minutes. Check the slice\u2019s state before trying again.');
      }
      await new Promise(r => setTimeout(r, APPROVAL_POLL_MS));
      try {
        out = await getApproval(id);
        misses = 0;
      } catch (e) {
        if (++misses >= 5) throw e;
      }
    }
    if (!alive.current || out.state === 'pending') return out.state === 'pending';
    if (out.result_status) {
      onDone({ result: out.result ?? '', status: out.result_status });
    } else if (out.state === 'denied') {
      onDone({ result: DENIED_RESULT, status: 'not_run' });
    } else {
      onDone({ result: JSON.stringify({ error: `Not run: the approval ${out.state}.`, error_code: 'APPROVAL_NOT_VALID' }), status: 'not_run' });
    }
    return false;
  };

  // A step shown again (the panel reopened, the page reloaded) may already be
  // decided or running: pick it up instead of offering buttons that would fail.
  // The same when it is decided from the approvals tray while the card is shown.
  useEffect(() => {
    if (!approvalId) return;
    let cancelled = false;
    let following = false;
    const pickUp = () => {
      if (following) return;
      getApproval(approvalId).then(out => {
        if (cancelled || following || out.state === 'pending') return;
        following = true;
        setBusy('approve');
        follow(approvalId, out).then(stillPending => { if (stillPending) setBusy(null); })
          .catch((e: any) => { if (alive.current) { setError(e?.message || 'Could not read the approval.'); setBusy(null); } })
          .finally(() => { following = false; });
      }).catch(() => { /* unknown to this backend (restarted): the buttons answer for themselves */ });
    };
    const onDecided = (e: Event) => { if ((e as CustomEvent).detail === approvalId) pickUp(); };
    pickUp();
    window.addEventListener(APPROVAL_DECIDED_EVENT, onDecided);
    return () => { cancelled = true; window.removeEventListener(APPROVAL_DECIDED_EVENT, onDecided); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [approvalId]);

  if (!approval) return null;
  const effects = approval.effects.map(e => EFFECT_LABELS[e] || e).join(', ');
  const args = argLine(call.arguments);

  const decide = async (action: 'approve' | 'deny') => {
    setBusy(action);
    setError('');
    try {
      if (action === 'approve') {
        let out: ApprovalOutcome;
        try {
          out = await approveAndRun(approval.id);
        } catch (e: any) {
          // Already decided (another tab, an earlier click): follow it instead
          if (e?.status !== 409) throw e;
          out = await getApproval(approval.id);
        }
        // The call runs after Approve answers; its result arrives on the approval
        if (await follow(approval.id, out)) setBusy(null);
      } else {
        await denyApproval(approval.id);
        onDone({ result: DENIED_RESULT, status: 'not_run' });
      }
    } catch (e: any) {
      if (!alive.current) return;
      setError(e?.message || 'The decision could not be sent.');
      setBusy(null);
    }
  };

  return (
    <div className="ai-step-approval" role="group" aria-label={`Approve ${call.name}?`} data-testid="ai-step-approval">
      <div className="ai-step-approval-what">
        <code>{call.name}</code>{args && <> {'\u2014'} {args}</>}
        {effects && <div className="ai-step-approval-effects">This call {effects}.</div>}
      </div>
      <div className="ai-step-approval-actions">
        <button type="button" className="ai-step-approve" disabled={!!busy}
          onClick={() => decide('approve')} data-testid="ai-step-approve">
          {busy === 'approve' ? 'Running\u2026' : 'Approve and run'}
        </button>
        <button type="button" className="ai-step-deny" disabled={!!busy}
          onClick={() => decide('deny')} data-testid="ai-step-deny">
          {busy === 'deny' ? 'Denying\u2026' : 'Deny'}
        </button>
      </div>
      {error && <div className="ai-step-approval-error" role="alert">{error}</div>}
    </div>
  );
}
