// Other project members' slices (fabric.show_project_slices) must never be
// confused with the user's own slice of the same name.
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import AllSliversView from '../components/AllSliversView';
import * as api from '../api/client';
import type { SliceData, SliceSummary } from '../types/fabric';
import { actionTargetSliceId, ownSlicesOf, ownSliceDataOrNull, readOnlyActionError, tableActionTargetId } from '../utils/projectSlices';

vi.mock('../api/client', () => ({
  getSlice: vi.fn(),
  removeNode: vi.fn(),
  removeNetwork: vi.fn(),
  removeFacilityPort: vi.fn(),
  removePortMirror: vi.fn(),
}));

const OWN_ID = '11111111-1111-4111-8111-111111111111';
const SHARED_ID = '22222222-2222-4222-8222-222222222222';

const slices: SliceSummary[] = [
  { id: OWN_ID, name: 'exp', state: 'StableOK', owned: true },
  { id: SHARED_ID, name: 'exp', state: 'StableOK', owned: false, read_only: true, owner_email: 'mate@example.org' },
];

function sliceWithNode(id: string, nodeName: string, extra: Partial<SliceData> = {}): SliceData {
  return {
    name: 'exp', id, state: 'StableOK', dirty: false, lease_start: '', lease_end: '',
    error_messages: [],
    nodes: [{
      name: nodeName, site: 'RENC', host: '', cores: 2, ram: 4, disk: 20,
      image: 'default_ubuntu_22', image_type: 'qcow2', management_ip: '10.0.0.1',
      reservation_state: 'Active', error_message: '', username: 'ubuntu',
      components: [], interfaces: [],
    }],
    networks: [], facility_ports: [], port_mirrors: [],
    graph: { nodes: [], edges: [] },
    ...extra,
  } as SliceData;
}

const teammateData = sliceWithNode(SHARED_ID, 'mate-node', { read_only: true, owner_email: 'mate@example.org' });
const ownData = sliceWithNode(OWN_ID, 'my-node');

describe('project slice helpers', () => {
  it('keeps only own slices for name-keyed views', () => {
    expect(ownSlicesOf(slices).map((s) => s.id)).toEqual([OWN_ID]);
  });

  it('never hands a project member slice to a name-keyed view', () => {
    expect(ownSliceDataOrNull(teammateData)).toBeNull();
    expect(ownSliceDataOrNull(ownData)).toBe(ownData);
    expect(ownSliceDataOrNull(null)).toBeNull();
  });

  it('blocks non-SSH actions only while a project member slice is selected', () => {
    expect(readOnlyActionError(slices, SHARED_ID, 'delete')).toMatch(/mate@example.org.*read-only/);
    expect(readOnlyActionError(slices, SHARED_ID, 'run-boot-config')).not.toBeNull();
    expect(readOnlyActionError(slices, SHARED_ID, 'terminal')).toBeNull();
    expect(readOnlyActionError(slices, SHARED_ID, 'open-client')).toBeNull();
    expect(readOnlyActionError(slices, OWN_ID, 'delete')).toBeNull();
    expect(readOnlyActionError(slices, '', 'delete')).toBeNull();
  });
});

describe('recipe target in the federated graph', () => {
  it('runs on the clicked member node\'s slice, not the selected one', () => {
    // Teammate's "exp" selected; the user right-clicks their own "exp" node
    // inside a federated graph.
    const target = actionTargetSliceId([{ name: 'my-node', slice_id: OWN_ID }], SHARED_ID);
    expect(target).toBe(OWN_ID);
    expect(readOnlyActionError(slices, target, 'apply-recipe')).toBeNull();
  });

  it('falls back to the selected slice, and refuses a project member\'s', () => {
    const target = actionTargetSliceId([{ name: 'mate-node' }], SHARED_ID);
    expect(target).toBe(SHARED_ID);
    expect(readOnlyActionError(slices, target, 'apply-recipe')).toMatch(/read-only/);
  });
});

describe('table view with a project member slice of the same name', () => {
  beforeEach(() => {
    vi.mocked(api.getSlice).mockReset();
    vi.mocked(api.getSlice).mockImplementation(async (id: string) => (id === SHARED_ID ? teammateData : ownData));
  });

  function renderTable(onContextAction = vi.fn(), onDeleteSlice = vi.fn()) {
    render(
      <AllSliversView
        slices={slices}
        dark={false}
        selectedSliceId={SHARED_ID}
        currentSliceData={teammateData}
        onSliceSelect={() => {}}
        onDeleteSlice={onDeleteSlice}
        onRefreshSlices={vi.fn()}
        onContextAction={onContextAction}
      />,
    );
    const rows = screen.getAllByTestId('fabric-slice-row');
    const own = rows.find((r) => r.getAttribute('data-slice-id') === OWN_ID)!;
    const mate = rows.find((r) => r.getAttribute('data-slice-id') === SHARED_ID)!;
    return { rows, own, mate };
  }

  it('lists both slices, with the owner shown for the teammate\'s', () => {
    const { rows, mate } = renderTable();
    expect(rows).toHaveLength(2);
    expect(mate.getAttribute('data-read-only')).toBe('true');
    expect(mate.textContent).toContain('mate@example.org');
  });

  it('expanding the user\'s own "exp" shows their nodes, not the teammate\'s', async () => {
    const { own } = renderTable();
    fireEvent.click(within(own).getByTestId('fabric-slice-expand'));
    await waitFor(() => expect(api.getSlice).toHaveBeenCalledWith(OWN_ID));
    expect(await screen.findByText('my-node')).toBeTruthy();
    expect(screen.queryByText('mate-node')).toBeNull();
  });

  it('expanding the teammate\'s "exp" reuses its loaded data by id', async () => {
    const { mate } = renderTable();
    fireEvent.click(within(mate).getByTestId('fabric-slice-expand'));
    expect(await screen.findByText('mate-node')).toBeTruthy();
    expect(screen.queryByText('my-node')).toBeNull();
    expect(api.getSlice).not.toHaveBeenCalled();
  });

  it('offers no delete or bulk selection on the teammate\'s row', () => {
    const { own, mate } = renderTable();
    expect(within(mate).queryByRole('checkbox')).toBeNull();
    expect(within(own).getByRole('checkbox')).toBeTruthy();
    fireEvent.contextMenu(mate);
    expect(screen.getByTestId('fabric-slice-menu-open')).toBeTruthy();
    expect(screen.queryByTestId('fabric-slice-menu-delete')).toBeNull();
  });

  it('deleting the user\'s own row targets its id', () => {
    const onContextAction = vi.fn();
    const { own } = renderTable(onContextAction);
    fireEvent.contextMenu(own);
    fireEvent.click(screen.getByTestId('fabric-slice-menu-delete'));
    expect(onContextAction).toHaveBeenCalledWith(expect.objectContaining({ type: 'delete-slice', sliceNames: [OWN_ID] }));
    // ...and the table guard lets it through although the teammate's is selected.
    expect(readOnlyActionError(slices, tableActionTargetId(slices, [OWN_ID], SHARED_ID), 'delete-slice')).toBeNull();
    expect(readOnlyActionError(slices, tableActionTargetId(slices, [SHARED_ID], OWN_ID), 'delete-slice')).toMatch(/read-only/);
  });
});
