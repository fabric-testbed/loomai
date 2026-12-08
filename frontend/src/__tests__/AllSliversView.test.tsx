import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import AllSliversView from '../components/AllSliversView';
import * as api from '../api/client';
import type { SliceData } from '../types/fabric';

vi.mock('../api/client', () => ({
  getSlice: vi.fn(),
  removeNode: vi.fn(),
  removeNetwork: vi.fn(),
  removeFacilityPort: vi.fn(),
  removePortMirror: vi.fn(),
  getSettings: vi.fn(),
  setShowProjectSlices: vi.fn(),
}));

const sliceData: SliceData = {
  name: 'fabric-member',
  id: 'slice-1',
  state: 'Draft',
  dirty: false,
  lease_start: '',
  lease_end: '',
  error_messages: [],
  nodes: [
    {
      name: 'node1',
      site: 'RENC',
      host: '',
      cores: 2,
      ram: 4,
      disk: 20,
      image: 'default_ubuntu_22',
      image_type: 'qcow2',
      management_ip: '',
      reservation_state: '',
      error_message: '',
      username: '',
      components: [],
      interfaces: [],
    },
  ],
  networks: [
    {
      name: 'net1',
      type: 'L2Bridge',
      layer: 'L2',
      subnet: '',
      gateway: '',
      interfaces: [],
    },
  ],
  facility_ports: [
    {
      name: 'fp1',
      site: 'RENC',
      vlan: '3300',
      bandwidth: '100',
      interfaces: [],
    },
  ],
  port_mirrors: [
    {
      name: 'mirror1',
      mirror_interface_name: 'node1-nic0',
      receive_interface_name: 'node1-nic1',
      mirror_direction: 'both',
    },
  ],
  graph: { nodes: [], edges: [] },
};

function renderView(onContextAction = vi.fn(), slices: any[] = [{ id: 'slice-1', name: 'fabric-member', state: 'Draft' }]) {
  const onRefreshSlices = vi.fn();
  return {
    onContextAction,
    onRefreshSlices,
    ...render(
      <AllSliversView
        slices={slices}
        dark={false}
        selectedSliceId=""
        onSliceSelect={() => {}}
        onDeleteSlice={vi.fn()}
        onRefreshSlices={onRefreshSlices}
        onContextAction={onContextAction}
      />,
    ),
  };
}

describe('AllSliversView resource context menu', () => {
  beforeEach(() => {
    vi.mocked(api.getSlice).mockResolvedValue(sliceData);
    vi.mocked(api.getSettings).mockResolvedValue({ fabric: { show_project_slices: false } } as any);
  });

  it('right-click delete sends the resource slice name for network, facility port, and port mirror rows', async () => {
    const { onContextAction } = renderView();

    fireEvent.click(screen.getByTestId('fabric-slice-expand'));
    await waitFor(() => expect(api.getSlice).toHaveBeenCalledWith('slice-1'));
    await screen.findAllByTestId('fabric-resource-row');

    for (const [resourceName, elementType] of [
      ['net1', 'network'],
      ['fp1', 'facility-port'],
      ['mirror1', 'port-mirror'],
    ] as const) {
      const row = screen.getByText(resourceName).closest('tr');
      expect(row).toBeTruthy();
      fireEvent.contextMenu(row!);
      fireEvent.click(within(screen.getByText(resourceName).ownerDocument.body).getByText('🗑 Delete'));
      expect(onContextAction).toHaveBeenLastCalledWith({
        type: 'delete',
        elements: [expect.objectContaining({
          element_type: elementType,
          name: resourceName,
          slice_name: 'fabric-member',
        })],
      });
    }
  });
});

describe('AllSliversView project members toggle', () => {
  afterEach(() => vi.clearAllMocks());

  it('reflects the saved setting, saves only that key, and reloads the list', async () => {
    vi.mocked(api.getSettings).mockResolvedValue({ fabric: { show_project_slices: false } } as any);
    vi.mocked(api.setShowProjectSlices).mockResolvedValue({ fabric: { show_project_slices: true } } as any);
    const { onRefreshSlices } = renderView();

    const toggle = screen.getByTestId('show-project-slices') as HTMLInputElement;
    // Unknown until settings load: never show a guessed value as editable.
    expect(toggle).toBeDisabled();
    await waitFor(() => expect(toggle).not.toBeDisabled());
    expect(toggle.checked).toBe(false);

    fireEvent.click(toggle);

    await waitFor(() => expect(api.setShowProjectSlices).toHaveBeenCalledWith(true));
    await waitFor(() => expect(toggle.checked).toBe(true));
    expect(onRefreshSlices).toHaveBeenCalled();
  });

  it('keeps the old value and flags the failure when the save is refused', async () => {
    vi.mocked(api.getSettings).mockResolvedValue({ fabric: { show_project_slices: true } } as any);
    vi.mocked(api.setShowProjectSlices).mockRejectedValue(new Error('settings are read-only'));
    const { onRefreshSlices } = renderView();

    const toggle = screen.getByTestId('show-project-slices') as HTMLInputElement;
    await waitFor(() => expect(toggle.checked).toBe(true));

    fireEvent.click(toggle);

    expect(await screen.findByTestId('show-project-slices-error')).toBeInTheDocument();
    expect(toggle.checked).toBe(true);
    expect(onRefreshSlices).not.toHaveBeenCalled();
  });

  it('shows the persisted value when a save fails after it was written', async () => {
    // First read: off. The save errors, but the re-read shows it was stored.
    vi.mocked(api.getSettings)
      .mockResolvedValueOnce({ fabric: { show_project_slices: false } } as any)
      .mockResolvedValue({ fabric: { show_project_slices: true } } as any);
    vi.mocked(api.setShowProjectSlices).mockRejectedValue(new Error('SETTINGS_APPLY_FAILED'));
    const { onRefreshSlices } = renderView();

    const toggle = screen.getByTestId('show-project-slices') as HTMLInputElement;
    await waitFor(() => expect(toggle).not.toBeDisabled());
    fireEvent.click(toggle);

    expect(await screen.findByTestId('show-project-slices-error')).toBeInTheDocument();
    await waitFor(() => expect(toggle.checked).toBe(true));
    expect(onRefreshSlices).toHaveBeenCalled();
  });

  it('disables the toggle when the saved value cannot be determined', async () => {
    vi.mocked(api.getSettings)
      .mockResolvedValueOnce({ fabric: { show_project_slices: false } } as any)
      .mockRejectedValue(new Error('backend unreachable'));
    vi.mocked(api.setShowProjectSlices).mockRejectedValue(new Error('backend unreachable'));
    renderView();

    const toggle = screen.getByTestId('show-project-slices') as HTMLInputElement;
    await waitFor(() => expect(toggle).not.toBeDisabled());
    fireEvent.click(toggle);

    expect(await screen.findByTestId('show-project-slices-error')).toBeInTheDocument();
    await waitFor(() => expect(toggle).toBeDisabled());
  });

  it('is available when the user has no slices at all', async () => {
    vi.mocked(api.getSettings).mockResolvedValue({ fabric: { show_project_slices: false } } as any);
    vi.mocked(api.setShowProjectSlices).mockResolvedValue({ fabric: { show_project_slices: true } } as any);
    const { onRefreshSlices } = renderView(vi.fn(), []);

    expect(screen.getByText(/No slices available/)).toBeInTheDocument();
    const toggle = screen.getByTestId('show-project-slices') as HTMLInputElement;
    await waitFor(() => expect(toggle).not.toBeDisabled());

    fireEvent.click(toggle);

    await waitFor(() => expect(api.setShowProjectSlices).toHaveBeenCalledWith(true));
    await waitFor(() => expect(onRefreshSlices).toHaveBeenCalled());
  });
});
