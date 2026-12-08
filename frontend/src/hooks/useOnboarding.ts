'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import * as api from '../api/client';
import type { OnboardingState } from '../api/client';

/** The tour that starts on login and ends with the consent prompt. */
export const ONBOARDING_TOUR_ID = 'discover-loomai';

/** sessionStorage guard: the onboarding tour starts at most once per browser session. */
export const TOUR_SESSION_KEY = 'loomai-onboarding-tour-shown';

function sessionFlagSet(): boolean {
  try { return sessionStorage.getItem(TOUR_SESSION_KEY) === '1'; } catch { return false; }
}

function setSessionFlag(): void {
  try { sessionStorage.setItem(TOUR_SESSION_KEY, '1'); } catch { /* storage unavailable */ }
}

/** True when the tour should auto-start now: the setting is on and this session has not shown it yet. */
export function shouldAutoStartTour(state: Pick<OnboardingState, 'show_tour_on_login'> | null): boolean {
  return !!state?.show_tour_on_login && !sessionFlagSet();
}

export interface UseOnboarding {
  state: OnboardingState | null;
  /** The consent prompt still needs an answer (never true for users who already opted in,
   *  nor when this deployment collects no conversations). */
  consentPending: boolean;
  /** Show the consent dialog now (set after the onboarding tour ends). */
  consentModalOpen: boolean;
  /** Call when a tour closes (Done or Exit Tour). */
  onTourEnded: (tourId: string | null) => void;
  /** Hide the dialog without answering; the landing card keeps asking. */
  dismissConsentModal: () => void;
  answerConsent: (share: boolean) => Promise<void>;
  setShowTourOnLogin: (show: boolean) => Promise<void>;
  /** Re-read the state (e.g. after Configure saved). */
  refresh: () => Promise<void>;
}

/**
 * Onboarding: starts the Discover LoomAI tour once per browser session while
 * `ui.show_tour_on_login` is on, and asks the "Help Improve LoomAI" consent
 * question after it until the user answers either way. `enabled` holds this
 * off until the user is signed in.
 */
export function useOnboarding(startTour: (tourId: string) => void, enabled = true): UseOnboarding {
  const [state, setState] = useState<OnboardingState | null>(null);
  const [consentModalOpen, setConsentModalOpen] = useState(false);
  const startTourRef = useRef(startTour);
  startTourRef.current = startTour;

  const refresh = useCallback(async () => {
    try {
      setState(await api.getOnboarding());
    } catch { /* backend unavailable: no tour, no prompt */ }
  }, []);

  // Wait until the user is past the login page; runs once after that.
  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    api.getOnboarding().then(s => {
      if (cancelled) return;
      setState(s);
      if (shouldAutoStartTour(s)) {
        setSessionFlag();
        startTourRef.current(ONBOARDING_TOUR_ID);
      }
    }).catch(() => {});
    return () => { cancelled = true; };
  }, [enabled]);

  // No collector in this deployment (capture_configured === false): there is
  // nothing to consent to, so neither the modal nor the landing card asks.
  const consentPending = !!state && state.capture_configured !== false
    && !state.capture_conversations_answered && !state.capture_conversations;

  const onTourEnded = useCallback((tourId: string | null) => {
    if (tourId === ONBOARDING_TOUR_ID && consentPending) setConsentModalOpen(true);
  }, [consentPending]);

  const answerConsent = useCallback(async (share: boolean) => {
    const next = await api.updateOnboarding({ capture_conversations: share });
    setState(next);
    setConsentModalOpen(false);
  }, []);

  const setShowTourOnLogin = useCallback(async (show: boolean) => {
    // Optimistic so the tour checkbox reacts at once; reconcile with the server.
    setState(prev => (prev ? { ...prev, show_tour_on_login: show } : prev));
    try {
      setState(await api.updateOnboarding({ show_tour_on_login: show }));
    } catch {
      setState(prev => (prev ? { ...prev, show_tour_on_login: !show } : prev));
    }
  }, []);

  const dismissConsentModal = useCallback(() => setConsentModalOpen(false), []);

  return {
    state,
    consentPending,
    consentModalOpen: consentModalOpen && consentPending,
    onTourEnded,
    dismissConsentModal,
    answerConsent,
    setShowTourOnLogin,
    refresh,
  };
}
