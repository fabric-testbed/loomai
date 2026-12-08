import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import * as api from '../api/client';
import ConsentPrompt, { CAPTURE_CONSENT_LABEL } from '../components/ConsentPrompt';
import GuidedTour from '../components/GuidedTour';
import { useOnboarding, ONBOARDING_TOUR_ID, TOUR_SESSION_KEY } from '../hooks/useOnboarding';
import type { OnboardingState } from '../api/client';

vi.mock('../api/client', () => ({
  getOnboarding: vi.fn(),
  updateOnboarding: vi.fn(),
}));

function state(over: Partial<OnboardingState> = {}): OnboardingState {
  return {
    show_tour_on_login: true,
    capture_conversations: false,
    capture_conversations_answered: false,
    ...over,
  };
}

async function mount(initial: OnboardingState, enabled = true) {
  vi.mocked(api.getOnboarding).mockResolvedValue(initial);
  const startTour = vi.fn();
  const hook = renderHook(({ on }) => useOnboarding(startTour, on), { initialProps: { on: enabled } });
  if (enabled) await waitFor(() => expect(hook.result.current.state).not.toBeNull());
  return { ...hook, startTour };
}

describe('useOnboarding: tour on login', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
  });

  it('starts the onboarding tour in a new browser session', async () => {
    const { startTour } = await mount(state());
    expect(startTour).toHaveBeenCalledWith(ONBOARDING_TOUR_ID);
    expect(sessionStorage.getItem(TOUR_SESSION_KEY)).toBe('1');
  });

  it('does not start it again in the same session', async () => {
    const first = await mount(state());
    expect(first.startTour).toHaveBeenCalledTimes(1);
    first.unmount();
    const second = await mount(state());
    expect(second.startTour).not.toHaveBeenCalled();
  });

  it('does not start it after the user opted out', async () => {
    const { startTour } = await mount(state({ show_tour_on_login: false }));
    expect(startTour).not.toHaveBeenCalled();
    expect(sessionStorage.getItem(TOUR_SESSION_KEY)).toBeNull();
  });

  it('starts again in a new session once the setting is re-enabled', async () => {
    const off = await mount(state({ show_tour_on_login: false }));
    expect(off.startTour).not.toHaveBeenCalled();
    off.unmount();
    // Re-enabled in Configure; next browser session.
    sessionStorage.clear();
    const on = await mount(state({ show_tour_on_login: true }));
    expect(on.startTour).toHaveBeenCalledWith(ONBOARDING_TOUR_ID);
  });

  it('waits until the user is signed in', async () => {
    const { startTour, rerender } = await mount(state(), false);
    expect(api.getOnboarding).not.toHaveBeenCalled();
    rerender({ on: true });
    await waitFor(() => expect(startTour).toHaveBeenCalledWith(ONBOARDING_TOUR_ID));
  });

  it('persists "Don\'t show me this tour again"', async () => {
    const { result } = await mount(state());
    vi.mocked(api.updateOnboarding).mockResolvedValue(state({ show_tour_on_login: false }));
    await act(() => result.current.setShowTourOnLogin(false));
    expect(api.updateOnboarding).toHaveBeenCalledWith({ show_tour_on_login: false });
    expect(result.current.state?.show_tour_on_login).toBe(false);
  });
});

describe('useOnboarding: consent prompt', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
  });

  it('asks after the onboarding tour ends while unanswered', async () => {
    const { result } = await mount(state());
    expect(result.current.consentPending).toBe(true);
    expect(result.current.consentModalOpen).toBe(false);
    act(() => result.current.onTourEnded('hello-fabric'));
    expect(result.current.consentModalOpen).toBe(false);
    act(() => result.current.onTourEnded(ONBOARDING_TOUR_ID));
    expect(result.current.consentModalOpen).toBe(true);
  });

  it.each([true, false])('stops asking after answer=%s, and only "yes" opts in', async (share) => {
    const { result } = await mount(state());
    act(() => result.current.onTourEnded(ONBOARDING_TOUR_ID));
    vi.mocked(api.updateOnboarding).mockResolvedValue(
      state({ capture_conversations: share, capture_conversations_answered: true }),
    );
    await act(() => result.current.answerConsent(share));
    expect(api.updateOnboarding).toHaveBeenCalledWith({ capture_conversations: share });
    expect(result.current.consentPending).toBe(false);
    expect(result.current.consentModalOpen).toBe(false);
    act(() => result.current.onTourEnded(ONBOARDING_TOUR_ID));
    expect(result.current.consentModalOpen).toBe(false);
  });

  it('never asks a user who already answered or opted in', async () => {
    const answered = await mount(state({ capture_conversations_answered: true }));
    expect(answered.result.current.consentPending).toBe(false);
    answered.unmount();
    const optedIn = await mount(state({ capture_conversations: true }));
    expect(optedIn.result.current.consentPending).toBe(false);
  });

  it('does not ask when this deployment collects no conversations', async () => {
    const { result } = await mount(state({ capture_configured: false }));
    expect(result.current.consentPending).toBe(false);
    act(() => result.current.onTourEnded(ONBOARDING_TOUR_ID));
    expect(result.current.consentModalOpen).toBe(false);
  });

  it('asks when a collector is configured', async () => {
    const { result } = await mount(state({ capture_configured: true }));
    expect(result.current.consentPending).toBe(true);
  });
});

describe('ConsentPrompt', () => {
  it('reuses the Configure wording and records yes / no', async () => {
    const onAnswer = vi.fn().mockResolvedValue(undefined);
    const onOpenSettings = vi.fn();
    render(<ConsentPrompt variant="modal" onAnswer={onAnswer} onOpenSettings={onOpenSettings} />);

    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.getByText(CAPTURE_CONSENT_LABEL)).toBeInTheDocument();
    expect(screen.getByText(/stored on FABRIC-operated servers for 90 days/)).toBeInTheDocument();
    expect(screen.getByText(/Off by default/)).toBeInTheDocument();

    fireEvent.click(screen.getByText('Share to help improve LoomAI'));
    await waitFor(() => expect(onAnswer).toHaveBeenCalledWith(true));
    fireEvent.click(screen.getByText('No thanks'));
    await waitFor(() => expect(onAnswer).toHaveBeenCalledWith(false));
    fireEvent.click(screen.getByText(/Change any time in Configure/));
    expect(onOpenSettings).toHaveBeenCalled();
  });

  it('shows an error and keeps asking if saving fails', async () => {
    const onAnswer = vi.fn().mockRejectedValue(new Error('offline'));
    render(<ConsentPrompt variant="card" onAnswer={onAnswer} onOpenSettings={vi.fn()} />);
    fireEvent.click(screen.getByTestId('consent-prompt-yes'));
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.getByTestId('consent-prompt-card')).toBeInTheDocument();
  });
});

describe('GuidedTour "Don\'t show me this tour again"', () => {
  const steps = [{
    id: 's1', title: 'Welcome', content: 'Hello', targetSelector: '_fullscreen',
    requiredView: 'landing' as const, tooltipPosition: 'bottom' as const,
  }];
  const base = {
    active: true, steps, step: 0, onStepChange: vi.fn(), onDismiss: vi.fn(), onClose: vi.fn(),
    onOpenSettings: vi.fn(), onCloseSettings: vi.fn(), settingsOpen: false, onSwitchView: vi.fn(),
    currentView: 'landing', tourContext: {},
  };

  it('is shown only when requested and reports changes', () => {
    const { rerender } = render(<GuidedTour {...base} />);
    expect(screen.queryByTestId('tour-dont-show-again')).toBeNull();

    const onChange = vi.fn();
    rerender(<GuidedTour {...base} dontShowAgain={{ checked: false, onChange }} />);
    const box = screen.getByLabelText("Don't show me this tour again");
    expect(box).not.toBeChecked();
    fireEvent.click(box);
    expect(onChange).toHaveBeenCalledWith(true);
  });
});
