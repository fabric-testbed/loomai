import { render, screen } from '@testing-library/react';
import { ScopeTag, StatusChip, StepDetails, stepState } from '../components/ToolStep';
import type { StepCall } from '../components/ToolStep';

const gate = { decision: 'ask' as const, rule: 'L2.S', level: 'L2', effects: ['S'], asks: ['S'], enforcing: false };

describe('stepState', () => {
  it('reads the status the backend sends', () => {
    const call: StepCall = { name: 'submit_slice', arguments: {} };
    expect(stepState(call, true)).toBe('running');
    expect(stepState(call, false)).toBe('unknown');
    expect(stepState({ ...call, result: '{}', status: 'ok' }, false)).toBe('done');
    expect(stepState({ ...call, result: '{}', status: 'not_run' }, false)).toBe('not_run');
    expect(stepState({ ...call, result: '{}', status: 'timeout' }, false)).toBe('timeout');
  });

  it('falls back to the error field for results from older backends', () => {
    expect(stepState({ name: 'x', arguments: {}, result: '{"error": "nope"}' }, false)).toBe('failed');
    expect(stepState({ name: 'x', arguments: {}, result: 'plain text' }, false)).toBe('done');
  });
});

describe('ScopeTag and StatusChip', () => {
  it('names where the call acts', () => {
    render(<ScopeTag scope="draft" />);
    const tag = screen.getByTestId('ai-step-scope');
    expect(tag).toHaveTextContent('LoomAI draft');
    expect(tag.getAttribute('title')).toContain('nothing is sent to FABRIC');
  });

  it('tells a blocked delete apart from a done one', () => {
    const blocked: StepCall = { name: 'delete_slice', arguments: {}, result: '{"error": "DESTRUCTIVE_ACTION_BLOCKED"}', status: 'not_run' };
    const { rerender } = render(<StatusChip state="not_run" call={blocked} />);
    expect(screen.getByTestId('ai-step-status')).toHaveTextContent('Not run');
    expect(screen.getByTestId('ai-step-status').getAttribute('title')).toContain('needs your confirmation');
    rerender(<StatusChip state="done" call={{ ...blocked, status: 'ok', result: '{}' }} />);
    expect(screen.getByTestId('ai-step-status')).toHaveTextContent('Done');
  });
});

describe('StepDetails', () => {
  it('shows what, why (as the model\'s account), code, gate, look for and if it fails', () => {
    render(<StepDetails call={{
      name: 'submit_slice', arguments: { slice_name: 'exp', lease_hours: 24 }, gate,
      reason: 'you asked to run it', code: 'slice.submit(lease_in_hours=24)', result: '{}', status: 'ok',
    }} />);
    const details = screen.getByTestId('ai-step-details');
    expect(details).toHaveTextContent('slice_name=exp · lease_hours=24');
    expect(details).toHaveTextContent("you asked to run it (the assistant’s own account)");
    expect(details).toHaveTextContent('slice.submit(lease_in_hours=24)');
    expect(details).toHaveTextContent('This call reserves FABRIC resources.');
    expect(details).toHaveTextContent('would ask');
    expect(details).toHaveTextContent('shows as active');
    expect(details).toHaveTextContent('what was and was not reserved');
  });

  it('says when no reason was given and skips code the tool does not have', () => {
    render(<StepDetails call={{ name: 'web_search', arguments: { query: 'x' } }} />);
    const details = screen.getByTestId('ai-step-details');
    expect(details).toHaveTextContent('The assistant gave no reason.');
    expect(details).not.toHaveTextContent('Code');
  });
});
