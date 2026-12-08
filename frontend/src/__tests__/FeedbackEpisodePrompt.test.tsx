import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import FeedbackEpisodePrompt, { FEEDBACK_ANSWERS, FEEDBACK_SESSION_KEY, feedbackSessionId } from '../components/FeedbackEpisodePrompt';
import * as api from '../api/client';
import { getActiveEpisode, setActiveEpisode } from '../utils/assistantHandoff';

vi.mock('../api/client', () => ({
  getPendingFeedbackPrompt: vi.fn(),
  answerFeedbackEpisode: vi.fn(),
  getChatCaptureStatus: vi.fn(),
  openFeedbackEpisode: vi.fn(),
  markFeedbackEpisodeAsked: vi.fn(),
}));

const PROMPT = {
  episode_id: 'ep1',
  slice_id: '3f1c2a9e-0b4d-4c3a-9f7e-1a2b3c4d5e6f',
  slice_name: 'demo-slice',
  category: 'insufficient_resources',
  source: 'slice',
  ai_turns: 2,
};

describe('FeedbackEpisodePrompt', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getPendingFeedbackPrompt).mockResolvedValue({ prompt: PROMPT, prompts_enabled: true });
    vi.mocked(api.answerFeedbackEpisode).mockResolvedValue({ episode_id: 'ep1', answer: 'fixed', already_answered: false, recorded: true });
    vi.mocked(api.getChatCaptureStatus).mockResolvedValue({ configured: true, capture_conversations: false } as any);
  });

  it('polls with a stable per-session id so the server can enforce one prompt per session', async () => {
    sessionStorage.removeItem(FEEDBACK_SESSION_KEY);
    const { unmount } = render(<FeedbackEpisodePrompt />);
    await waitFor(() => expect(api.getPendingFeedbackPrompt).toHaveBeenCalled());
    const session = vi.mocked(api.getPendingFeedbackPrompt).mock.calls[0][0];
    expect(session).toMatch(/^[A-Za-z0-9_-]{1,100}$/);
    expect(sessionStorage.getItem(FEEDBACK_SESSION_KEY)).toBe(session);
    unmount();
    render(<FeedbackEpisodePrompt />);
    await waitFor(() => expect(api.getPendingFeedbackPrompt).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.getPendingFeedbackPrompt).mock.calls[1][0]).toBe(session);
    expect(feedbackSessionId()).toBe(session);
  });

  it('renders nothing when no question is due', async () => {
    vi.mocked(api.getPendingFeedbackPrompt).mockResolvedValue({ prompt: null, prompts_enabled: true });
    const { container } = render(<FeedbackEpisodePrompt />);
    await waitFor(() => expect(api.getPendingFeedbackPrompt).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it('asks about the slice with all five answers, non-blocking (not a dialog)', async () => {
    render(<FeedbackEpisodePrompt />);
    const prompt = await screen.findByTestId('feedback-prompt');
    expect(prompt).toHaveTextContent('demo-slice');
    expect(prompt).not.toHaveAttribute('role', 'dialog');
    expect(prompt).not.toHaveAttribute('aria-modal');
    for (const a of FEEDBACK_ANSWERS) expect(screen.getByTestId(`feedback-answer-${a.value}`)).toBeInTheDocument();
    expect(FEEDBACK_ANSWERS.map(a => a.value)).toEqual(['fixed', 'partly', 'no_help', 'fixed_myself', 'did_not_try']);
  });

  it('records one answer with the optional comment, then thanks and closes', async () => {
    setActiveEpisode({ id: 'ep1', sliceId: PROMPT.slice_id });
    render(<FeedbackEpisodePrompt />);
    await screen.findByTestId('feedback-prompt');
    fireEvent.click(screen.getByTestId('feedback-prompt-add-comment'));
    const box = screen.getByTestId('feedback-prompt-comment');
    expect(box).toHaveAttribute('maxLength', '4000');
    expect(await screen.findByText(/Only the answer is shared/)).toBeInTheDocument();
    fireEvent.change(box, { target: { value: 'moved to another site' } });
    fireEvent.click(screen.getByTestId('feedback-answer-partly'));
    await waitFor(() => expect(api.answerFeedbackEpisode).toHaveBeenCalledWith('ep1', 'partly', 'moved to another site'));
    expect(await screen.findByTestId('feedback-prompt-thanks')).toBeInTheDocument();
    expect(screen.queryByTestId('feedback-prompt')).not.toBeInTheDocument();
    expect(getActiveEpisode()).toBeNull();
    expect(api.answerFeedbackEpisode).toHaveBeenCalledTimes(1);
  });

  it('can be dismissed, which closes the episode without thanks', async () => {
    render(<FeedbackEpisodePrompt />);
    await screen.findByTestId('feedback-prompt');
    fireEvent.click(screen.getByTestId('feedback-prompt-dismiss'));
    await waitFor(() => expect(api.answerFeedbackEpisode).toHaveBeenCalledWith('ep1', 'dismissed', undefined));
    await waitFor(() => expect(screen.queryByTestId('feedback-prompt')).not.toBeInTheDocument());
    expect(screen.queryByTestId('feedback-prompt-thanks')).not.toBeInTheDocument();
  });

  it('says the comment stays local when capture is not configured', async () => {
    vi.mocked(api.getChatCaptureStatus).mockResolvedValue({ configured: false, capture_conversations: false } as any);
    render(<FeedbackEpisodePrompt />);
    await screen.findByTestId('feedback-prompt');
    fireEvent.click(screen.getByTestId('feedback-prompt-add-comment'));
    expect(await screen.findByText('Your answer and comment stay in LoomAI.')).toBeInTheDocument();
  });

  it('polls for a question that becomes due later', async () => {
    vi.useFakeTimers();
    try {
      vi.mocked(api.getPendingFeedbackPrompt).mockResolvedValueOnce({ prompt: null, prompts_enabled: true });
      render(<FeedbackEpisodePrompt pollMs={1000} />);
      await act(async () => { await Promise.resolve(); });
      expect(screen.queryByTestId('feedback-prompt')).not.toBeInTheDocument();
      await act(async () => { vi.advanceTimersByTime(1000); await Promise.resolve(); await Promise.resolve(); });
      expect(screen.getByTestId('feedback-prompt')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
});
