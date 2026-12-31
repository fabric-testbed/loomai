import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { vi } from 'vitest';

vi.mock('../api/client', () => ({
  approveAndRun: vi.fn(),
  denyApproval: vi.fn(),
  getApproval: vi.fn(),
}));

import * as api from '../api/client';
import { APPROVAL_DECIDED_EVENT, ApprovalButtons, StatusChip, pendingApproval, stepState } from '../components/ToolStep';
import type { StepCall } from '../components/ToolStep';

const waiting: StepCall = {
  name: 'delete_slice',
  arguments: { slice_name: 'exp1' },
  status: 'waiting',
  result: JSON.stringify({
    approval_required: true, approval_id: 'apr-1', tool: 'delete_slice',
    effects: ['W2'], resource_id: 'slice_name="exp1"', expires: 0, message: 'Not run yet',
  }),
};

describe('a call waiting for approval', () => {
  const pending = { approval_id: 'apr-1', state: 'pending' as const, tool: 'delete_slice' };
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getApproval).mockResolvedValue(pending);   // checked once when the card is shown
  });

  it('shows as waiting for you, with the approval it carries', () => {
    expect(stepState(waiting, false)).toBe('waiting');
    render(<StatusChip state="waiting" call={waiting} />);
    expect(screen.getByTestId('ai-step-status')).toHaveTextContent('Waiting for you');
    expect(pendingApproval(waiting)?.id).toBe('apr-1');
    expect(pendingApproval({ ...waiting, status: 'ok' })).toBeNull();
  });

  it('Approve runs the approved call and reports its result', async () => {
    vi.mocked(api.approveAndRun).mockResolvedValue({
      approval_id: 'apr-1', state: 'consumed', tool: 'delete_slice', result: '{"ok": true}', result_status: 'ok',
    });
    const onDone = vi.fn();
    render(<ApprovalButtons call={waiting} onDone={onDone} />);
    expect(screen.getByTestId('ai-step-approval')).toHaveTextContent('delete_slice');
    fireEvent.click(screen.getByTestId('ai-step-approve'));
    await waitFor(() => expect(onDone).toHaveBeenCalledWith({ result: '{"ok": true}', status: 'ok' }));
    expect(api.approveAndRun).toHaveBeenCalledWith('apr-1');
    expect(api.denyApproval).not.toHaveBeenCalled();
  });

  it('Approve answers at once; the result is polled until the call has run', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(api.approveAndRun).mockResolvedValue({
      approval_id: 'apr-1', state: 'approved', tool: 'delete_slice', status: 'running', result_status: null,
    });
    vi.mocked(api.getApproval)
      .mockResolvedValueOnce(pending)
      .mockResolvedValueOnce({ approval_id: 'apr-1', state: 'consumed', tool: 'delete_slice', result_status: null })
      .mockResolvedValueOnce({ approval_id: 'apr-1', state: 'consumed', tool: 'delete_slice', result: '{"ok": true}', result_status: 'ok' });
    const onDone = vi.fn();
    render(<ApprovalButtons call={waiting} onDone={onDone} />);
    fireEvent.click(screen.getByTestId('ai-step-approve'));
    await vi.advanceTimersByTimeAsync(5000);
    await waitFor(() => expect(onDone).toHaveBeenCalledWith({ result: '{"ok": true}', status: 'ok' }));
    expect(api.getApproval).toHaveBeenCalledTimes(3);
    vi.useRealTimers();
  });

  it('Deny marks the call not run', async () => {
    vi.mocked(api.denyApproval).mockResolvedValue({ approval_id: 'apr-1', state: 'denied', tool: 'delete_slice' });
    const onDone = vi.fn();
    render(<ApprovalButtons call={waiting} onDone={onDone} />);
    fireEvent.click(screen.getByTestId('ai-step-deny'));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(onDone.mock.calls[0][0].status).toBe('not_run');
    expect(api.approveAndRun).not.toHaveBeenCalled();
  });

  it('keeps the buttons and says so when the decision fails', async () => {
    vi.mocked(api.approveAndRun).mockRejectedValue(new Error('This approval is expired; ask again for a new one.'));
    const onDone = vi.fn();
    render(<ApprovalButtons call={waiting} onDone={onDone} />);
    fireEvent.click(screen.getByTestId('ai-step-approve'));
    expect(await screen.findByRole('alert')).toHaveTextContent('expired');
    expect(onDone).not.toHaveBeenCalled();
    expect(screen.getByTestId('ai-step-approve')).not.toBeDisabled();
  });

  it('a card shown again picks up a call that already ran', async () => {
    vi.mocked(api.getApproval).mockResolvedValue({
      approval_id: 'apr-1', state: 'consumed', tool: 'delete_slice', result: '{"ok": true}', result_status: 'ok',
    });
    const onDone = vi.fn();
    render(<ApprovalButtons call={waiting} onDone={onDone} />);
    await waitFor(() => expect(onDone).toHaveBeenCalledWith({ result: '{"ok": true}', status: 'ok' }));
    expect(api.approveAndRun).not.toHaveBeenCalled();
  });

  it('a 409 on Approve follows the approval instead of failing', async () => {
    vi.mocked(api.approveAndRun).mockRejectedValue(Object.assign(new Error('not pending'), { status: 409 }));
    vi.mocked(api.getApproval)
      .mockResolvedValueOnce(pending)
      .mockResolvedValue({ approval_id: 'apr-1', state: 'consumed', tool: 'delete_slice', result: '{}', result_status: 'failed' });
    const onDone = vi.fn();
    render(<ApprovalButtons call={waiting} onDone={onDone} />);
    fireEvent.click(screen.getByTestId('ai-step-approve'));
    await waitFor(() => expect(onDone).toHaveBeenCalledWith({ result: '{}', status: 'failed' }));
  });

  it('stops polling at the deadline and says so', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = { approval_id: 'apr-1', state: 'consumed' as const, tool: 'delete_slice', result_status: null };
    vi.mocked(api.approveAndRun).mockResolvedValue({ ...running, state: 'approved', status: 'running' });
    vi.mocked(api.getApproval).mockResolvedValueOnce(pending).mockResolvedValue(running);
    const onDone = vi.fn();
    render(<ApprovalButtons call={waiting} onDone={onDone} />);
    fireEvent.click(screen.getByTestId('ai-step-approve'));
    await vi.advanceTimersByTimeAsync(36 * 60 * 1000);
    expect(await screen.findByRole('alert')).toHaveTextContent('No result yet');
    expect(onDone).not.toHaveBeenCalled();
    vi.useRealTimers();
  });

  it('a card follows a call approved from the approvals tray', async () => {
    vi.mocked(api.getApproval)
      .mockResolvedValueOnce(pending)
      .mockResolvedValue({ approval_id: 'apr-1', state: 'consumed', tool: 'delete_slice', result: '{"ok": true}', result_status: 'ok' });
    const onDone = vi.fn();
    render(<ApprovalButtons call={waiting} onDone={onDone} />);
    await waitFor(() => expect(api.getApproval).toHaveBeenCalledTimes(1));
    window.dispatchEvent(new CustomEvent(APPROVAL_DECIDED_EVENT, { detail: 'apr-other' }));
    expect(api.getApproval).toHaveBeenCalledTimes(1);
    window.dispatchEvent(new CustomEvent(APPROVAL_DECIDED_EVENT, { detail: 'apr-1' }));
    await waitFor(() => expect(onDone).toHaveBeenCalledWith({ result: '{"ok": true}', status: 'ok' }));
    expect(api.approveAndRun).not.toHaveBeenCalled();
  });

  it('shows nothing for a call that is not waiting', () => {
    const { container } = render(<ApprovalButtons call={{ ...waiting, status: 'ok' }} onDone={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });
});
