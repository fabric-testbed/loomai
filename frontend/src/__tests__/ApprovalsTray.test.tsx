import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

vi.mock('../api/client', () => ({
  listApprovals: vi.fn(),
  approveAndRun: vi.fn(),
  approveApproval: vi.fn(),
  denyApproval: vi.fn(),
  getApproval: vi.fn(),
}));

import * as api from '../api/client';
import ApprovalsTray from '../components/ApprovalsTray';
import { APPROVAL_DECIDED_EVENT } from '../components/ToolStep';

const REST = {
  approval_id: 'apr-rest', state: 'pending', tool: 'POST /api/slices/{slice_name}/submit', surface: 'rest',
  arguments: { slice_name: 's1', _request: { body_sha256: 'sha256:abcdef0123456789abcdef' } },
  effects: ['S'], created: Date.now() / 1000 - 120, expires: Date.now() / 1000 + 300,
  conversation_id: 'harness-abc123',
  shown: { method: 'POST', path: '/api/slices/s1/submit' },
} as any;
const CHAT = { ...REST, approval_id: 'apr-chat', surface: 'chat', tool: 'submit_slice', shown: {},
  arguments: { slice_name: 's1' } } as any;

beforeEach(() => {
  vi.clearAllMocks();
});

describe('ApprovalsTray', () => {
  it('shows nothing when no call is waiting', async () => {
    vi.mocked(api.listApprovals).mockResolvedValue({ approvals: [] });
    const { container } = render(<ApprovalsTray />);
    await waitFor(() => expect(api.listApprovals).toHaveBeenCalledWith('pending'));
    expect(container.innerHTML).toBe('');
  });

  it('counts waiting calls and shows the exact REST request without its digest record', async () => {
    vi.mocked(api.listApprovals).mockResolvedValue({ approvals: [REST, CHAT] });
    render(<ApprovalsTray />);
    const badge = await screen.findByTestId('approvals-badge');
    expect(badge.textContent).toContain('2 waiting');
    fireEvent.click(badge);
    const panel = screen.getByTestId('approvals-panel');
    expect(panel.textContent).toContain('POST /api/slices/s1/submit');
    expect(panel.textContent).toContain('slice_name=s1');
    expect(panel.textContent).not.toContain('_request');
    expect(panel.textContent).toContain('body sha256:abcdef012345');
    expect(panel.textContent).toContain('reserves FABRIC resources');
    expect(panel.textContent).toContain('Coding agent');
    expect(panel.textContent).toContain('harness-abc123');
    expect(panel.textContent).toContain('2m ago');
  });

  it("approves a coding agent's call without running it, and a chat call by running it", async () => {
    vi.mocked(api.listApprovals).mockResolvedValue({ approvals: [REST, CHAT] });
    vi.mocked(api.approveApproval).mockResolvedValue({ ...REST, state: 'approved' });
    vi.mocked(api.approveAndRun).mockResolvedValue({ ...CHAT, state: 'approved', status: 'running' });
    const seen: string[] = [];
    window.addEventListener(APPROVAL_DECIDED_EVENT, e => seen.push((e as CustomEvent).detail));
    render(<ApprovalsTray />);
    fireEvent.click(await screen.findByTestId('approvals-badge'));
    const [restApprove, chatApprove] = screen.getAllByTestId('approvals-approve');
    expect(chatApprove.textContent).toBe('Approve and run');
    fireEvent.click(restApprove);
    await waitFor(() => expect(api.approveApproval).toHaveBeenCalledWith('apr-rest'));
    fireEvent.click(chatApprove);
    await waitFor(() => expect(api.approveAndRun).toHaveBeenCalledWith('apr-chat'));
    expect(api.approveAndRun).not.toHaveBeenCalledWith('apr-rest');
    await waitFor(() => expect(seen).toEqual(['apr-rest', 'apr-chat']));
  });

  it('denies one call', async () => {
    vi.mocked(api.listApprovals).mockResolvedValueOnce({ approvals: [REST] }).mockResolvedValue({ approvals: [] });
    vi.mocked(api.denyApproval).mockResolvedValue({ ...REST, state: 'denied' });
    render(<ApprovalsTray />);
    fireEvent.click(await screen.findByTestId('approvals-badge'));
    fireEvent.click(screen.getByTestId('approvals-deny'));
    await waitFor(() => expect(api.denyApproval).toHaveBeenCalledWith('apr-rest'));
    await waitFor(() => expect(screen.queryByTestId('approvals-badge')).toBeNull());
  });

  it('says so when the approval was already decided', async () => {
    vi.mocked(api.listApprovals).mockResolvedValue({ approvals: [REST] });
    vi.mocked(api.approveApproval).mockRejectedValue(Object.assign(new Error('conflict'), { status: 409 }));
    render(<ApprovalsTray />);
    fireEvent.click(await screen.findByTestId('approvals-badge'));
    fireEvent.click(screen.getByTestId('approvals-approve'));
    expect((await screen.findByRole('alert')).textContent).toContain('already decided');
  });
});
