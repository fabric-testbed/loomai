'use client';
/**
 * WARP in the chat panel: the mode bar (Guide me / Ask me / Handle it and the
 * "Explain every step" switch, spec 02 §3), the one-time Guide me offer, the
 * protection view and the gate chip on each tool call (spec 04 §3 and §3.2).
 * The segmented control follows Song's TACT mockups.
 *
 * Everything shown here comes from the backend's policy code
 * (app/routes/policy.py and the `gate` field of `tool_call` events), never
 * from the model's text. While the gate only records its decisions, every
 * surface says so: a recorded "ask" must not look like protection.
 */
import React, { useCallback, useEffect, useState } from 'react';
import { getPolicyMode, getProtectionView, setPolicyMode, updatePolicySettings } from '../api/client';
import type { PolicyCap, PolicyModeStatus, ProtectionRow, ProtectionStatus, ProtectionView, ToolGateDecision } from '../api/client';
import { Modal } from './Modal';

/** What each mode lets the assistant do without asking (DESIGN.md §6). */
const MODE_DESCRIPTIONS: Record<string, string> = {
  guide: 'Nothing runs without asking. Every call is proposed and explained first.',
  ask: 'Reads and drafts run. Submitting, deleting, commands on nodes and sending data out ask first.',
  handle: 'Everything inside a limit your project sets, for one named slice or weave.',
};

/** Effect classes in plain words (spec 02 §2). */
export const EFFECT_LABELS: Record<string, string> = {
  R: 'reads',
  W1: 'changes a draft or file',
  W2: 'deletes or overwrites',
  S: 'reserves FABRIC resources',
  X: 'runs a command',
  E: 'sends data out',
};

const STATUS_LABELS: Record<ProtectionStatus, string> = {
  in_force: 'In force',
  not_in_force: 'Not in force',
  advisory: 'Advisory',
  unknown: 'Unknown',
};

export function capText(cap: PolicyCap): string {
  if (cap.kind === 'rulebook') return `the rulebook caps every mode at level ${cap.level} for now`;
  if (cap.kind === 'environment') {
    return cap.value === 'hub'
      ? `the hosted service allows at most level ${cap.level}`
      : `the ${cap.value} environment allows at most level ${cap.level}`;
  }
  if (cap.kind === 'model') {
    if (cap.value === 'compact') return 'the selected model is too small for reliable tool calls';
    if (cap.value === 'unknown') return "the selected model's size is not known";
    return `the ${cap.value} model tier`;
  }
  return cap.kind;
}

// ---------------------------------------------------------------------------
// Gate chip on a tool call
// ---------------------------------------------------------------------------

/**
 * What the gate decided for one call. While the gate only records, the label says "would".
 * ``state`` is the step's state: once an enforced ask has been decided, the chip says how.
 */
export function GateChip({ gate, state }: { gate?: ToolGateDecision; state?: string }) {
  if (!gate) return null;
  const effects = gate.effects.map(e => EFFECT_LABELS[e] || e).join(', ');
  let label: string;
  if (gate.decision === 'auto') label = 'runs';
  else if (gate.decision === 'ask') {
    if (!gate.enforcing) label = 'would ask';
    else if (state === 'done' || state === 'failed' || state === 'timeout') label = 'approved';
    else if (state === 'not_run') label = 'not approved';
    else label = 'waits for you';
  }
  else label = gate.enforcing ? 'blocked' : 'would block';
  const asks = gate.asks.map(e => EFFECT_LABELS[e] || e).join(', ');
  const title = [
    effects ? `This call ${effects}.` : '',
    gate.decision === 'ask' && asks ? `Asking is required because it ${asks}.` : '',
    `Gate: ${gate.decision} (rule ${gate.rule}${gate.level ? `, level ${gate.level}` : ''}).`,
    gate.enforcing ? '' : 'Recorded only: the gate does not stop or pause calls yet.',
  ].filter(Boolean).join(' ');
  return (
    <span
      className={`ai-chat-gate-chip ${gate.decision}${gate.enforcing ? '' : ' recorded'}`}
      title={title}
      data-testid="ai-chat-gate-chip"
    >
      {label}
    </span>
  );
}

// ---------------------------------------------------------------------------
// Protection view
// ---------------------------------------------------------------------------

function ProtectionRowView({ row }: { row: ProtectionRow }) {
  return (
    <li className="ai-protection-row" data-testid={`ai-protection-row-${row.id}`}>
      <div className="ai-protection-row-head">
        <span className="ai-protection-row-title">{row.title}</span>
        <span className={`ai-protection-status ${row.status}`}>{STATUS_LABELS[row.status] || row.status}</span>
      </div>
      <div className="ai-protection-row-summary">{row.summary}</div>
      {row.details.length > 0 && (
        <ul className="ai-protection-row-details">
          {row.details.map((d, i) => <li key={i}>{d}</li>)}
        </ul>
      )}
      {row.enforced_by && <div className="ai-protection-row-by">Enforced by {row.enforced_by}</div>}
    </li>
  );
}

function ProtectionModal({ model, mode, onModeChanged, onClose, disabled }: {
  model?: string;
  mode: PolicyModeStatus | null;
  onModeChanged: (status: PolicyModeStatus) => void;
  onClose: () => void;
  disabled?: boolean;
}) {
  const [view, setView] = useState<ProtectionView | null>(null);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState('');

  const load = useCallback(() => {
    getProtectionView(model).then(setView).catch(e => setError(e?.message || 'Could not load the protection view.'));
  }, [model]);
  useEffect(() => { load(); }, [load]);

  const choose = async (id: string) => {
    if (!mode || id === mode.mode) return;
    setSaving(id);
    setError('');
    try {
      onModeChanged(await setPolicyMode(id, model));
      load();
    } catch (e: any) {
      setError(e?.message || 'Could not save the mode.');
    } finally {
      setSaving('');
    }
  };

  return (
    <Modal
      overlayClassName="ai-chat-key-modal-overlay"
      className="ai-chat-key-modal ai-protection-modal"
      onClose={onClose}
      data-testid="ai-protection-modal"
      aria-labelledby="ai-protection-title"
    >
      <h3 id="ai-protection-title">How the assistant is limited</h3>
      <div className="ai-protection-body">
        {mode && !mode.enforcing && (
          <div className="ai-protection-banner" role="note">
            The gate records what it would do with each call but does not stop or pause anything yet.
            Submitting and deleting are still confirmed by typing.
          </div>
        )}

        <section aria-label="Mode">
          <div className="ai-protection-section-label">Mode</div>
          {mode?.ok ? (
            <div className="ai-protection-modes" role="radiogroup" aria-label="Assistant mode">
              {mode.modes.map(m => {
                const selected = m.id === mode.mode;
                const capped = m.capped_by.length > 0;
                const unavailable = m.available === false;
                return (
                  <button
                    key={m.id}
                    role="radio"
                    aria-checked={selected}
                    className={`ai-protection-mode${selected ? ' selected' : ''}`}
                    onClick={() => choose(m.id)}
                    disabled={disabled || !!saving || (unavailable && !selected)}
                    data-testid={`ai-protection-mode-${m.id}`}
                  >
                    <span className="ai-protection-mode-name">{m.label}{saving === m.id ? ' …' : ''}</span>
                    <span className="ai-protection-mode-desc">{MODE_DESCRIPTIONS[m.id] || ''}</span>
                    {unavailable && <span className="ai-protection-mode-cap">Not available yet: {m.unavailable_reason}</span>}
                    {capped && !unavailable && (
                      <span className="ai-protection-mode-cap">
                        Limited to level {m.effective_level}: {m.capped_by.map(capText).join('; ')}.
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          ) : (
            <div className="ai-protection-row-summary">The mode cannot be shown: the rulebook did not load.</div>
          )}
          {disabled && <div className="ai-protection-note">The mode can be changed when the current reply finishes.</div>}
          <div className="ai-protection-note">A new mode applies from your next message.</div>
        </section>

        <section aria-label="Guardrails">
          <div className="ai-protection-section-label">Guardrails</div>
          {error && <div className="ai-protection-error" role="alert">{error}</div>}
          {!view && !error && <div className="ai-protection-note">Loading…</div>}
          {view && (
            <>
              <ul className="ai-protection-rows">
                {view.rows.map(row => <ProtectionRowView key={row.id} row={row} />)}
              </ul>
              <div className="ai-protection-note">Checked {new Date(view.checked_at).toLocaleTimeString()}.</div>
            </>
          )}
        </section>
      </div>
      <button className="ai-chat-key-modal-close" onClick={onClose}>Close</button>
    </Modal>
  );
}

// ---------------------------------------------------------------------------
// Mode bar
// ---------------------------------------------------------------------------

/** Load the saved mode for the selected model; null until loaded or when the backend has no policy API. */
export function usePolicyMode(model?: string): [PolicyModeStatus | null, (s: PolicyModeStatus) => void] {
  const [status, setStatus] = useState<PolicyModeStatus | null>(null);
  useEffect(() => {
    let cancelled = false;
    getPolicyMode(model)
      .then(s => { if (!cancelled) setStatus(s); })
      .catch(() => { if (!cancelled) setStatus(null); });
    return () => { cancelled = true; };
  }, [model]);
  return [status, setStatus];
}

/**
 * The mode as a segmented control, the "Explain every step" switch and the
 * way into the protection view. Everything here is read from and saved to
 * /api/policy/mode; a new mode or switch applies from the next message.
 */
export function ModeBar({ status, model, disabled, onChange }: {
  status: PolicyModeStatus | null;
  model?: string;
  disabled?: boolean;
  onChange: (status: PolicyModeStatus) => void;
}) {
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const save = async (patch: { mode?: string; explain_steps?: boolean }) => {
    setSaving(true);
    setError('');
    try {
      onChange(await updatePolicySettings(patch, model));
    } catch (e: any) {
      setError(e?.message || 'Could not save.');
    } finally {
      setSaving(false);
    }
  };

  if (!status) return null;
  if (!status.ok) {
    return (
      <div className="ai-mode-bar broken" data-testid="ai-chat-mode-bar">
        <button className="ai-mode-guardrails" onClick={() => setOpen(true)} data-testid="ai-chat-guardrails">
          No rulebook: the mode cannot be shown
        </button>
        {open && <ProtectionModal model={model} mode={status} onModeChanged={onChange} onClose={() => setOpen(false)} disabled={disabled} />}
      </div>
    );
  }

  const capped = (status.capped_by || []).length > 0;
  const locked = !!status.explain_steps_locked;
  return (
    <div className="ai-mode-bar" data-testid="ai-chat-mode-bar" data-help-id="ai-chat.mode">
      <div className="ai-mode-seg" role="radiogroup" aria-label="How much the assistant does on its own">
        {status.modes.map(m => {
          const selected = m.id === status.mode;
          const unavailable = m.available === false;
          return (
            <button
              key={m.id}
              role="radio"
              aria-checked={selected}
              className={`ai-mode-seg-btn${selected ? ' selected' : ''}${unavailable ? ' unavailable' : ''}`}
              disabled={disabled || saving || (unavailable && !selected)}
              onClick={() => { if (!selected) save({ mode: m.id }); }}
              title={unavailable ? `Not available yet. ${m.unavailable_reason || ''}` : MODE_DESCRIPTIONS[m.id] || ''}
              data-testid={`ai-chat-mode-${m.id}`}
            >
              {m.label}
            </button>
          );
        })}
      </div>
      <div className="ai-mode-hint" aria-hidden="true">
        <span>{'\u2190'} explains more, asks more</span>
        <span>does more on its own {'\u2192'}</span>
      </div>
      <div className="ai-mode-row">
        <label className={`ai-mode-explain${locked ? ' locked' : ''}`}
          title={locked ? 'Guide me always explains every step.' : 'Show what runs, why, the FABlib code and what to check for every step.'}>
          <input
            type="checkbox"
            role="switch"
            checked={!!status.explain_steps}
            disabled={disabled || saving || locked}
            onChange={e => save({ explain_steps: e.target.checked })}
            data-testid="ai-chat-explain-steps"
          />
          Explain every step
        </label>
        <button className="ai-mode-guardrails" onClick={() => setOpen(true)} data-testid="ai-chat-guardrails"
          title="Which guardrails are in place and what enforces each">
          Guardrails
        </button>
        {!status.enforcing && (
          <span className="ai-mode-recorded" title="The gate records what it would do with each call but does not stop or pause anything yet.">
            not enforced yet
          </span>
        )}
      </div>
      {capped && (
        <div className="ai-mode-cap" data-testid="ai-chat-mode-cap">
          {status.label} runs at level {status.level} here: {(status.capped_by || []).map(capText).join('; ')}.
        </div>
      )}
      {error && <div className="ai-mode-error" role="alert">{error}</div>}
      {open && (
        <ProtectionModal model={model} mode={status} onModeChanged={onChange} onClose={() => setOpen(false)} disabled={disabled} />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// The one-time Guide me offer (spec 02 §3: offered at first sign-in, default Ask me)
// ---------------------------------------------------------------------------

export function GuideOffer({ status, model, onChange }: {
  status: PolicyModeStatus | null;
  model?: string;
  onChange: (status: PolicyModeStatus) => void;
}) {
  const [busy, setBusy] = useState(false);
  const guide = status?.modes.find(m => m.id === 'guide');
  if (!status?.ok || status.guide_offered || status.mode === 'guide' || !guide) return null;
  const answer = async (useGuide: boolean) => {
    setBusy(true);
    try {
      onChange(await updatePolicySettings(useGuide ? { mode: 'guide', guide_offered: true } : { guide_offered: true }, model));
    } catch {
      setBusy(false);
    }
  };
  return (
    <div className="ai-guide-offer" data-testid="ai-guide-offer">
      <div className="ai-guide-offer-title">New to the assistant?</div>
      <div className="ai-guide-offer-text">
        <strong>{guide.label}</strong> explains each step in full: what runs, why, the FABlib code, and what to check
        afterwards. You can switch modes at any time above.
      </div>
      <div className="ai-guide-offer-actions">
        <button className="ai-guide-offer-primary" disabled={busy} onClick={() => answer(true)} data-testid="ai-guide-offer-yes">
          Use {guide.label}
        </button>
        <button className="ai-guide-offer-plain" disabled={busy} onClick={() => answer(false)} data-testid="ai-guide-offer-no">
          Stay on {status.label}
        </button>
      </div>
    </div>
  );
}
