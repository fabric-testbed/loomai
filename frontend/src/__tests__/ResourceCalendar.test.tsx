import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import ResourceCalendar from '../components/ResourceCalendar';
import * as api from '../api/client';
import type { CalendarData, CalendarHostSlot } from '../types/fabric';

vi.mock('../api/client', () => ({
  getScheduleCalendar: vi.fn(),
  listReservations: vi.fn(),
  findNextAvailable: vi.fn(),
  getAlternatives: vi.fn(),
  createReservation: vi.fn(),
  deleteReservation: vi.fn(),
  checkSliceAvailability: vi.fn(),
  submitSlice: vi.fn(),
}));

vi.mock('../components/AppDialogProvider', () => ({
  confirmDialog: vi.fn().mockResolvedValue(true),
}));

function host(name: string, coresFree: number, a40Free: number): CalendarHostSlot {
  return {
    name, cores_available: coresFree, cores_capacity: 64,
    ram_available: 100, ram_capacity: 256, disk_available: 500, disk_capacity: 1000,
    components: { 'GPU-A40': { available: a40Free, capacity: 2 } },
  } as CalendarHostSlot;
}

const calendar: CalendarData = {
  interval: 'day', query_start: '', query_end: '', total: 2,
  data: [
    {
      start: '2026-11-20T12:00:00Z', end: '2026-11-21T12:00:00Z',
      sites: [{ name: 'TACC' } as any],
      hosts: [host('tacc-w1.fabric-testbed.net', 10, 1), host('tacc-w3.fabric-testbed.net', 30, 2)],
    },
    {
      start: '2026-11-21T12:00:00Z', end: '2026-11-22T12:00:00Z',
      sites: [{ name: 'TACC' } as any],
      hosts: [host('tacc-w1.fabric-testbed.net', 64, 0), host('tacc-w3.fabric-testbed.net', 64, 0)],
    },
  ],
};

beforeEach(() => {
  vi.mocked(api.getScheduleCalendar).mockResolvedValue(calendar);
  vi.mocked(api.listReservations).mockResolvedValue([]);
});

function summaryRow(resource: string) {
  return screen.getAllByTestId('rc-summary-row').find((r) => r.getAttribute('data-resource') === resource)!;
}

describe('ResourceCalendar availability', () => {
  it('summarizes per host for the first period: free, most on one host, where', async () => {
    render(<ResourceCalendar sites={[]} />);
    await screen.findByTestId('rc-summary');
    const a40 = summaryRow('GPU-A40');
    expect(a40.textContent).toContain('GPU A40');
    expect(a40.textContent).toContain('3 / 4');
    expect(within(a40).getByText('tacc-w3 2, tacc-w1 1')).toBeTruthy();
    const cores = summaryRow('cores');
    expect(cores.textContent).toContain('40 / 128');
  });

  it('clicking a date shows that period', async () => {
    render(<ResourceCalendar sites={[]} />);
    await screen.findByTestId('rc-summary');
    fireEvent.click(screen.getAllByTestId('rc-slot-label')[1]);
    expect(within(summaryRow('GPU-A40')).getByText('none free')).toBeTruthy();
    expect(screen.getByTestId('rc-summary-toggle').textContent).toMatch(/Nov 21/);
  });

  it('clicking a resource row shows it in the grid, with free counts in the cells', async () => {
    const { container } = render(<ResourceCalendar sites={[]} />);
    await screen.findByTestId('rc-summary');
    fireEvent.click(summaryRow('GPU-A40'));
    expect(screen.getByText(/Numbers: GPU A40 free/)).toBeTruthy();
    // Host mode: one cell per host per day, labelled with the free count.
    const counts = Array.from(container.querySelectorAll('.rc-cell-count')).map((c) => c.textContent);
    expect(counts).toEqual(['1', '0', '2', '0']);
  });
});

describe('Find a host for a VM', () => {
  async function openFinder() {
    const view = render(<ResourceCalendar sites={[]} />);
    await screen.findByTestId('rc-summary');
    fireEvent.click(screen.getByTestId('rc-finder-toggle'));
    return view;
  }

  it('answers per host: now and the earliest start', async () => {
    await openFinder();
    fireEvent.change(screen.getByTestId('rc-finder-cores'), { target: { value: '20' } });
    expect(screen.getByTestId('rc-fit-now').textContent).toContain('Fits on 1 host: tacc-w3');
    expect(screen.getByTestId('rc-fit-earliest').textContent).toContain('Now, for 24 h, on tacc-w3');
  });

  it('says when nothing fits now and when it will', async () => {
    await openFinder();
    // 40 cores: no host has that on day 1 (most is 30), both do on day 2.
    fireEvent.change(screen.getByTestId('rc-finder-cores'), { target: { value: '40' } });
    expect(screen.getByTestId('rc-fit-now').textContent).toContain('No host has all of this free now');
    expect(screen.getByTestId('rc-fit-earliest').textContent).toMatch(/Nov 21, for 24 h, on tacc-w1, tacc-w3/);
  });

  it('outlines the hosts that fit in the grid', async () => {
    const { container } = await openFinder();
    fireEvent.change(screen.getByTestId('rc-finder-cores'), { target: { value: '20' } });
    fireEvent.click(screen.getByTestId('rc-fit-show'));
    // Host view, two hosts x two days: tacc-w1 fits on day 2 only, tacc-w3 on both.
    const fit = Array.from(container.querySelectorAll('.rc-heatmap-cell')).map((c) => c.classList.contains('rc-cell-fit'));
    expect(fit).toEqual([false, true, true, true]);
  });
});

describe('Reserve a future start', () => {
  const drafts = [
    { id: 'draft-1', name: 'gpu-exp', state: 'Draft' },
    { id: 'draft-2', name: 'other-exp', state: 'Draft' },
    { id: 'live-1', name: 'running', state: 'StableOK' },
  ] as any;
  const later = new Date(Date.now() + 3 * 86400000).toISOString();

  beforeEach(() => {
    vi.mocked(api.checkSliceAvailability).mockReset();
    vi.mocked(api.submitSlice).mockReset();
  });

  async function openReserve(onSlicesChanged = vi.fn()) {
    render(<ResourceCalendar sites={[]} slices={drafts} onSlicesChanged={onSlicesChanged} />);
    await screen.findByTestId('rc-summary');
    fireEvent.click(screen.getByTestId('rc-reserve-toggle'));
    return onSlicesChanged;
  }

  it('offers only drafts, finds windows for the whole draft, and reserves one', async () => {
    vi.mocked(api.checkSliceAvailability).mockResolvedValue({
      feasible_now: false, next_slot: { start: later }, slots: [{ start: later }],
      node_requirements: [], message: '',
    });
    vi.mocked(api.submitSlice).mockResolvedValue({ state: 'Configuring', error_messages: [] } as any);
    const onSlicesChanged = await openReserve();

    const select = screen.getByTestId('rc-reserve-draft') as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.value)).toEqual(['', 'draft-1', 'draft-2']);
    fireEvent.change(select, { target: { value: 'draft-1' } });
    fireEvent.change(screen.getByTestId('rc-reserve-hours'), { target: { value: '48' } });
    fireEvent.click(screen.getByTestId('rc-reserve-find'));

    await screen.findByTestId('rc-window');
    expect(api.checkSliceAvailability).toHaveBeenCalledWith('draft-1', { duration_hours: 48, days: 14, max_results: 5 });
    fireEvent.click(screen.getByTestId('rc-window-reserve'));

    await waitFor(() => expect(api.submitSlice).toHaveBeenCalledWith('draft-1', { lease_start: later, lease_hours: 48 }));
    expect((await screen.findByTestId('rc-reserve-message')).textContent).toContain('Reserved. "gpu-exp" starts');
    expect(onSlicesChanged).toHaveBeenCalled();
  });

  it('explains when the draft does not fit', async () => {
    vi.mocked(api.checkSliceAvailability).mockResolvedValue({
      feasible_now: false, next_slot: null, slots: [], node_requirements: [], message: '',
    });
    await openReserve();
    fireEvent.change(screen.getByTestId('rc-reserve-draft'), { target: { value: 'draft-1' } });
    fireEvent.click(screen.getByTestId('rc-reserve-find'));
    expect((await screen.findByTestId('rc-reserve-none')).textContent).toContain('does not fit for 24 hours in the next 14 days');
    expect(api.submitSlice).not.toHaveBeenCalled();
  });

  it('does not offer to reserve a window that starts now', async () => {
    vi.mocked(api.checkSliceAvailability).mockResolvedValue({
      feasible_now: true, next_slot: { start: new Date().toISOString() },
      slots: [{ start: new Date().toISOString() }], node_requirements: [], message: '',
    });
    await openReserve();
    fireEvent.change(screen.getByTestId('rc-reserve-draft'), { target: { value: 'draft-1' } });
    fireEvent.click(screen.getByTestId('rc-reserve-find'));
    expect((await screen.findByTestId('rc-window')).textContent).toContain('Fits now: submit it from the toolbar');
    expect(screen.queryByTestId('rc-window-reserve')).toBeNull();
  });
});

describe('Reserve a future start: stale and failed results', () => {
  const drafts = [
    { id: 'draft-1', name: 'gpu-exp', state: 'Draft' },
    { id: 'draft-2', name: 'other-exp', state: 'Draft' },
  ] as any;
  const later = new Date(Date.now() + 3 * 86400000).toISOString();
  const found = { feasible_now: false, next_slot: { start: later }, slots: [{ start: later }], node_requirements: [], message: '' };

  beforeEach(() => {
    vi.mocked(api.checkSliceAvailability).mockReset();
    vi.mocked(api.submitSlice).mockReset();
  });

  async function openReserve() {
    render(<ResourceCalendar sites={[]} slices={drafts} />);
    await screen.findByTestId('rc-summary');
    fireEvent.click(screen.getByTestId('rc-reserve-toggle'));
  }

  it('drops a search result that arrives after the draft changed', async () => {
    let resolve: (v: any) => void = () => {};
    vi.mocked(api.checkSliceAvailability).mockReturnValue(new Promise((r) => { resolve = r; }));
    await openReserve();
    fireEvent.change(screen.getByTestId('rc-reserve-draft'), { target: { value: 'draft-1' } });
    fireEvent.click(screen.getByTestId('rc-reserve-find'));
    // Switch to another draft while draft-1's search is still running.
    fireEvent.change(screen.getByTestId('rc-reserve-draft'), { target: { value: 'draft-2' } });
    resolve(found);
    await waitFor(() => expect(api.checkSliceAvailability).toHaveBeenCalledTimes(1));
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByTestId('rc-window')).toBeNull();
    expect(screen.queryByTestId('rc-window-reserve')).toBeNull();
  });

  it('drops results when the duration changes after the search', async () => {
    vi.mocked(api.checkSliceAvailability).mockResolvedValue(found);
    await openReserve();
    fireEvent.change(screen.getByTestId('rc-reserve-draft'), { target: { value: 'draft-1' } });
    fireEvent.click(screen.getByTestId('rc-reserve-find'));
    await screen.findByTestId('rc-window');
    fireEvent.change(screen.getByTestId('rc-reserve-hours'), { target: { value: '72' } });
    expect(screen.queryByTestId('rc-window')).toBeNull();
  });

  it('reports a failed slice instead of "Reserved"', async () => {
    vi.mocked(api.checkSliceAvailability).mockResolvedValue(found);
    vi.mocked(api.submitSlice).mockResolvedValue({
      state: 'StableError',
      error_messages: [{ sliver: 'node1', message: 'Insufficient resources: GPU_A40' }],
    } as any);
    await openReserve();
    fireEvent.change(screen.getByTestId('rc-reserve-draft'), { target: { value: 'draft-1' } });
    fireEvent.click(screen.getByTestId('rc-reserve-find'));
    fireEvent.click(await screen.findByTestId('rc-window-reserve'));
    const msg = await screen.findByTestId('rc-reserve-message');
    expect(msg.textContent).toContain('FABRIC did not reserve "gpu-exp": Insufficient resources: GPU_A40');
    expect(msg.className).toContain('error');
    expect(msg.textContent).not.toContain('Reserved.');
  });
});
