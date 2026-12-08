import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import AIChatPanel from '../components/AIChatPanel';
import * as api from '../api/client';
import { sendDraftToAssistant, takePendingDraft } from '../utils/assistantHandoff';

vi.mock('../api/client', () => ({
  getConfig: vi.fn(),
  getDefaultModel: vi.fn(),
  getAiModels: vi.fn(),
  getChatAgents: vi.fn(),
  setDefaultModel: vi.fn(),
  refreshAiModels: vi.fn(),
  streamChat: vi.fn(),
  stopChatStream: vi.fn(),
  getModelCapabilities: vi.fn(),
  sendChatFeedback: vi.fn(),
  sendChatGiveUp: vi.fn(),
  getChatCaptureStatus: vi.fn(() => Promise.resolve({ configured: false, capture_conversations: false })),
  openFeedbackEpisode: vi.fn(),
  markFeedbackEpisodeAsked: vi.fn(),
}));

const modelsResponse = {
  default: 'fabric/mock-model',
  fabric: [
    { id: 'fabric/mock-model', name: 'fabric/mock-model', healthy: true, context_length: 128000, tier: 'large', supports_tools: true },
    { id: 'fabric/other-model', name: 'fabric/other-model', healthy: true, context_length: 32000, tier: 'standard', supports_tools: true },
  ],
  nrp: [{ id: 'nrp/mock-model', name: 'nrp/mock-model', healthy: true, context_length: 64000, tier: 'standard', supports_tools: true }],
  custom: {},
  has_key: { fabric: true, nrp: true },
  models: ['fabric/mock-model', 'fabric/other-model'],
  nrp_models: ['nrp/mock-model'],
};

async function* mockChatStream() {
  yield { content: 'Mock assistant response.' };
  yield { done: true };
}

describe('AIChatPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    Element.prototype.scrollIntoView = vi.fn();
    vi.mocked(api.getConfig).mockResolvedValue({ ai_api_key_set: true } as any);
    vi.mocked(api.getDefaultModel).mockResolvedValue({ default: 'fabric/mock-model', source: 'fabric' });
    vi.mocked(api.getAiModels).mockResolvedValue(modelsResponse as any);
    vi.mocked(api.getChatAgents).mockResolvedValue([{ id: 'default', name: 'Default', description: 'Default assistant' }]);
    vi.mocked(api.setDefaultModel).mockResolvedValue({ default: 'fabric/other-model', source: 'fabric' });
    vi.mocked(api.refreshAiModels).mockResolvedValue({ ...modelsResponse, added: 0, removed: 0, updated: 0, message: 'Models up to date' } as any);
    vi.mocked(api.streamChat).mockImplementation(mockChatStream as any);
    vi.mocked(api.stopChatStream).mockResolvedValue({ status: 'stopped' });
    vi.mocked(api.getModelCapabilities).mockResolvedValue({
      model: 'fabric/mock-model',
      id: 'fabric/mock-model',
      provider: 'fabric',
      found: true,
      healthy: true,
      model_type: 'chat',
      endpoint_style: 'chat',
      context_length: 128000,
      tier: 'large',
      supports_tools: true,
      warnings: [],
    });
  });

  it('loads model choices and persists model selection', async () => {
    render(<AIChatPanel onCollapse={() => {}} />);

    const select = await screen.findByTestId('ai-chat-model-select');
    await waitFor(() => expect(select).toHaveValue('fabric/mock-model'));

    fireEvent.change(select, { target: { value: 'fabric/other-model' } });

    expect(api.setDefaultModel).toHaveBeenCalledWith('fabric/other-model', 'fabric');
    expect(localStorage.getItem('loomai-chat-selected-model')).toBe('fabric/other-model');
  });

  it('sends chat prompts through the streaming API', async () => {
    render(<AIChatPanel onCollapse={() => {}} />);

    const input = await screen.findByTestId('ai-chat-input');
    fireEvent.change(input, { target: { value: 'Summarize my slice' } });
    fireEvent.click(screen.getByTestId('ai-chat-send'));

    await waitFor(() => expect(api.streamChat).toHaveBeenCalled());
    expect(await screen.findByText('Summarize my slice')).toBeInTheDocument();
    expect(await screen.findByText('Mock assistant response.')).toBeInTheDocument();
  });

  it('puts a handed-over draft in the input unsent (sidebar panel only)', async () => {
    takePendingDraft();
    const { unmount } = render(<AIChatPanel onCollapse={() => {}} />);
    const plain = await screen.findByTestId('ai-chat-input');
    sendDraftToAssistant({ text: 'Explain my failed slice' });
    expect(plain).toHaveValue('');
    unmount();
    // A panel mounted later (the collapsed sidebar opening) still picks it up.
    render(<AIChatPanel onCollapse={() => {}} acceptDrafts />);
    await waitFor(() => expect(screen.getByTestId('ai-chat-input')).toHaveValue('Explain my failed slice'));
    expect(api.streamChat).not.toHaveBeenCalled();
    sendDraftToAssistant({ text: 'Second draft' });
    await waitFor(() => expect(screen.getByTestId('ai-chat-input')).toHaveValue('Second draft'));
  });

  it('refreshes model metadata from the shared AI controls', async () => {
    render(<AIChatPanel onCollapse={() => {}} />);

    await screen.findByTestId('ai-chat-model-select');
    fireEvent.click(screen.getByTestId('ai-chat-refresh-models'));

    await waitFor(() => expect(api.refreshAiModels).toHaveBeenCalled());
    await waitFor(() => expect(api.getAiModels).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('Models up to date')).toBeInTheDocument();
  });

  it('shows capability warnings for the selected model', async () => {
    vi.mocked(api.getModelCapabilities).mockResolvedValue({
      model: 'fabric/mock-model',
      id: 'fabric/mock-model',
      provider: 'fabric',
      found: true,
      healthy: false,
      model_type: 'chat',
      endpoint_style: 'chat',
      context_length: 128000,
      tier: 'large',
      supports_tools: false,
      warnings: ['Model health check is currently failing.', 'Tool calling is not available for this model.'],
    });

    render(<AIChatPanel onCollapse={() => {}} />);

    expect(await screen.findByTestId('ai-chat-model-warning')).toHaveTextContent('Model health check is currently failing.');
    expect(screen.getByTestId('ai-chat-model-warning')).toHaveTextContent('Tool calling is not available');
  });

  it('saves custom provider model selections with the custom source', async () => {
    const customModelsResponse = {
      ...modelsResponse,
      custom: {
        Local: [
          { id: 'custom-model', name: 'custom-model', healthy: true, context_length: 32000, tier: 'standard', supports_tools: true },
        ],
      },
    };
    vi.mocked(api.getAiModels).mockResolvedValue(customModelsResponse as any);

    render(<AIChatPanel onCollapse={() => {}} />);

    const select = await screen.findByTestId('ai-chat-model-select');
    await screen.findByText(/custom-model/);
    fireEvent.change(select, { target: { value: 'Local:custom-model' } });

    expect(api.setDefaultModel).toHaveBeenCalledWith('Local:custom-model', 'custom:Local');
    expect(localStorage.getItem('loomai-chat-selected-model')).toBe('Local:custom-model');
  });

  async function sendPrompt(text = 'List my slices') {
    const input = await screen.findByTestId('ai-chat-input');
    fireEvent.change(input, { target: { value: text } });
    fireEvent.click(screen.getByTestId('ai-chat-send'));
  }

  const OK = { stored: true, recorded: false, rating: 0, previous: 0, has_comment: false };

  it('rates a captured turn, takes a comment after thumbs-down, and lets the vote change or clear', async () => {
    const traceId = 'a'.repeat(32);
    async function* capturedStream() {
      yield { content: 'Here are your slices.' };
      yield { capture: { trace_id: traceId, content: false } } as any;
      yield { done: true };
    }
    vi.mocked(api.streamChat).mockImplementation(capturedStream as any);
    vi.mocked(api.sendChatFeedback).mockResolvedValue(OK);

    render(<AIChatPanel onCollapse={() => {}} />);
    await sendPrompt();

    fireEvent.click(await screen.findByTestId('ai-chat-feedback-down'));
    await waitFor(() => expect(api.sendChatFeedback).toHaveBeenCalledTimes(1));
    const first = vi.mocked(api.sendChatFeedback).mock.calls[0][0];
    expect(first).toMatchObject({ value: -1, traceId, model: 'fabric/mock-model' });
    expect(first.messageId).toMatch(/^[A-Za-z0-9_-]{8,80}$/);
    expect(first.comment).toBeUndefined();

    // The comment box opens after a thumbs-down and goes out as a second call.
    fireEvent.change(await screen.findByTestId('ai-chat-feedback-comment-input'), { target: { value: 'picked the wrong site' } });
    expect(screen.getByTestId('ai-chat-feedback-comment')).toHaveTextContent('Your comment stays in LoomAI.');
    fireEvent.click(screen.getByTestId('ai-chat-feedback-comment-send'));
    await waitFor(() => expect(api.sendChatFeedback).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.sendChatFeedback).mock.calls[1][0]).toMatchObject({ value: -1, comment: 'picked the wrong site', messageId: first.messageId });
    expect(await screen.findByText('Thanks, comment saved')).toBeInTheDocument();

    // Switch, then clear by clicking the lit thumb again.
    fireEvent.click(screen.getByTestId('ai-chat-feedback-up'));
    await waitFor(() => expect(api.sendChatFeedback).toHaveBeenCalledTimes(3));
    expect(vi.mocked(api.sendChatFeedback).mock.calls[2][0]).toMatchObject({ value: 1 });
    await waitFor(() => expect(screen.getByTestId('ai-chat-feedback-up')).toHaveAttribute('aria-pressed', 'true'));
    fireEvent.click(screen.getByTestId('ai-chat-feedback-up'));
    await waitFor(() => expect(api.sendChatFeedback).toHaveBeenCalledTimes(4));
    expect(vi.mocked(api.sendChatFeedback).mock.calls[3][0]).toMatchObject({ value: 0 });
    expect(screen.getByTestId('ai-chat-feedback-up')).toHaveAttribute('aria-pressed', 'false');
  });

  it('shows thumbs even when the turn was not captured (stored locally, no trace id)', async () => {
    vi.mocked(api.sendChatFeedback).mockResolvedValue(OK);
    render(<AIChatPanel onCollapse={() => {}} />);
    await sendPrompt('Summarize my slice');
    expect(await screen.findByText('Mock assistant response.')).toBeInTheDocument();
    fireEvent.click(await screen.findByTestId('ai-chat-feedback-up'));
    await waitFor(() => expect(api.sendChatFeedback).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.sendChatFeedback).mock.calls[0][0].traceId).toBeUndefined();
  });

  it('serializes rapid clicks on one reply', async () => {
    let release: (v: any) => void = () => {};
    vi.mocked(api.sendChatFeedback)
      .mockImplementationOnce(() => new Promise(res => { release = res; }))
      .mockResolvedValue(OK);
    render(<AIChatPanel onCollapse={() => {}} />);
    await sendPrompt();
    fireEvent.click(await screen.findByTestId('ai-chat-feedback-up'));
    fireEvent.click(screen.getByTestId('ai-chat-feedback-down'));
    await waitFor(() => expect(api.sendChatFeedback).toHaveBeenCalledTimes(1));
    await new Promise(r => setTimeout(r, 20));
    expect(api.sendChatFeedback).toHaveBeenCalledTimes(1);          // second waits for the first
    release(OK);
    await waitFor(() => expect(api.sendChatFeedback).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.sendChatFeedback).mock.calls.map(c => c[0].value)).toEqual([1, -1]);
  });

  it('puts the thumb back when a save fails', async () => {
    vi.mocked(api.sendChatFeedback).mockRejectedValue(new Error('offline'));
    render(<AIChatPanel onCollapse={() => {}} />);
    await sendPrompt();
    fireEvent.click(await screen.findByTestId('ai-chat-feedback-up'));
    expect(await screen.findByText(/Couldn.t save that/)).toBeInTheDocument();
    expect(screen.getByTestId('ai-chat-feedback-up')).toHaveAttribute('aria-pressed', 'false');
  });

  it('asks why after the user stops a reply, and reports the tag', async () => {
    vi.mocked(api.sendChatGiveUp).mockResolvedValue({ stored: true, recorded: false });
    async function* hangingStream(_m: unknown, _model: unknown, opts: { signal: AbortSignal }) {
      yield { content: 'Working on it' };
      await new Promise((_res, rej) => opts.signal.addEventListener('abort', () => rej(Object.assign(new Error('aborted'), { name: 'AbortError' }))));
    }
    vi.mocked(api.streamChat).mockImplementation(hangingStream as any);
    render(<AIChatPanel onCollapse={() => {}} />);
    await sendPrompt();
    await screen.findByText('Working on it');
    fireEvent.click(screen.getByTitle('Stop'));
    expect(await screen.findByText('Why did you stop it?')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('ai-chat-giveup-too_slow'));
    await waitFor(() => expect(api.sendChatGiveUp).toHaveBeenCalledTimes(1));
    const call = vi.mocked(api.sendChatGiveUp).mock.calls[0][0];
    expect(call).toMatchObject({ tag: 'too_slow', reason: 'stop', model: 'fabric/mock-model' });
    expect(call.requestId).toMatch(/^chat-/);
    expect(screen.queryByTestId('ai-chat-giveup')).not.toBeInTheDocument();
  });

  it('asks what went wrong after a turn errors; the row can be hidden', async () => {
    async function* failing() {
      yield { error: 'The model connection dropped.' };
    }
    vi.mocked(api.streamChat).mockImplementation(failing as any);
    render(<AIChatPanel onCollapse={() => {}} />);
    await sendPrompt();
    expect(await screen.findByText('What went wrong?')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Hide this question'));
    expect(screen.queryByTestId('ai-chat-giveup')).not.toBeInTheDocument();
    expect(api.sendChatGiveUp).not.toHaveBeenCalled();
  });
});
