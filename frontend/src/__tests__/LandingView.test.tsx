import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import LandingView, { STARTER_PROMPTS, parseLeaseEnd } from '../components/LandingView';
import * as api from '../api/client';
import { confirmDialog } from '../components/AppDialogProvider';
import { ASSISTANT_DRAFT_EVENT, setActiveEpisode, takePendingDraft } from '../utils/assistantHandoff';
import type { SliceSummary } from '../types/fabric';

vi.mock('../api/client', () => ({
  listTemplates: vi.fn(),
  getSlice: vi.fn(),
  renewLease: vi.fn(),
  openFeedbackEpisode: vi.fn(),
  markFeedbackEpisodeAsked: vi.fn(),
}));

vi.mock('../components/AppDialogProvider', () => ({
  confirmDialog: vi.fn(),
}));

const HOUR = 3600_000;
const FAILED_ID = '0a1b2c3d-1111-4aaa-8bbb-000000000001';
const EXPIRING_ID = '0a1b2c3d-2222-4aaa-8bbb-000000000002';
const HEALTHY_ID = '0a1b2c3d-3333-4aaa-8bbb-000000000003';

function slicesFixture(): SliceSummary[] {
  return [
    { id: FAILED_ID, name: 'p4-lab', state: 'StableError', has_errors: true },
    { id: EXPIRING_ID, name: 'gpu-bench', state: 'StableOK', lease_end: new Date(Date.now() + 5 * HOUR).toISOString() },
    { id: HEALTHY_ID, name: 'long-study', state: 'StableOK', lease_end: new Date(Date.now() + 72 * HOUR).toISOString() },
  ];
}

const RUN: api.BackgroundRun = {
  run_id: 'run-1', weave_dir_name: 'Iperf_Mesh', weave_name: 'Iperf_Mesh', script: 'weave.sh',
  slice_name: 'mesh-1', status: 'running', started_at: new Date(Date.now() - 12 * 60_000).toISOString(),
  finished_at: null, exit_code: null,
};

const baseProps = {
  onNavigate: vi.fn(),
  onOpenSettings: vi.fn(),
  listLoaded: true,
  onLoadSlices: vi.fn(),
  onStartTour: vi.fn(),
};

describe('LandingView', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    takePendingDraft();
    setActiveEpisode(null);
    delete window.__LOOMAI_BASE_PATH;
    vi.mocked(api.listTemplates).mockResolvedValue([]);
    vi.mocked(api.getSlice).mockResolvedValue({
      id: FAILED_ID, name: 'p4-lab', state: 'StableError',
      error_messages: [{
        sliver: 'node1',
        message: 'Insufficient resources: no GPU available at the requested site',
        explanation: {
          category: 'insufficient_resources', cause: 'No free GPU of the requested model at that site.',
          action: 'Pick another site.', source: 'slice', matched: true,
        },
      }],
    } as unknown as Awaited<ReturnType<typeof api.getSlice>>);
    vi.mocked(api.openFeedbackEpisode).mockResolvedValue({ episode_id: 'ep1', slice_id: FAILED_ID, ai_turns: 0 });
  });

  it('on the hosted hub shows no token download/upload steps, even without a token', () => {
    window.__LOOMAI_BASE_PATH = '/user/someone';
    const onRelogin = vi.fn();
    render(<LandingView {...baseProps} hasToken tokenExpired onRelogin={onRelogin} />);
    expect(screen.queryByTestId('landing-token-setup')).not.toBeInTheDocument();
    expect(screen.queryByText(/Credential Manager/)).not.toBeInTheDocument();
    expect(screen.queryByText(/About FABRIC/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Built-in AI Tools/)).not.toBeInTheDocument();
    expect(screen.getByTestId('landing-connection')).toHaveTextContent(/Session expired/);
    fireEvent.click(screen.getByTestId('landing-relogin'));
    expect(onRelogin).toHaveBeenCalled();
  });

  it('on a local install without a token shows the getting-started token steps', () => {
    render(<LandingView {...baseProps} hosted={false} hasToken={false} />);
    const setup = screen.getByTestId('landing-token-setup');
    expect(within(setup).getByText('Getting started')).toBeInTheDocument();
    expect(within(setup).getByText('Credential Manager')).toBeInTheDocument();
  });

  it('hides the token steps once connected and shows the project with a switch action', () => {
    const onSwitchProject = vi.fn();
    render(<LandingView {...baseProps} hosted={false} hasToken projectName="Demo Project" onSwitchProject={onSwitchProject} />);
    expect(screen.queryByTestId('landing-token-setup')).not.toBeInTheDocument();
    expect(screen.getByTestId('landing-connection')).toHaveTextContent('Connected to FABRIC');
    expect(screen.getByTestId('landing-project')).toHaveTextContent('Demo Project');
    fireEvent.click(screen.getByTestId('landing-switch-project'));
    expect(onSwitchProject).toHaveBeenCalled();
  });

  it('lists failed, expiring and running items in Needs attention', async () => {
    const onViewRunLog = vi.fn();
    render(<LandingView {...baseProps} hasToken slices={slicesFixture()} activeRuns={[RUN]} onViewRunLog={onViewRunLog} />);
    const rows = screen.getAllByTestId('landing-att-row');
    expect(rows.map(r => r.getAttribute('data-kind'))).toEqual(['failed', 'expiring', 'running']);
    expect(rows[0]).toHaveTextContent('p4-lab');
    expect(rows[0]).toHaveTextContent('Failed');
    expect(await within(rows[0]).findByText('No free GPU of the requested model at that site.')).toBeInTheDocument();
    expect(rows[1]).toHaveTextContent('gpu-bench');
    expect(rows[1]).toHaveTextContent('lease ends in 5 h');
    expect(rows[2]).toHaveTextContent('Iperf_Mesh weave');
    expect(screen.queryByText('long-study', { selector: '.landing-att-title' })).not.toBeInTheDocument();
    fireEvent.click(within(rows[2]).getByRole('button', { name: 'View log' }));
    expect(onViewRunLog).toHaveBeenCalledWith('Iperf_Mesh', 'Iperf_Mesh');
  });

  it('"Explain this failure" hands an unsent draft for the failed slice to the assistant', async () => {
    const seen: string[] = [];
    const listener = (e: Event) => seen.push((e as CustomEvent).detail.text);
    window.addEventListener(ASSISTANT_DRAFT_EVENT, listener);
    render(<LandingView {...baseProps} hasToken slices={slicesFixture()} />);
    const row = screen.getAllByTestId('landing-att-row')[0];
    await within(row).findByText('No free GPU of the requested model at that site.');
    fireEvent.click(within(row).getByRole('button', { name: 'Explain this failure' }));
    await waitFor(() => expect(seen).toHaveLength(1));
    window.removeEventListener(ASSISTANT_DRAFT_EVENT, listener);
    expect(seen[0]).toContain('"p4-lab"');
    expect(seen[0]).toContain('Insufficient resources');
    expect(api.openFeedbackEpisode).toHaveBeenCalledWith(expect.objectContaining({ slice_id: FAILED_ID }));
    expect(takePendingDraft()?.sliceId).toBe(FAILED_ID);
  });

  it('"Renew 24 h" asks for confirmation before renewing', async () => {
    const onSlicesChanged = vi.fn();
    vi.mocked(confirmDialog).mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    vi.mocked(api.renewLease).mockResolvedValue({ warnings: [] } as unknown as Awaited<ReturnType<typeof api.renewLease>>);
    render(<LandingView {...baseProps} hasToken slices={slicesFixture()} onSlicesChanged={onSlicesChanged} />);
    const row = screen.getAllByTestId('landing-att-row')[1];
    fireEvent.click(within(row).getByRole('button', { name: 'Renew 24 h' }));
    await waitFor(() => expect(confirmDialog).toHaveBeenCalledTimes(1));
    expect(api.renewLease).not.toHaveBeenCalled();
    fireEvent.click(within(row).getByRole('button', { name: 'Renew 24 h' }));
    await waitFor(() => expect(api.renewLease).toHaveBeenCalledTimes(1));
    const [id, end] = vi.mocked(api.renewLease).mock.calls[0];
    expect(id).toBe(EXPIRING_ID);
    expect(Date.parse(end) - Date.now()).toBeGreaterThan(28 * HOUR);
    await waitFor(() => expect(onSlicesChanged).toHaveBeenCalled());
    expect(await within(row).findByText('Lease renewed.')).toBeInTheDocument();
  });

  it('shows the empty state when nothing needs attention', () => {
    render(<LandingView {...baseProps} hasToken slices={[slicesFixture()[2]]} activeRuns={[{ ...RUN, status: 'done' }]} />);
    expect(screen.getByTestId('landing-attention-empty')).toHaveTextContent('Nothing needs attention.');
    expect(screen.queryAllByTestId('landing-att-row')).toHaveLength(0);
  });

  it('caps Needs attention at five rows with a Show all toggle', () => {
    const many: SliceSummary[] = Array.from({ length: 7 }, (_, i) => ({
      id: `0a1b2c3d-4444-4aaa-8bbb-00000000001${i}`, name: `broken-${i}`, state: 'ModifyError',
    }));
    render(<LandingView {...baseProps} hasToken slices={many} />);
    expect(screen.getAllByTestId('landing-att-row')).toHaveLength(5);
    fireEvent.click(screen.getByRole('button', { name: 'Show all (7)' }));
    expect(screen.getAllByTestId('landing-att-row')).toHaveLength(7);
  });

  it('a starter card opens the assistant with its prompt as an unsent draft', () => {
    const seen: string[] = [];
    const listener = (e: Event) => seen.push((e as CustomEvent).detail.text);
    window.addEventListener(ASSISTANT_DRAFT_EVENT, listener);
    render(<LandingView {...baseProps} hasToken />);
    const cards = screen.getAllByTestId('landing-starter');
    expect(cards).toHaveLength(STARTER_PROMPTS.length);
    expect(cards.map(c => c.textContent)).toEqual(expect.arrayContaining([expect.stringContaining('Find a site with 2 free GPUs')]));
    fireEvent.click(cards[0]);
    window.removeEventListener(ASSISTANT_DRAFT_EVENT, listener);
    expect(seen).toEqual([STARTER_PROMPTS[0].prompt]);
    expect(takePendingDraft()).toEqual({ text: STARTER_PROMPTS[0].prompt });
  });

  it('still renders the consent card slot', () => {
    render(<LandingView {...baseProps} hasToken consentPrompt={<div data-testid="consent-card">Help Improve LoomAI</div>} />);
    expect(screen.getByTestId('consent-card')).toBeInTheDocument();
  });

  it('shows recent slices and opens one on click; lists weaves with running state', async () => {
    vi.mocked(api.listTemplates).mockResolvedValue([
      { name: 'Hello_FABRIC', dir_name: 'Hello_FABRIC', description: '', source_slice: '', created: '' },
      { name: 'Iperf_Mesh', dir_name: 'Iperf_Mesh', description: '', source_slice: '', created: '' },
    ]);
    const onOpenSlice = vi.fn();
    const onNewSlice = vi.fn();
    render(<LandingView {...baseProps} hasToken slices={slicesFixture()} activeRuns={[RUN]} onOpenSlice={onOpenSlice} onNewSlice={onNewSlice} />);
    const slicesCard = screen.getByTestId('landing-slices');
    fireEvent.click(within(slicesCard).getByText('gpu-bench'));
    expect(onOpenSlice).toHaveBeenCalledWith(EXPIRING_ID);
    fireEvent.click(within(slicesCard).getByRole('button', { name: 'New slice' }));
    expect(onNewSlice).toHaveBeenCalled();
    const weavesCard = screen.getByTestId('landing-weaves');
    const first = await within(weavesCard).findByText('Iperf_Mesh');
    expect(first.closest('button')).toHaveTextContent('Running');
    expect(within(weavesCard).getByText('Hello_FABRIC').closest('button')).toHaveTextContent('Installed');
  });

  it('loads the slice list when connected and not yet loaded', () => {
    const onLoadSlices = vi.fn();
    render(<LandingView {...baseProps} listLoaded={false} onLoadSlices={onLoadSlices} hasToken />);
    expect(onLoadSlices).toHaveBeenCalledTimes(1);
  });

  it('parses FABRIC lease timestamps', () => {
    expect(parseLeaseEnd('2026-11-12 15:00:00 +0000')).toBe(Date.parse('2026-11-12T15:00:00Z'));
    expect(isNaN(parseLeaseEnd(''))).toBe(true);
  });
});
