'use client';
/**
 * The approvals tray (WARP phase 1): a title-bar badge with the number of
 * agent calls waiting for the user, and a list where each can be approved or
 * denied. It covers every surface the gate asks on: the chat panel, a coding
 * agent's REST call and the MCP server.
 *
 * A chat call is approved and run, as its card's button does; the card then
 * picks up the result (APPROVAL_DECIDED_EVENT). A coding agent's call is only
 * marked approved: the agent sends the same request again with the approval
 * and it runs once. What each call does is shown from the call itself.
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  approveAndRun, approveApproval, denyApproval, listApprovals, type PendingApproval,
} from '../api/client';
import { EFFECT_LABELS } from './AssistantProtection';
import { APPROVAL_DECIDED_EVENT, argLine } from './ToolStep';

export const TRAY_POLL_MS = 5000;

const SOURCE: Record<string, string> = {
  chat: 'LoomAI chat',
  rest: 'Coding agent',
  harness: 'Coding agent (MCP)',
};

function what(a: PendingApproval): string {
  if (a.surface === 'rest' && a.shown?.method && a.shown?.path) return `${a.shown.method} ${a.shown.path}`;
  return a.tool;
}

function shownArguments(a: PendingApproval): Record<string, unknown> {
  const { _request, ...rest } = a.arguments || {};
  return rest;
}

function bodyHash(a: PendingApproval): string | undefined {
  const req = (a.arguments as any)?._request;
  return typeof req?.body_sha256 === 'string' ? req.body_sha256 : undefined;
}

function age(a: PendingApproval, now: number): string {
  const s = Math.max(0, Math.round(now / 1000 - a.created));
  return s < 60 ? `${s}s ago` : `${Math.floor(s / 60)}m ago`;
}

function expiresIn(a: PendingApproval, now: number): string {
  const left = Math.max(0, Math.round(a.expires - now / 1000));
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
}

export default function ApprovalsTray() {
  const [items, setItems] = useState<PendingApproval[]>([]);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<Record<string, 'approve' | 'deny'>>({});
  const [error, setError] = useState('');
  const [now, setNow] = useState(() => Date.now());
  const wrapper = useRef<HTMLDivElement>(null);

  const refresh = useCallback(async () => {
    try {
      const out = await listApprovals('pending');
      setItems(out?.approvals || []);
    } catch {
      /* the backend is restarting or unreachable: keep what is shown */
    }
    setNow(Date.now());
  }, []);

  useEffect(() => {
    refresh();
    const timer = setInterval(() => {
      if (typeof document === 'undefined' || document.visibilityState !== 'hidden') refresh();
    }, TRAY_POLL_MS);
    return () => clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (wrapper.current && !wrapper.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', close);
    return () => document.removeEventListener('mousedown', close);
  }, [open]);

  useEffect(() => { if (items.length === 0) setOpen(false); }, [items.length]);

  const decide = async (a: PendingApproval, action: 'approve' | 'deny') => {
    setBusy(b => ({ ...b, [a.approval_id]: action }));
    setError('');
    try {
      if (action === 'deny') await denyApproval(a.approval_id);
      else if (a.surface === 'chat') await approveAndRun(a.approval_id);
      else await approveApproval(a.approval_id);
      window.dispatchEvent(new CustomEvent(APPROVAL_DECIDED_EVENT, { detail: a.approval_id }));
    } catch (e: any) {
      setError(e?.status === 409 ? 'That approval was already decided or has expired.'
        : (e?.message || 'The decision could not be sent.'));
    } finally {
      setBusy(b => { const next = { ...b }; delete next[a.approval_id]; return next; });
      refresh();
    }
  };

  if (items.length === 0) return null;
  const count = items.length;

  return (
    <div className="title-approvals-wrapper" ref={wrapper}>
      <button
        type="button"
        className="title-approvals-badge"
        onClick={() => setOpen(o => !o)}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={`${count} agent ${count === 1 ? 'call' : 'calls'} waiting for your approval`}
        title="Agent calls waiting for your approval"
        data-testid="approvals-badge"
      >
        <span aria-hidden="true">{'⏳'}</span> {count} waiting
      </button>
      {open && (
        <div className="title-approvals-panel" role="dialog" aria-label="Waiting for your approval"
          data-testid="approvals-panel">
          <div className="title-approvals-head">Waiting for your approval</div>
          <ul className="title-approvals-list">
            {items.map(a => {
              const args = argLine(shownArguments(a));
              const effects = (a.effects || []).map(e => EFFECT_LABELS[e] || e).join(', ');
              const hash = bodyHash(a);
              const state = busy[a.approval_id];
              return (
                <li key={a.approval_id} className="title-approvals-item" data-testid="approvals-item">
                  <div className="title-approvals-source">
                    <span>
                      {SOURCE[a.surface] || a.surface}
                      {a.conversation_id && <span className="title-approvals-session"
                        title="Only this session can use the approval">{' \u00b7 '}{a.conversation_id}</span>}
                      {' \u00b7 '}{age(a, now)}
                    </span>
                    <span className="title-approvals-expires" title="Expires unless decided">
                      {expiresIn(a, now)}
                    </span>
                  </div>
                  <code className="title-approvals-what">{what(a)}</code>
                  {args && <div className="title-approvals-args">{args}</div>}
                  {hash && <div className="title-approvals-hash" title="The approval covers exactly this body">
                    body {hash.slice(0, 19)}{'…'}</div>}
                  {effects && <div className="title-approvals-effects">This call {effects}.</div>}
                  <div className="title-approvals-actions">
                    <button type="button" className="ai-step-approve" disabled={!!state}
                      onClick={() => decide(a, 'approve')} data-testid="approvals-approve">
                      {state === 'approve' ? 'Approving…' : a.surface === 'chat' ? 'Approve and run' : 'Approve'}
                    </button>
                    <button type="button" className="ai-step-deny" disabled={!!state}
                      onClick={() => decide(a, 'deny')} data-testid="approvals-deny">
                      {state === 'deny' ? 'Denying…' : 'Deny'}
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
          {error && <div className="ai-step-approval-error" role="alert">{error}</div>}
        </div>
      )}
    </div>
  );
}
