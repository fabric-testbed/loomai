'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import * as api from '../api/client';
import { getHubSession, isHostedSession, reportHubActivity } from '../utils/hubSession';
import type { HubSessionStatus } from '../utils/hubSession';
import '../styles/session-status-banner.css';

/**
 * Tells the user about the ways a working session ends, instead of letting
 * requests start failing with no explanation:
 *
 * - (hosted) the session is about to be shut down for inactivity: a
 *   countdown, and one click or any activity keeps it;
 * - the FABRIC token is about to expire (countdown) or has expired;
 * - the connection to this LoomAI session is gone.
 *
 * In a hosted session it is also what tells the hub the user is active: real
 * interaction (pointer, keyboard) is reported every few minutes. Background
 * polling from an open tab is not, so an unattended tab does go idle.
 *
 * It never blocks the page: a strip under the title bar.
 */
export interface SessionStatusBannerProps {
  /** FABRIC token expiry, seconds since the epoch; omit when there is no token. */
  tokenExp?: number;
  /**
   * Fetch the current token expiry. Called before the first warning and
   * periodically while one is shown; resolves to the fresh expiry (or
   * undefined when there is no token). Without it the banner trusts tokenExp.
   */
  onRecheckToken?: () => Promise<number | undefined>;
  /** Show a countdown this long before a deadline. */
  warnBeforeMs?: number;
  /** How often to check the backend. */
  healthIntervalMs?: number;
  /** Hosted (hub-spawned) session; defaults to detecting it from the page. */
  hosted?: boolean;
  /** How often to report activity / refresh the shutdown deadline. */
  activityIntervalMs?: number;
}

const DEFAULT_WARN_MS = 10 * 60 * 1000;
const DEFAULT_HEALTH_MS = 30 * 1000;
const DEFAULT_ACTIVITY_MS = 5 * 60 * 1000;
// One failed check can be a blip (laptop waking, a slow request); two is not.
const FAILURES_BEFORE_NOTICE = 2;
const RECHECK_TOKEN_MS = 60 * 1000;
// While the shutdown warning is up, activity is reported right away, but not
// more often than this.
const URGENT_REPORT_GAP_MS = 15 * 1000;
const ACTIVITY_EVENTS = ['pointerdown', 'keydown', 'wheel', 'touchstart'] as const;

export function formatCountdown(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${s.toString().padStart(2, '0')}`;
}

export default function SessionStatusBanner({
  tokenExp,
  onRecheckToken,
  warnBeforeMs = DEFAULT_WARN_MS,
  healthIntervalMs = DEFAULT_HEALTH_MS,
  hosted,
  activityIntervalMs = DEFAULT_ACTIVITY_MS,
}: SessionStatusBannerProps) {
  const isHosted = hosted ?? isHostedSession();
  const [now, setNow] = useState(() => Date.now());
  const [connectionLost, setConnectionLost] = useState(false);
  const [dismissedTokenExp, setDismissedTokenExp] = useState<number | null>(null);
  const failuresRef = useRef(0);

  // --- Backend heartbeat ---
  useEffect(() => {
    let cancelled = false;
    const check = async () => {
      const ok = await api.pingBackend();
      if (cancelled) return;
      if (ok) {
        failuresRef.current = 0;
        setConnectionLost(false);
      } else {
        failuresRef.current += 1;
        if (failuresRef.current >= FAILURES_BEFORE_NOTICE) setConnectionLost(true);
      }
    };
    const timer = setInterval(check, healthIntervalMs);
    // Coming back to the tab is when a dead session is most likely noticed.
    const onVisible = () => { if (document.visibilityState === 'visible') check(); };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      cancelled = true;
      clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [healthIntervalMs]);

  // --- Hosted: report activity, learn the shutdown deadline ---
  // cullAt is on this browser's clock: "now + what the hub says is left".
  const [cull, setCull] = useState<{ at: number; reason: string; lateMs: number } | null>(null);
  const interactedRef = useRef(false);
  const lastReportRef = useRef(0);
  const [keeping, setKeeping] = useState(false);

  const applyStatus = useCallback((status: HubSessionStatus | null) => {
    if (!status) return; // hub unreachable: keep what we knew
    if (!status.running || !status.cull_enabled || status.seconds_remaining == null) {
      setCull(null);
      return;
    }
    setCull({
      at: Date.now() + status.seconds_remaining * 1000,
      reason: status.cull_reason || 'idle',
      lateMs: (status.check_interval || 0) * 1000,
    });
  }, []);

  const report = useCallback(async () => {
    interactedRef.current = false;
    lastReportRef.current = Date.now();
    applyStatus(await reportHubActivity());
  }, [applyStatus]);

  useEffect(() => {
    if (!isHosted) return;
    let cancelled = false;
    const onInteract = () => { interactedRef.current = true; };
    for (const ev of ACTIVITY_EVENTS) window.addEventListener(ev, onInteract, { capture: true, passive: true });
    // Opening the page is activity.
    report();
    const timer = setInterval(async () => {
      if (cancelled) return;
      if (interactedRef.current) await report();
      else applyStatus(await getHubSession());
    }, activityIntervalMs);
    return () => {
      cancelled = true;
      clearInterval(timer);
      for (const ev of ACTIVITY_EVENTS) window.removeEventListener(ev, onInteract, { capture: true });
    };
  }, [isHosted, activityIntervalMs, report, applyStatus]);

  const cullRemaining = cull ? cull.at - now : Infinity;
  const cullWarning = isHosted && cull !== null && cullRemaining <= warnBeforeMs;

  // While the warning is up, any activity keeps the session without a click.
  useEffect(() => {
    if (!cullWarning) return;
    if (interactedRef.current && Date.now() - lastReportRef.current >= URGENT_REPORT_GAP_MS) report();
  }, [cullWarning, now, report]);

  const handleKeep = useCallback(async () => {
    setKeeping(true);
    try { await report(); } finally { setKeeping(false); }
  }, [report]);

  // --- Token ---
  const expMs = tokenExp ? tokenExp * 1000 : 0;
  const tokenRemaining = expMs ? expMs - now : Infinity;
  const tokenInWindow = tokenRemaining <= warnBeforeMs;

  // Confirm the expiry before warning, and keep confirming while shown.
  // confirmedExp is the expiry the last recheck returned (0 = no token).
  const [confirmedExp, setConfirmedExp] = useState<number | null>(null);
  const recheckRef = useRef(onRecheckToken);
  recheckRef.current = onRecheckToken;
  useEffect(() => {
    if (!tokenInWindow || !expMs || !recheckRef.current) return;
    let cancelled = false;
    const recheck = async () => {
      try {
        const fresh = await recheckRef.current?.();
        if (!cancelled) setConfirmedExp(fresh ?? 0);
      } catch {
        // Cannot confirm (backend unreachable): say nothing about the token;
        // the connection notice covers that case.
      }
    };
    recheck();
    const timer = setInterval(recheck, RECHECK_TOKEN_MS);
    return () => { cancelled = true; clearInterval(timer); };
  }, [tokenInWindow, expMs]);
  const tokenConfirmed = !onRecheckToken || confirmedExp === tokenExp;

  // --- Clock: every second only while a countdown is on screen ---
  const counting = (cullWarning && cullRemaining > 0) || (!!expMs && tokenInWindow && tokenRemaining > 0);
  const watching = isHosted || !!expMs;
  useEffect(() => {
    if (!watching) return;
    const timer = setInterval(() => setNow(Date.now()), counting ? 1000 : 15000);
    return () => clearInterval(timer);
  }, [watching, counting]);

  if (connectionLost) {
    return (
      <div className="session-status-banner error" role="alert" data-testid="session-banner-connection">
        <span>
          <strong>Connection to your LoomAI session was lost.</strong>{' '}
          It may have restarted or been shut down after a period of inactivity. Drafts, saved layouts and
          provisioned slices are kept; unsaved edits in this page and running terminals are not.
        </span>
        <button onClick={() => window.location.reload()} data-testid="session-banner-reload">Reload</button>
      </div>
    );
  }

  if (cullWarning && cull) {
    const why = cull.reason === 'max_age'
      ? 'it has been running for a long time and is now idle'
      : cull.reason === 'legacy'
        ? 'it has reached its time limit'
        : 'it has been idle';
    return (
      <div className="session-status-banner warn" role="alert" data-testid="session-banner-cull">
        <span>
          {cullRemaining > 0 ? (
            <>
              This LoomAI session will be shut down in{' '}
              <strong className="session-status-countdown" data-testid="session-banner-cull-countdown">
                {formatCountdown(cullRemaining)}
              </strong>{' '}
              because {why}.
            </>
          ) : (
            <><strong>This LoomAI session is about to be shut down</strong> because {why}.</>
          )}
          {' '}Your slices keep running; drafts and saved layouts are kept. Running terminals and jobs here stop.
        </span>
        <button className="primary" onClick={handleKeep} disabled={keeping} data-testid="session-banner-keep">
          {keeping ? 'Keeping…' : 'Keep working'}
        </button>
      </div>
    );
  }

  if (!expMs || !tokenInWindow || !tokenConfirmed || dismissedTokenExp === tokenExp) return null;

  if (tokenRemaining <= 0) {
    return (
      <div className="session-status-banner error" role="alert" data-testid="session-banner-token-expired">
        <span>
          <strong>Your FABRIC token has expired.</strong>{' '}
          Slice operations will fail until it is refreshed: log in again, or refresh the token in Settings.
          Your slices keep running.
        </span>
        <button onClick={() => setDismissedTokenExp(tokenExp ?? null)} aria-label="Dismiss">Dismiss</button>
      </div>
    );
  }

  return (
    <div className="session-status-banner warn" role="status" data-testid="session-banner-token-expiring">
      <span>
        Your FABRIC token expires in{' '}
        <strong className="session-status-countdown" data-testid="session-banner-countdown">{formatCountdown(tokenRemaining)}</strong>.
        {' '}Refresh it (log in again, or in Settings) to keep submitting and modifying slices.
      </span>
      <button onClick={() => setDismissedTokenExp(tokenExp ?? null)} aria-label="Dismiss">Dismiss</button>
    </div>
  );
}
