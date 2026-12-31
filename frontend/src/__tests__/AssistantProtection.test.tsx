import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { GateChip, GuideOffer, ModeBar, capText } from '../components/AssistantProtection';
import type { PolicyModeStatus } from '../api/client';
import * as api from '../api/client';

vi.mock('../api/client', () => ({
  getPolicyMode: vi.fn(),
  setPolicyMode: vi.fn(),
  updatePolicySettings: vi.fn(),
  getProtectionView: vi.fn(),
}));

const modes = [
  { id: 'guide', label: 'Guide me', level: 'L0', effective_level: 'L0', capped_by: [] },
  { id: 'ask', label: 'Ask me', level: 'L2', effective_level: 'L2', capped_by: [] },
  {
    id: 'handle', label: 'Handle it', level: 'L3', effective_level: 'L2',
    capped_by: [{ kind: 'rulebook', value: '', level: 'L2' }],
    available: false, unavailable_reason: 'Needs a limit set by your project.',
  },
];

function modeStatus(mode: string, level: string, extra: Record<string, unknown> = {}) {
  const label = modes.find(m => m.id === mode)!.label;
  return {
    ok: true, enforcing: false, default_mode: 'ask', mode, label, mode_level: level, level,
    capped_by: [], modes, ...extra,
  } as any;
}

const protection = {
  checked_at: '2026-12-09T12:00:00Z',
  enforcing: false,
  rows: [
    { id: 'mode', title: 'Mode and level', status: 'not_in_force', summary: 'Ask me: level L2.', details: [], enforced_by: 'LoomAI gate' },
    { id: 'coding_agents', title: 'Coding agents', status: 'advisory', summary: 'Not checked by the gate.', details: ['Agent tokens close this.'], enforced_by: '' },
  ],
};

describe('GateChip', () => {
  const base = { rule: 'L2.auto', level: 'L2', effects: ['R'], asks: [], enforcing: false };

  it('says "would" while the gate only records', () => {
    const { rerender } = render(<GateChip gate={{ ...base, decision: 'auto' }} />);
    expect(screen.getByTestId('ai-chat-gate-chip')).toHaveTextContent('runs');
    rerender(<GateChip gate={{ ...base, decision: 'ask', rule: 'L2.S', effects: ['S'], asks: ['S'] }} />);
    const chip = screen.getByTestId('ai-chat-gate-chip');
    expect(chip).toHaveTextContent('would ask');
    expect(chip).toHaveClass('recorded');
    expect(chip.getAttribute('title')).toContain('reserves FABRIC resources');
    expect(chip.getAttribute('title')).toContain('Recorded only');
    rerender(<GateChip gate={{ ...base, decision: 'deny', rule: 'undeclared-tool', effects: [] }} />);
    expect(screen.getByTestId('ai-chat-gate-chip')).toHaveTextContent('would block');
  });

  it('drops "would" once the gate enforces', () => {
    render(<GateChip gate={{ ...base, decision: 'ask', asks: ['S'], enforcing: true }} />);
    const chip = screen.getByTestId('ai-chat-gate-chip');
    expect(chip).toHaveTextContent('waits for you');
    expect(chip).not.toHaveClass('recorded');
  });

  it('says how an enforced ask was decided once the step has ended', () => {
    const gate = { ...base, decision: 'ask' as const, asks: ['S'], enforcing: true };
    const { rerender } = render(<GateChip gate={gate} state="waiting" />);
    expect(screen.getByTestId('ai-chat-gate-chip')).toHaveTextContent('waits for you');
    rerender(<GateChip gate={gate} state="done" />);
    expect(screen.getByTestId('ai-chat-gate-chip')).toHaveTextContent('approved');
    rerender(<GateChip gate={gate} state="not_run" />);
    expect(screen.getByTestId('ai-chat-gate-chip')).toHaveTextContent('not approved');
  });

  it('renders nothing for a call from an older backend', () => {
    const { container } = render(<GateChip />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('capText', () => {
  it('names the level that applies, not a fixed mode', () => {
    expect(capText({ kind: 'rulebook', value: '', level: 'L2' })).toContain('level L2');
    expect(capText({ kind: 'environment', value: 'hub', level: 'L2' })).toContain('hosted service');
    expect(capText({ kind: 'model', value: 'compact', level: 'L1' })).toContain('too small');
  });
});

/** The bar as AIChatPanel uses it: the panel owns the status. */
function Bar({ initial, disabled }: { initial: PolicyModeStatus; disabled?: boolean }) {
  const [status, setStatus] = useState<PolicyModeStatus | null>(initial);
  return <ModeBar status={status} model="m" disabled={disabled} onChange={setStatus} />;
}

describe('ModeBar', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getProtectionView).mockResolvedValue(protection as any);
    vi.mocked(api.setPolicyMode).mockResolvedValue(modeStatus('guide', 'L0'));
  });

  it('shows the three modes with the current one selected, and that nothing is enforced', () => {
    render(<Bar initial={modeStatus('ask', 'L2')} />);
    expect(screen.getByTestId('ai-chat-mode-ask')).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByTestId('ai-chat-mode-guide')).toHaveAttribute('aria-checked', 'false');
    expect(screen.getByTestId('ai-chat-mode-bar')).toHaveTextContent('not enforced yet');
  });

  it('keeps Handle it unavailable and says why', () => {
    render(<Bar initial={modeStatus('ask', 'L2')} />);
    const handle = screen.getByTestId('ai-chat-mode-handle');
    expect(handle).toBeDisabled();
    expect(handle.getAttribute('title')).toContain('project');
  });

  it('saves a new mode from the segmented control', async () => {
    vi.mocked(api.updatePolicySettings).mockResolvedValue(modeStatus('guide', 'L0', { explain_steps: true, explain_steps_locked: true }));
    render(<Bar initial={modeStatus('ask', 'L2')} />);
    fireEvent.click(screen.getByTestId('ai-chat-mode-guide'));
    await waitFor(() => expect(api.updatePolicySettings).toHaveBeenCalledWith({ mode: 'guide' }, 'm'));
    await waitFor(() => expect(screen.getByTestId('ai-chat-mode-guide')).toHaveAttribute('aria-checked', 'true'));
    expect(screen.getByTestId('ai-chat-explain-steps')).toBeChecked();
    expect(screen.getByTestId('ai-chat-explain-steps')).toBeDisabled();
  });

  it('turns "Explain every step" on and off', async () => {
    vi.mocked(api.updatePolicySettings).mockResolvedValue(modeStatus('ask', 'L2', { explain_steps: true }));
    render(<Bar initial={modeStatus('ask', 'L2', { explain_steps: false })} />);
    fireEvent.click(screen.getByTestId('ai-chat-explain-steps'));
    await waitFor(() => expect(api.updatePolicySettings).toHaveBeenCalledWith({ explain_steps: true }, 'm'));
    await waitFor(() => expect(screen.getByTestId('ai-chat-explain-steps')).toBeChecked());
  });

  it('shows what capped the level', () => {
    render(<Bar initial={modeStatus('ask', 'L1', { capped_by: [{ kind: 'model', value: 'compact', level: 'L1' }] })} />);
    expect(screen.getByTestId('ai-chat-mode-cap')).toHaveTextContent('Ask me runs at level L1 here: the selected model is too small');
  });

  it('opens the protection view with the rows', async () => {
    render(<Bar initial={modeStatus('ask', 'L2')} />);
    fireEvent.click(screen.getByTestId('ai-chat-guardrails'));
    expect(await screen.findByTestId('ai-protection-modal')).toBeInTheDocument();
    expect(await screen.findByTestId('ai-protection-row-coding_agents')).toHaveTextContent('Advisory');
    expect(screen.getByText(/does not stop or pause anything yet/)).toBeInTheDocument();
    expect(screen.getByTestId('ai-protection-mode-handle')).toHaveTextContent('Not available yet');
    expect(screen.getByTestId('ai-protection-mode-handle')).toBeDisabled();
  });

  it('does not change anything while a reply is streaming', () => {
    render(<Bar initial={modeStatus('ask', 'L2')} disabled />);
    expect(screen.getByTestId('ai-chat-mode-guide')).toBeDisabled();
    expect(screen.getByTestId('ai-chat-explain-steps')).toBeDisabled();
  });

  it('shows a broken rulebook instead of the modes', () => {
    render(<Bar initial={{ ok: false, enforcing: false, default_mode: null, modes: [] }} />);
    expect(screen.getByTestId('ai-chat-mode-bar')).toHaveTextContent('No rulebook');
    expect(screen.queryByTestId('ai-chat-mode-ask')).toBeNull();
  });
});

describe('GuideOffer', () => {
  function Offer({ initial }: { initial: PolicyModeStatus }) {
    const [status, setStatus] = useState<PolicyModeStatus | null>(initial);
    return <GuideOffer status={status} model="m" onChange={setStatus} />;
  }
  beforeEach(() => vi.clearAllMocks());

  it('offers Guide me once and switches to it', async () => {
    vi.mocked(api.updatePolicySettings).mockResolvedValue(modeStatus('guide', 'L0', { guide_offered: true }));
    render(<Offer initial={modeStatus('ask', 'L2', { guide_offered: false })} />);
    fireEvent.click(screen.getByTestId('ai-guide-offer-yes'));
    await waitFor(() => expect(api.updatePolicySettings).toHaveBeenCalledWith({ mode: 'guide', guide_offered: true }, 'm'));
    await waitFor(() => expect(screen.queryByTestId('ai-guide-offer')).toBeNull());
  });

  it('can be declined, which keeps the mode', async () => {
    vi.mocked(api.updatePolicySettings).mockResolvedValue(modeStatus('ask', 'L2', { guide_offered: true }));
    render(<Offer initial={modeStatus('ask', 'L2', { guide_offered: false })} />);
    fireEvent.click(screen.getByTestId('ai-guide-offer-no'));
    await waitFor(() => expect(api.updatePolicySettings).toHaveBeenCalledWith({ guide_offered: true }, 'm'));
    await waitFor(() => expect(screen.queryByTestId('ai-guide-offer')).toBeNull());
  });

  it('is not shown once answered or in Guide me', () => {
    const { rerender, container } = render(<Offer initial={modeStatus('ask', 'L2', { guide_offered: true })} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<Offer initial={modeStatus('guide', 'L0', { guide_offered: false })} />);
    expect(screen.queryByTestId('ai-guide-offer')).toBeNull();
  });
});
