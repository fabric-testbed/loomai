'use client';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { answerFeedbackEpisode, getChatCaptureStatus, getPendingFeedbackPrompt } from '../api/client';
import type { FeedbackAnswer, FeedbackPrompt } from '../api/client';
import { FEEDBACK_EPISODE_EVENT, getActiveEpisode, setActiveEpisode } from '../utils/assistantHandoff';
import '../styles/failure-explanation.css';

const POLL_MS = 60_000;
const COMMENT_MAX = 4000;

/** sessionStorage key for this tab's prompt-budget session id. */
export const FEEDBACK_SESSION_KEY = 'loomai-feedback-session';
let memorySession = '';

/**
 * A per-browser-session id: the server shows at most one "did it help?"
 * prompt per session (and snoozes all prompts after two dismissals), so the
 * budget holds across reloads within a tab, and across tabs on the server.
 */
export function feedbackSessionId(): string {
  try {
    let id = sessionStorage.getItem(FEEDBACK_SESSION_KEY) || '';
    if (!id) {
      id = `s-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
      sessionStorage.setItem(FEEDBACK_SESSION_KEY, id);
    }
    return id;
  } catch {
    if (!memorySession) memorySession = `s-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
    return memorySession;
  }
}

export const FEEDBACK_ANSWERS: Array<{ value: Exclude<FeedbackAnswer, 'dismissed'>; label: string }> = [
  { value: 'fixed', label: 'Fixed it' },
  { value: 'partly', label: 'Partly' },
  { value: 'no_help', label: "Didn't help" },
  { value: 'fixed_myself', label: 'I fixed it myself' },
  { value: 'did_not_try', label: "Didn't try it" },
];

interface FeedbackEpisodePromptProps {
  pollMs?: number;
}

/**
 * "Did the assistant's help work?" for a failure episode. A small corner card,
 * not a modal: it never blocks the page, is dismissable, and the server
 * serves at most one question per episode and per browser session, and
 * snoozes every prompt for a week after two dismissals in a row.
 */
export default function FeedbackEpisodePrompt({ pollMs = POLL_MS }: FeedbackEpisodePromptProps) {
  const [prompt, setPrompt] = useState<FeedbackPrompt | null>(null);
  const [showComment, setShowComment] = useState(false);
  const [comment, setComment] = useState('');
  const [sending, setSending] = useState(false);
  const [thanks, setThanks] = useState(false);
  const [capture, setCapture] = useState<{ configured: boolean; optIn: boolean }>({ configured: false, optIn: false });
  const thanksTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const check = useCallback(async () => {
    try {
      const res = await getPendingFeedbackPrompt(feedbackSessionId());
      setPrompt(prev => (prev && res.prompt && prev.episode_id === res.prompt.episode_id ? prev : res.prompt));
    } catch { /* best effort */ }
  }, []);

  useEffect(() => {
    check();
    const t = setInterval(check, pollMs);
    const onEvent = () => { check(); };
    window.addEventListener(FEEDBACK_EPISODE_EVENT, onEvent);
    window.addEventListener('focus', onEvent);
    return () => {
      clearInterval(t);
      window.removeEventListener(FEEDBACK_EPISODE_EVENT, onEvent);
      window.removeEventListener('focus', onEvent);
      if (thanksTimer.current) clearTimeout(thanksTimer.current);
    };
  }, [check, pollMs]);

  useEffect(() => {
    if (!prompt) return;
    getChatCaptureStatus()
      .then(s => setCapture({ configured: !!s.configured, optIn: !!(s.configured && s.capture_conversations) }))
      .catch(() => setCapture({ configured: false, optIn: false }));
  }, [prompt]);

  const submit = async (answer: FeedbackAnswer) => {
    if (!prompt || sending) return;
    setSending(true);
    const current = prompt;
    try {
      await answerFeedbackEpisode(current.episode_id, answer, answer === 'dismissed' ? undefined : comment.trim() || undefined);
    } catch { /* the question is closed for this tab either way */ }
    if (getActiveEpisode()?.id === current.episode_id) setActiveEpisode(null);
    setSending(false);
    setComment('');
    setShowComment(false);
    setPrompt(null);
    if (answer !== 'dismissed') {
      setThanks(true);
      thanksTimer.current = setTimeout(() => setThanks(false), 3000);
    }
  };

  if (thanks && !prompt) {
    return (
      <div className="feedback-prompt" role="status" data-testid="feedback-prompt-thanks">
        <span className="feedback-prompt-thanks">Thanks, that helps us improve the assistant.</span>
      </div>
    );
  }
  if (!prompt) return null;

  const name = prompt.slice_name || 'your slice';
  return (
    <div className="feedback-prompt" role="region" aria-label="Assistant feedback" data-testid="feedback-prompt">
      <div className="feedback-prompt-head">
        <div className="feedback-prompt-question">
          Did the assistant&apos;s help with the failure on &ldquo;{name}&rdquo; work?
        </div>
        <button
          type="button"
          className="feedback-prompt-close"
          aria-label="Dismiss"
          title="Dismiss (won't ask again about this failure)"
          onClick={() => submit('dismissed')}
          disabled={sending}
          data-testid="feedback-prompt-dismiss"
        >
          {'×'}
        </button>
      </div>
      <div className="feedback-prompt-answers">
        {FEEDBACK_ANSWERS.map(a => (
          <button key={a.value} type="button" onClick={() => submit(a.value)} disabled={sending} data-testid={`feedback-answer-${a.value}`}>
            {a.label}
          </button>
        ))}
      </div>
      {!showComment ? (
        <button type="button" className="feedback-prompt-comment-toggle" onClick={() => setShowComment(true)} data-testid="feedback-prompt-add-comment">
          Add a comment (optional)
        </button>
      ) : (
        <>
          <textarea
            value={comment}
            maxLength={COMMENT_MAX}
            onChange={e => setComment(e.target.value.slice(0, COMMENT_MAX))}
            placeholder="What worked or didn't? Then pick an answer above."
            aria-label="Optional comment"
            data-testid="feedback-prompt-comment"
          />
          <div className="feedback-prompt-note">
            {!capture.configured
              ? 'Your answer and comment stay in LoomAI.'
              : capture.optIn
                ? 'Your comment is shared (redacted) with the LoomAI team, as you opted in to conversation sharing.'
                : 'Your comment stays in LoomAI. Only the answer is shared with the LoomAI team.'}
          </div>
        </>
      )}
    </div>
  );
}
