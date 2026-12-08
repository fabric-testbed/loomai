import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import PublicIpModal from '../components/PublicIpModal';
import SshKeyModal from '../components/SshKeyModal';
import * as api from '../api/client';

vi.mock('../api/client', () => ({
  getSlice: vi.fn(),
  refreshSlice: vi.fn(),
  requestPublicIps: vi.fn(),
  configurePublicIps: vi.fn(),
  listSliverKeys: vi.fn(),
  updateSliceSshKeys: vi.fn(),
}));

function slice(state: string, publicIps: string[] = [], type = 'FABNetv4Ext'): any {
  return {
    id: 'slice-1',
    name: 'my-slice',
    state,
    nodes: [],
    networks: [{
      name: 'ext1',
      type,
      layer: 'L3',
      subnet: '23.134.233.64/28',
      gateway: '23.134.233.65',
      public_ips: publicIps,
      interfaces: [{ name: 'node1-nic1-p1', node_name: 'node1', network_name: 'ext1', ip_addr: '' }],
    }],
  };
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.useRealTimers();
});

describe('PublicIpModal', () => {
  it('requests a count of public IPs and reports the request as pending, not granted', async () => {
    vi.mocked(api.getSlice).mockResolvedValue(slice('StableOK'));
    vi.mocked(api.requestPublicIps).mockResolvedValue({
      status: 'submitted', network: 'ext1', family: 'ipv4', requested: ['23.134.233.66'],
    });
    const onSliceChanged = vi.fn();
    render(<PublicIpModal sliceId="slice-1" networkName="ext1" onClose={vi.fn()} onSliceChanged={onSliceChanged} />);

    await screen.findByTestId('public-ip-request');
    expect(screen.getByTestId('public-ip-granted')).toHaveTextContent('none yet');
    // Nothing is granted yet, so there is nothing to configure.
    expect(screen.getByTestId('public-ip-configure')).toBeDisabled();

    fireEvent.change(screen.getByTestId('public-ip-count'), { target: { value: '2' } });
    fireEvent.click(screen.getByTestId('public-ip-request'));

    await waitFor(() => expect(api.requestPublicIps).toHaveBeenCalledWith('slice-1', 'ext1', { count: 2 }));
    expect(await screen.findByTestId('public-ip-waiting')).toHaveTextContent('23.134.233.66');
    expect(screen.getByTestId('public-ip-granted')).toHaveTextContent('waiting for FABRIC');
    expect(screen.getByTestId('public-ip-configure')).toBeDisabled();
    expect(onSliceChanged).toHaveBeenCalledWith(expect.objectContaining({ state: 'Configuring' }));
  });

  it('sends explicit addresses split on commas and spaces', async () => {
    vi.mocked(api.getSlice).mockResolvedValue(slice('StableOK'));
    vi.mocked(api.requestPublicIps).mockResolvedValue({
      status: 'submitted', network: 'ext1', family: 'ipv4', requested: ['23.134.233.66', '23.134.233.67'],
    });
    render(<PublicIpModal sliceId="slice-1" networkName="ext1" onClose={vi.fn()} />);

    await screen.findByTestId('public-ip-request');
    fireEvent.click(screen.getByLabelText('Specific addresses'));
    fireEvent.change(screen.getByTestId('public-ip-addresses'), { target: { value: '23.134.233.66, 23.134.233.67' } });
    fireEvent.click(screen.getByTestId('public-ip-request'));

    await waitFor(() => expect(api.requestPublicIps).toHaveBeenCalledWith(
      'slice-1', 'ext1', { addresses: ['23.134.233.66', '23.134.233.67'] },
    ));
  });

  it('shows granted IPs and configures them with the listed routes', async () => {
    vi.mocked(api.getSlice).mockResolvedValue(slice('StableOK', ['23.134.233.66']));
    vi.mocked(api.configurePublicIps).mockResolvedValue({
      status: 'partial', network: 'ext1', family: 'ipv4', subnet: '23.134.233.64/28', gateway: '23.134.233.65',
      public_ips: ['23.134.233.66'],
      assignments: [{ node: 'node1', interface: 'node1-nic1-p1', device: 'eth1', ip: '23.134.233.66', prefixlen: 28, ok: true, error: '' }],
      routes: [{ node: 'node1', interface: 'node1-nic1-p1', destination: 'default', ok: false, error: 'already has a default route' }],
      skipped: [],
    });
    render(<PublicIpModal sliceId="slice-1" networkName="ext1" onClose={vi.fn()} />);

    expect(await screen.findByTestId('public-ip-granted')).toHaveTextContent('23.134.233.66');
    fireEvent.change(screen.getByTestId('public-ip-routes'), { target: { value: '8.8.8.0/24 default' } });
    fireEvent.click(screen.getByTestId('public-ip-configure'));

    await waitFor(() => expect(api.configurePublicIps).toHaveBeenCalledWith('slice-1', 'ext1', ['8.8.8.0/24', 'default']));
    const result = await screen.findByTestId('public-ip-configure-result');
    expect(result).toHaveTextContent('node1: 23.134.233.66/28 on eth1');
    expect(result).toHaveTextContent('already has a default route');
  });

  it('blocks requests while the slice is not StableOK', async () => {
    vi.mocked(api.getSlice).mockResolvedValue(slice('StableError'));
    render(<PublicIpModal sliceId="slice-1" networkName="ext1" onClose={vi.fn()} />);

    expect(await screen.findByTestId('public-ip-request')).toBeDisabled();
    expect(screen.getByText(/The slice is StableError/)).toBeInTheDocument();
  });

  it('surfaces a backend refusal', async () => {
    vi.mocked(api.getSlice).mockResolvedValue(slice('StableOK'));
    vi.mocked(api.requestPublicIps).mockRejectedValue(new Error('has topology edits that are not submitted'));
    render(<PublicIpModal sliceId="slice-1" networkName="ext1" onClose={vi.fn()} />);

    fireEvent.click(await screen.findByTestId('public-ip-request'));

    expect(await screen.findByTestId('public-ip-request-error')).toHaveTextContent('not submitted');
  });

  it('explains that a non-Ext network cannot have public IPs', async () => {
    vi.mocked(api.getSlice).mockResolvedValue(slice('StableOK', [], 'FABNetv4'));
    render(<PublicIpModal sliceId="slice-1" networkName="ext1" onClose={vi.fn()} />);

    expect(await screen.findByText(/only available on FABNetv4Ext and FABNetv6Ext/)).toBeInTheDocument();
    expect(screen.queryByTestId('public-ip-request')).toBeNull();
  });
});

describe('SshKeyModal', () => {
  it('looks up a collaborator key by email and adds it to every VM', async () => {
    vi.mocked(api.listSliverKeys).mockResolvedValue({
      keys: [{ name: 'laptop', type: 'ecdsa-sha2-nistp256', fingerprint: 'MD5:aa', description: '', expires_on: '' }],
    });
    vi.mocked(api.updateSliceSshKeys).mockResolvedValue({
      status: 'ok', operation: 'add', results: [{ node: 'node1', ok: true, error: '' }],
    });
    render(<SshKeyModal sliceId="slice-1" sliceName="my-slice" nodeNames={[]} onClose={vi.fn()} />);

    expect(screen.getByTestId('ssh-key-target')).toHaveTextContent('every VM in my-slice');
    expect(screen.getByTestId('ssh-key-add')).toBeDisabled();

    fireEvent.change(screen.getByTestId('ssh-key-email'), { target: { value: 'peer@example.org' } });
    fireEvent.click(screen.getByTestId('ssh-key-lookup'));
    await screen.findByTestId('ssh-key-name');
    expect(api.listSliverKeys).toHaveBeenCalledWith('peer@example.org');

    fireEvent.click(screen.getByTestId('ssh-key-add'));

    await waitFor(() => expect(api.updateSliceSshKeys).toHaveBeenCalledWith('slice-1', {
      nodes: [], sliver_key_name: 'laptop', email: 'peer@example.org', remove: false,
    }));
    expect(await screen.findByTestId('ssh-key-result')).toHaveTextContent('Key added to 1 VM');
  });

  it('removes a pasted key from one VM and lists per-VM failures', async () => {
    vi.mocked(api.updateSliceSshKeys).mockResolvedValue({
      status: 'error', operation: 'remove', results: [{ node: 'node1', ok: false, error: 'POA failed' }],
    });
    render(<SshKeyModal sliceId="slice-1" sliceName="my-slice" nodeNames={['node1']} onClose={vi.fn()} />);

    expect(screen.getByTestId('ssh-key-target')).toHaveTextContent('VM node1');
    fireEvent.click(screen.getByLabelText('Paste a public key'));
    fireEvent.change(screen.getByTestId('ssh-key-public'), { target: { value: ' ssh-ed25519 AAAAC3Nz me@host ' } });
    fireEvent.click(screen.getByTestId('ssh-key-remove'));

    await waitFor(() => expect(api.updateSliceSshKeys).toHaveBeenCalledWith('slice-1', {
      nodes: ['node1'], public_key: 'ssh-ed25519 AAAAC3Nz me@host', remove: true,
    }));
    expect(await screen.findByTestId('ssh-key-result')).toHaveTextContent('Key remove failed');
    expect(screen.getByText(/POA failed/)).toBeInTheDocument();
  });

  it('says so when the user has no sliver keys in the portal', async () => {
    vi.mocked(api.listSliverKeys).mockResolvedValue({ keys: [] });
    render(<SshKeyModal sliceId="slice-1" sliceName="my-slice" nodeNames={[]} onClose={vi.fn()} />);

    fireEvent.change(screen.getByTestId('ssh-key-email'), { target: { value: 'peer@example.org' } });
    fireEvent.click(screen.getByTestId('ssh-key-lookup'));

    expect(await screen.findByTestId('ssh-key-no-keys')).toHaveTextContent('peer@example.org');
    expect(screen.getByTestId('ssh-key-add')).toBeDisabled();
  });
});
