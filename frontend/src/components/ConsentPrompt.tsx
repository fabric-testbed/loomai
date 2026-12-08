'use client';
import React, { useState } from 'react';
import { Modal } from './Modal';
import '../styles/toolbar.css';
import '../styles/consent-prompt.css';

/*
 * "Help Improve LoomAI" consent wording, shared by Configure -> LLMs and the
 * onboarding prompt so both always make exactly the same promise. Change it in
 * one place only, and keep docs/LANGFUSE.md in step with it.
 */
export const CAPTURE_CONSENT_LABEL =
  'Share my assistant conversations with the LoomAI team to improve skills and documentation.';

export function CaptureConsentDetails({ style }: { style?: React.CSSProperties }) {
  return (
    <p style={style}>
      When on, your question and the assistant&apos;s answer are stored on FABRIC-operated servers for 90 days,
      with keys, tokens, IP and e-mail addresses removed, along with the settings each tool was called with
      (such as site, image or core count; slice and node names, paths and commands are left out). Tool outputs
      (SSH output, files, topology) are never stored. When off, only anonymous usage details are kept (which
      tools and model calls ran, how long they took and whether they worked, plus your thumbs up or down),
      with no text.
    </p>
  );
}

export interface ConsentPromptProps {
  /** 'modal' after the onboarding tour; 'card' inline on the landing page. */
  variant: 'modal' | 'card';
  /** Records the answer. true = share, false = an explicit "no". */
  onAnswer: (share: boolean) => Promise<void> | void;
  /** Opens Configure -> LLMs. */
  onOpenSettings: () => void;
  /** Modal only: Escape/backdrop hides it without answering (the landing card keeps asking). */
  onDismiss?: () => void;
}

export default function ConsentPrompt({ variant, onAnswer, onOpenSettings, onDismiss }: ConsentPromptProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const answer = async (share: boolean) => {
    setBusy(true);
    setError('');
    try {
      await onAnswer(share);
    } catch {
      setError('Could not save your answer. Try again, or set it in Configure → LLMs.');
    } finally {
      setBusy(false);
    }
  };

  const body = (
    <>
      <h4 id="consent-prompt-title">Help Improve LoomAI</h4>
      <p className="consent-prompt-lead">{CAPTURE_CONSENT_LABEL}</p>
      <CaptureConsentDetails style={{ fontSize: 12, color: 'var(--fabric-text-muted)', lineHeight: 1.5 }} />
      <p className="consent-prompt-note">
        Off by default.{' '}
        <button type="button" className="consent-prompt-link" onClick={onOpenSettings}>
          Change any time in Configure &rarr; LLMs
        </button>
      </p>
      {error && <p className="consent-prompt-error" role="alert">{error}</p>}
      <div className="toolbar-modal-actions">
        <button type="button" onClick={() => answer(false)} disabled={busy} data-testid="consent-prompt-no">
          No thanks
        </button>
        <button type="button" className="primary" onClick={() => answer(true)} disabled={busy} data-testid="consent-prompt-yes">
          Share to help improve LoomAI
        </button>
      </div>
    </>
  );

  if (variant === 'modal') {
    return (
      <Modal
        onClose={onDismiss}
        overlayClassName="toolbar-modal-overlay"
        className="toolbar-modal consent-prompt"
        aria-labelledby="consent-prompt-title"
        data-testid="consent-prompt-modal"
      >
        {body}
      </Modal>
    );
  }
  return (
    <section className="consent-card" aria-labelledby="consent-prompt-title" data-testid="consent-prompt-card">
      {body}
    </section>
  );
}
