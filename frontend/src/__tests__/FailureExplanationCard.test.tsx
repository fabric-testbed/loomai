import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import FailureExplanationCard from '../components/FailureExplanationCard';
import * as api from '../api/client';
import {
  ASSISTANT_DRAFT_EVENT, buildFailureDraft, ensureEpisodeForChat, failedSliceFromContext, getActiveEpisode,
  linkTurnToEpisode, pickRootError, setActiveEpisode, takePendingDraft,
} from '../utils/assistantHandoff';
import type { FailureExplanation } from '../types/fabric';

vi.mock('../api/client', () => ({
  explainFailure: vi.fn(),
  openFeedbackEpisode: vi.fn(),
  markFeedbackEpisodeAsked: vi.fn(),
}));

const SLICE = { id: '3f1c2a9e-0b4d-4c3a-9f7e-1a2b3c4d5e6f', name: 'demo-slice', state: 'StableError' };
const RAW = 'Insufficient resources : Insufficient Resources: site-w2 cannot serve the requested sliver - ram';
const EXPLANATION: FailureExplanation = {
  category: 'insufficient_resources',
  cause: "The site doesn't have a host with enough free cores, RAM or disk for this node.",
  action: 'Choose another site with more free capacity, make the node smaller, or try again later.',
  source: 'slice',
  matched: true,
};

describe('FailureExplanationCard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    takePendingDraft();
    setActiveEpisode(null);
    vi.mocked(api.openFeedbackEpisode).mockResolvedValue({ episode_id: 'ep1', slice_id: SLICE.id, ai_turns: 0 });
    vi.mocked(api.markFeedbackEpisodeAsked).mockResolvedValue({ episode_id: 'ep1', ai_turns: 1 });
  });

  it('shows cause and action above the raw error, which stays collapsed', () => {
    render(<FailureExplanationCard raw={RAW} explanation={EXPLANATION} slice={SLICE} />);
    const card = screen.getByTestId('failure-explanation-card');
    expect(card).toHaveAttribute('data-category', 'insufficient_resources');
    expect(screen.getByText(EXPLANATION.cause)).toBeInTheDocument();
    expect(screen.getByText(/Choose another site/)).toBeInTheDocument();
    const details = card.querySelector('details')!;
    expect(details).not.toHaveAttribute('open');
    expect(details.textContent).toContain(RAW);
    expect(screen.getByText('Show error details')).toBeInTheDocument();
    // The cause precedes the raw text in the DOM.
    expect(card.textContent!.indexOf(EXPLANATION.cause)).toBeLessThan(card.textContent!.indexOf(RAW));
    expect(api.explainFailure).not.toHaveBeenCalled();
  });

  it('fetches an explanation for raw text that has none (boot config)', async () => {
    vi.mocked(api.explainFailure).mockResolvedValue({
      ...EXPLANATION, category: 'apt_lock', cause: 'Another package install was running.', action: 'Wait and rerun.', source: 'boot_config',
    });
    render(<FailureExplanationCard raw="E: Could not get lock /var/lib/dpkg/lock" source="boot_config" />);
    expect(api.explainFailure).toHaveBeenCalledWith('E: Could not get lock /var/lib/dpkg/lock', 'boot_config');
    expect(await screen.findByText('Another package install was running.')).toBeInTheDocument();
    expect(screen.getByText('Wait and rerun.')).toBeInTheDocument();
  });

  it('never shows a cause without an action', () => {
    render(<FailureExplanationCard raw="odd" explanation={{ ...EXPLANATION, action: '' }} showExplainButton={false} />);
    expect(screen.queryByText(EXPLANATION.cause)).not.toBeInTheDocument();
    expect(screen.getByTestId('failure-explanation-card').querySelector('details')).toHaveAttribute('open');
  });

  it('"Explain this failure" opens an episode and hands a draft to the assistant', async () => {
    const onDraft = vi.fn();
    window.addEventListener(ASSISTANT_DRAFT_EVENT, onDraft);
    render(<FailureExplanationCard raw={RAW} explanation={EXPLANATION} slice={SLICE} sliver="node1" />);
    fireEvent.click(screen.getByTestId('failure-explain-button'));
    await waitFor(() => expect(onDraft).toHaveBeenCalled());
    window.removeEventListener(ASSISTANT_DRAFT_EVENT, onDraft);

    expect(api.openFeedbackEpisode).toHaveBeenCalledWith(expect.objectContaining({
      slice_id: SLICE.id, slice_name: 'demo-slice', slice_state: 'StableError', category: 'insufficient_resources',
    }));
    const draft = takePendingDraft()!;
    expect(draft.episodeId).toBe('ep1');
    expect(draft.sliceId).toBe(SLICE.id);
    expect(draft.text).toContain('"demo-slice"');
    expect(draft.text).toContain('StableError');
    expect(draft.text).toContain(RAW);
    expect(draft.text).toContain('node1');
    expect(getActiveEpisode()).toEqual({ id: 'ep1', sliceId: SLICE.id, explicit: true });
  });

  it('still hands over the draft when the episode cannot be opened', async () => {
    vi.mocked(api.openFeedbackEpisode).mockRejectedValue(new Error('offline'));
    render(<FailureExplanationCard raw={RAW} explanation={EXPLANATION} slice={SLICE} />);
    fireEvent.click(screen.getByTestId('failure-explain-button'));
    await waitFor(() => expect(takePendingDraft()?.text).toContain(RAW));
  });
});

describe('assistantHandoff helpers', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setActiveEpisode(null);
    vi.mocked(api.openFeedbackEpisode).mockResolvedValue({ episode_id: 'ep2', slice_id: SLICE.id, ai_turns: 0 });
    vi.mocked(api.markFeedbackEpisodeAsked).mockResolvedValue({ episode_id: 'ep2', ai_turns: 1 });
  });

  it('caps the error text in the draft', () => {
    const text = buildFailureDraft({ sliceName: 's', rawError: 'x'.repeat(5000) });
    expect(text.length).toBeLessThan(2000);
    expect(text).toContain('[truncated]');
  });

  it('recognises a failed slice in the chat context', () => {
    const ctx = JSON.stringify({ id: SLICE.id, name: 'demo-slice', state: 'StableError', error_messages: [] });
    expect(failedSliceFromContext(ctx)).toMatchObject({ id: SLICE.id, state: 'StableError' });
    expect(failedSliceFromContext(JSON.stringify({ id: SLICE.id, state: 'StableOK', error_messages: [] }))).toBeNull();
    expect(failedSliceFromContext('not json')).toBeNull();
    expect(failedSliceFromContext(undefined)).toBeNull();
  });

  it('opens an episode when chatting about a failed slice and links the turn', async () => {
    const ctx = JSON.stringify({ id: SLICE.id, name: 'demo-slice', state: 'ModifyError', error_messages: [] });
    const ep = await ensureEpisodeForChat(ctx);
    expect(ep).toEqual({ id: 'ep2', sliceId: SLICE.id });
    expect(api.openFeedbackEpisode).toHaveBeenCalledWith(expect.objectContaining({ source: 'chat', slice_id: SLICE.id }));
    linkTurnToEpisode('ab'.repeat(16));
    await waitFor(() => expect(api.markFeedbackEpisodeAsked).toHaveBeenCalledWith('ep2', 'ab'.repeat(16)));
  });

  it('does nothing for a healthy slice', async () => {
    expect(await ensureEpisodeForChat(JSON.stringify({ id: SLICE.id, state: 'StableOK', error_messages: [] }))).toBeNull();
    linkTurnToEpisode('ab'.repeat(16));
    await Promise.resolve();
    expect(api.openFeedbackEpisode).not.toHaveBeenCalled();
    expect(api.markFeedbackEpisodeAsked).not.toHaveBeenCalled();
  });

  it('picks a recognised non-cascade error as the root cause', () => {
    const cascade = { message: 'a', explanation: { ...EXPLANATION, category: 'cascade_failure' } };
    const unknown = { message: 'b', explanation: { ...EXPLANATION, category: 'unknown', matched: false } };
    const root = { message: 'c', explanation: EXPLANATION };
    expect(pickRootError([cascade, unknown, root])).toBe(root);
    expect(pickRootError([cascade, unknown])).toBe(unknown);
    expect(pickRootError([])).toBeUndefined();
  });
});
