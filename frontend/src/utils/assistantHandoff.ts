/**
 * Hand a prefilled draft to the LoomAI assistant panel, and track the failure
 * episode ("Did the assistant help?") the chat is currently about.
 *
 * The draft is *not sent*: the assistant opens with it in the input box so
 * the user can read and edit it first. A module-level slot holds it until a
 * mounted AIChatPanel takes it, so it survives the chat panel being collapsed
 * (unmounted) when the button is clicked; the window event tells App to open
 * the panel and tells an already-mounted panel to pick it up.
 */
import type { FailureExplanation, SliceData } from '../types/fabric';
import { markFeedbackEpisodeAsked, openFeedbackEpisode } from '../api/client';

export const ASSISTANT_DRAFT_EVENT = 'loomai-assistant-draft';
/** Fired after an episode is opened or answered so the prompt can re-check. */
export const FEEDBACK_EPISODE_EVENT = 'loomai-feedback-episode';

export interface AssistantDraft {
  text: string;
  /** Failure episode this conversation is about (from POST /api/feedback/episodes). */
  episodeId?: string;
  /** Slice UUID the episode is keyed by. */
  sliceId?: string;
}

export interface ActiveEpisode {
  id: string;
  sliceId: string;
  /** Opened by an explicit "Explain this failure" click: not replaced by the chat's slice context. */
  explicit?: boolean;
}

let pendingDraft: AssistantDraft | null = null;
let activeEpisode: ActiveEpisode | null = null;

export function sendDraftToAssistant(draft: AssistantDraft): void {
  pendingDraft = draft;
  if (draft.episodeId && draft.sliceId) activeEpisode = { id: draft.episodeId, sliceId: draft.sliceId, explicit: true };
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(ASSISTANT_DRAFT_EVENT, { detail: draft }));
  }
}

/** Take (and clear) the waiting draft, if any. */
export function takePendingDraft(): AssistantDraft | null {
  const d = pendingDraft;
  pendingDraft = null;
  return d;
}

export function getActiveEpisode(): ActiveEpisode | null {
  return activeEpisode;
}

export function setActiveEpisode(ep: ActiveEpisode | null): void {
  activeEpisode = ep;
}

export function notifyFeedbackEpisodeChanged(): void {
  if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent(FEEDBACK_EPISODE_EVENT));
}

/** Slice states that mean the slice (or its last modify) failed. */
export const FAILED_SLICE_STATES = new Set(['StableError', 'ModifyError']);

/** Keep the draft small: the assistant has a per-model context budget. */
const DRAFT_ERROR_MAX = 1500;

export interface FailureDraftInput {
  sliceName: string;
  sliceState?: string;
  rawError: string;
  explanation?: Pick<FailureExplanation, 'cause'> | null;
  sliver?: string;
  /** What failed, for the opening sentence. */
  source?: FailureExplanation['source'];
}

export function buildFailureDraft({ sliceName, sliceState, rawError, explanation, sliver, source }: FailureDraftInput): string {
  const what = source === 'boot_config'
    ? 'A boot config step failed on'
    : source === 'weave_run'
      ? 'A weave script failed for'
      : 'Something failed on';
  const state = sliceState ? ` (state: ${sliceState})` : '';
  const where = sliver ? `, resource "${sliver}"` : '';
  let err = (rawError || '').trim();
  if (err.length > DRAFT_ERROR_MAX) err = `${err.slice(0, DRAFT_ERROR_MAX)}\n[truncated]`;
  const lines = [
    `${what} my FABRIC slice "${sliceName}"${state}${where}.`,
  ];
  if (explanation?.cause) lines.push(`LoomAI says: ${explanation.cause}`);
  lines.push('', 'Error text:', '```', err || '(no error text)', '```', '',
    'Please explain what went wrong and how I can fix it.');
  return lines.join('\n');
}

export interface ExplainFailureInput {
  /** The failed slice (episodes are keyed by its UUID). */
  slice?: { id: string; name: string; state?: string } | null;
  rawError: string;
  explanation?: Pick<FailureExplanation, 'cause' | 'category'> | null;
  sliver?: string;
  source?: FailureExplanation['source'];
}

/**
 * "Explain this failure": open a feedback episode for the slice (best effort)
 * and hand the assistant an unsent draft describing the failure.
 */
export async function explainFailureInAssistant({ slice, rawError, explanation, sliver, source = 'slice' }: ExplainFailureInput): Promise<void> {
  let episodeId: string | undefined;
  if (slice?.id) {
    try {
      const ep = await openFeedbackEpisode({
        slice_id: slice.id,
        slice_name: slice.name,
        slice_state: slice.state || '',
        category: explanation?.category,
        source,
      });
      episodeId = ep.episode_id;
      notifyFeedbackEpisodeChanged();
    } catch { /* feedback is best effort; the draft still goes to the assistant */ }
  }
  sendDraftToAssistant({
    text: buildFailureDraft({
      sliceName: slice?.name || 'my slice',
      sliceState: slice?.state,
      rawError,
      explanation,
      sliver,
      source,
    }),
    episodeId,
    sliceId: slice?.id,
  });
}

/**
 * If the chat's slice context is a failed slice, return what an episode needs.
 * The context is the selected slice's JSON (App passes it to AIChatPanel).
 */
export function failedSliceFromContext(sliceContext: string | undefined): { id: string; name: string; state: string; category?: string } | null {
  if (!sliceContext) return null;
  let data: Partial<SliceData>;
  try { data = JSON.parse(sliceContext); } catch { return null; }
  if (!data || !data.id) return null;
  const errors = data.error_messages || [];
  const failed = FAILED_SLICE_STATES.has(data.state || '') || errors.length > 0;
  if (!failed) return null;
  const root = pickRootError(errors);
  return { id: data.id, name: data.name || '', state: data.state || '', category: root?.explanation?.category };
}

let episodeReady: Promise<ActiveEpisode | null> = Promise.resolve(null);

/**
 * Called when the user sends a chat message. Keeps the active episode when
 * the chat is still about it; opens one when the selected slice has failed
 * and no episode is active (the "chats about a failed slice" path). Switching
 * to a *different* failed slice starts that slice's episode instead.
 */
export function ensureEpisodeForChat(sliceContext: string | undefined): Promise<ActiveEpisode | null> {
  const failed = failedSliceFromContext(sliceContext);
  const active = activeEpisode;
  if (active && !active.explicit && failed && failed.id !== active.sliceId) activeEpisode = null;
  if (activeEpisode || !failed) {
    episodeReady = Promise.resolve(activeEpisode);
    return episodeReady;
  }
  episodeReady = openFeedbackEpisode({
    slice_id: failed.id, slice_name: failed.name, slice_state: failed.state, category: failed.category, source: 'chat',
  })
    .then(ep => {
      activeEpisode = { id: ep.episode_id, sliceId: failed.id };
      notifyFeedbackEpisodeChanged();
      return activeEpisode;
    })
    .catch(() => null);
  return episodeReady;
}

/** Link an assistant turn (its Langfuse trace id) to the active episode, if any. */
export function linkTurnToEpisode(traceId: string | undefined): void {
  if (!traceId) return;
  episodeReady
    .then(ep => (ep || activeEpisode) && markFeedbackEpisodeAsked((ep || activeEpisode)!.id, traceId))
    .catch(() => { /* best effort */ });
}

const CASCADE = new Set(['cascade_failure', 'dependency_failure']);

/** The error to lead with: a recognised non-cascade one, else unknown, else any. */
export function pickRootError<T extends { explanation?: FailureExplanation }>(errors: T[]): T | undefined {
  const rank = (e: T) => {
    const x = e.explanation;
    if (x?.matched && !CASCADE.has(x.category)) return 0;
    if (!x?.matched) return 1;
    return 2;
  };
  return [...errors].sort((a, b) => rank(a) - rank(b))[0];
}
