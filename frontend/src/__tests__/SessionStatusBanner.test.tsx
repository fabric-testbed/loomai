import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import SessionStatusBanner, { formatCountdown } from '../components/SessionStatusBanner';
import * as api from '../api/client';
import * as hub from '../utils/hubSession';

vi.mock('../api/client', () => ({ pingBackend: vi.fn() }));
vi.mock('../utils/hubSession', () => ({
  isHostedSession: vi.fn(() => false),
  reportHubActivity: vi.fn(),
  getHubSession: vi.fn(),
}));

const NOW = new Date('2026-12-08T12:00:00Z').getTime();

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  vi.mocked(api.pingBackend).mockResolvedValue(true);
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.clearAllMocks();
});

const expIn = (ms: number) => Math.floor((NOW + ms) / 1000);

describe('SessionStatusBanner', () => {
  it('formats the countdown as m:ss', () => {
    expect(formatCountdown(125000)).toBe('2:05');
    expect(formatCountdown(-5)).toBe('0:00');
  });

  it('shows nothing while the token is far from expiry and the backend answers', async () => {
    const { container } = render(<SessionStatusBanner tokenExp={expIn(45 * 60 * 1000)} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(31000); });
    expect(container).toBeEmptyDOMElement();
  });

  it('counts down inside the warning window, then reports expiry', async () => {
    render(<SessionStatusBanner tokenExp={expIn(2 * 60 * 1000)} />);
    expect(screen.getByTestId('session-banner-countdown')).toHaveTextContent('2:00');

    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(screen.getByTestId('session-banner-countdown')).toHaveTextContent('1:55');

    await act(async () => { await vi.advanceTimersByTimeAsync(120000); });
    expect(screen.getByTestId('session-banner-token-expired')).toBeInTheDocument();
  });

  it('does not warn about a stale expiry when the token was refreshed elsewhere', async () => {
    const fresh = expIn(55 * 60 * 1000);
    const onRecheckToken = vi.fn().mockResolvedValue(fresh);
    const { container, rerender } = render(
      <SessionStatusBanner tokenExp={expIn(2 * 60 * 1000)} onRecheckToken={onRecheckToken} />,
    );
    // Nothing is shown until the expiry is confirmed.
    expect(container).toBeEmptyDOMElement();
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(onRecheckToken).toHaveBeenCalled();
    expect(container).toBeEmptyDOMElement();

    // The host passes the fresh expiry down: still nothing to warn about.
    rerender(<SessionStatusBanner tokenExp={fresh} onRecheckToken={onRecheckToken} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('warns once the recheck confirms the expiry', async () => {
    const exp = expIn(2 * 60 * 1000);
    render(<SessionStatusBanner tokenExp={exp} onRecheckToken={vi.fn().mockResolvedValue(exp)} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(screen.getByTestId('session-banner-token-expiring')).toBeInTheDocument();
  });

  it('stays quiet about the token when the expiry cannot be confirmed', async () => {
    const { container } = render(
      <SessionStatusBanner tokenExp={expIn(-60 * 1000)} onRecheckToken={vi.fn().mockRejectedValue(new Error('down'))} />,
    );
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(container).toBeEmptyDOMElement();
  });

  it('says nothing about a token when there is none', () => {
    const { container } = render(<SessionStatusBanner />);
    expect(container).toBeEmptyDOMElement();
  });

  it('ignores one failed health check but reports two in a row, and recovers', async () => {
    vi.mocked(api.pingBackend).mockResolvedValue(false);
    render(<SessionStatusBanner healthIntervalMs={1000} />);

    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(screen.queryByTestId('session-banner-connection')).toBeNull();

    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(screen.getByTestId('session-banner-connection')).toBeInTheDocument();

    vi.mocked(api.pingBackend).mockResolvedValue(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(screen.queryByTestId('session-banner-connection')).toBeNull();
  });
});

describe('SessionStatusBanner in a hosted session', () => {
  const status = (seconds: number, reason = 'idle') => ({
    running: true, cull_enabled: true, cull_reason: reason, seconds_remaining: seconds, check_interval: 120,
  } as any);

  it('does not talk to the hub outside a hosted session', async () => {
    render(<SessionStatusBanner />);
    await act(async () => { await vi.advanceTimersByTimeAsync(10 * 60 * 1000); });
    expect(hub.reportHubActivity).not.toHaveBeenCalled();
    expect(hub.getHubSession).not.toHaveBeenCalled();
  });

  it('reports on load, then only when the user actually did something', async () => {
    vi.mocked(hub.reportHubActivity).mockResolvedValue(status(7200));
    vi.mocked(hub.getHubSession).mockResolvedValue(status(6900));
    render(<SessionStatusBanner hosted activityIntervalMs={60000} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(hub.reportHubActivity).toHaveBeenCalledTimes(1);

    // An unattended tab: the deadline is refreshed, but nothing is reported.
    await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
    expect(hub.reportHubActivity).toHaveBeenCalledTimes(1);
    expect(hub.getHubSession).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(window, { key: 'a' });
    await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
    expect(hub.reportHubActivity).toHaveBeenCalledTimes(2);
  });

  it('counts down to the shutdown and "Keep working" resets it', async () => {
    vi.mocked(hub.reportHubActivity).mockResolvedValueOnce(status(120));
    render(<SessionStatusBanner hosted />);
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(screen.getByTestId('session-banner-cull-countdown')).toHaveTextContent('2:00');

    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(screen.getByTestId('session-banner-cull-countdown')).toHaveTextContent('1:55');

    vi.mocked(hub.reportHubActivity).mockResolvedValueOnce(status(7200));
    await act(async () => { fireEvent.click(screen.getByTestId('session-banner-keep')); });
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(screen.queryByTestId('session-banner-cull')).toBeNull();
  });

  it('keeps the session when the user is active while the warning shows, without a click', async () => {
    vi.mocked(hub.reportHubActivity).mockResolvedValueOnce(status(120));
    render(<SessionStatusBanner hosted />);
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(screen.getByTestId('session-banner-cull')).toBeInTheDocument();

    vi.mocked(hub.reportHubActivity).mockResolvedValueOnce(status(7200));
    await act(async () => { await vi.advanceTimersByTimeAsync(16000); });
    fireEvent.pointerDown(window);
    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });

    expect(hub.reportHubActivity).toHaveBeenCalledTimes(2);
    expect(screen.queryByTestId('session-banner-cull')).toBeNull();
  });

  it('says the shutdown is imminent once the deadline has passed', async () => {
    vi.mocked(hub.reportHubActivity).mockResolvedValueOnce(status(-5));
    render(<SessionStatusBanner hosted />);
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(screen.getByTestId('session-banner-cull')).toHaveTextContent('about to be shut down');
  });

  it('shows no shutdown warning when culling is off or the hub cannot be reached', async () => {
    vi.mocked(hub.reportHubActivity).mockResolvedValueOnce({ running: true, cull_enabled: false } as any);
    const { container, unmount } = render(<SessionStatusBanner hosted />);
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(container).toBeEmptyDOMElement();
    unmount();

    vi.mocked(hub.reportHubActivity).mockResolvedValueOnce(null);
    const second = render(<SessionStatusBanner hosted />);
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(second.container).toBeEmptyDOMElement();
  });
});

