'use client';
import React, { useEffect, useState } from 'react';
import type { FailureExplanation } from '../types/fabric';
import { explainFailure } from '../api/client';
import { explainFailureInAssistant } from '../utils/assistantHandoff';
import '../styles/failure-explanation.css';

export interface FailureSliceRef {
  /** Slice UUID (episodes are keyed by it). */
  id: string;
  name: string;
  state?: string;
}

interface FailureExplanationCardProps {
  /** The raw failure text. Always kept, behind a "Show error details" toggle. */
  raw: string;
  /** Explanation from the backend; fetched from /api/failures/explain when absent. */
  explanation?: FailureExplanation | null;
  source?: FailureExplanation['source'];
  /** The failed slice; enables the "Explain this failure" button. */
  slice?: FailureSliceRef | null;
  sliver?: string;
  showExplainButton?: boolean;
  compact?: boolean;
  'data-testid'?: string;
}

/**
 * Plain-language failure card: cause, then what to do, then the raw error
 * (collapsed). A cause is never shown without its action.
 */
export default function FailureExplanationCard({
  raw, explanation, source = 'slice', slice, sliver, showExplainButton = true, compact = false,
  'data-testid': testId = 'failure-explanation-card',
}: FailureExplanationCardProps) {
  const [fetched, setFetched] = useState<FailureExplanation | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (explanation || !raw) return;
    let cancelled = false;
    explainFailure(raw, source)
      .then(x => { if (!cancelled) setFetched(x); })
      .catch(() => { /* raw text is still shown */ });
    return () => { cancelled = true; };
  }, [explanation, raw, source]);

  const exp = explanation || fetched;
  const hasExplanation = !!(exp && exp.cause && exp.action);

  const handleExplain = async () => {
    if (busy) return;
    setBusy(true);
    await explainFailureInAssistant({ slice, rawError: raw, explanation: exp, sliver, source });
    setBusy(false);
  };

  return (
    <div className={`failure-card${compact ? ' compact' : ''}`} data-testid={testId} data-category={exp?.category || ''}>
      {hasExplanation && (
        <>
          <div className="failure-card-cause">
            {exp!.cause}
            {sliver && <span className="failure-card-sliver"> ({sliver})</span>}
          </div>
          <div className="failure-card-action"><strong>What to do:</strong> {exp!.action}</div>
        </>
      )}
      {raw && (
        <details className="failure-card-raw" open={!hasExplanation}>
          <summary>{hasExplanation ? 'Show error details' : 'Error details'}</summary>
          <pre>{raw}</pre>
        </details>
      )}
      {showExplainButton && (
        <button
          type="button"
          className="failure-card-explain"
          onClick={handleExplain}
          disabled={busy}
          data-testid="failure-explain-button"
          title="Open the LoomAI assistant with this failure filled in (you can edit it before sending)"
        >
          Explain this failure
        </button>
      )}
    </div>
  );
}
