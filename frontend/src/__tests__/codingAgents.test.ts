import { describe, it, expect, afterEach } from 'vitest';
import { codingAgentsLocalOnly, opencodeWebAvailable } from '../utils/codingAgents';

afterEach(() => {
  delete (window as any).__LOOMAI_BASE_PATH;
  delete (window as any).__LOOMAI_AGENT_BOUNDARY;
});

describe('codingAgentsLocalOnly', () => {
  it('offers coding agents when LoomAI runs locally', () => {
    expect(codingAgentsLocalOnly()).toBe(false);
  });

  it('keeps them local-only on the hub without the credential boundary', () => {
    (window as any).__LOOMAI_BASE_PATH = '/user/test';
    expect(codingAgentsLocalOnly()).toBe(true);
    (window as any).__LOOMAI_AGENT_BOUNDARY = 'true'; // only the literal true the entrypoint writes counts
    expect(codingAgentsLocalOnly()).toBe(true);
  });

  it('offers them on a hub pod behind the boundary', () => {
    (window as any).__LOOMAI_BASE_PATH = '/user/test';
    (window as any).__LOOMAI_AGENT_BOUNDARY = true;
    expect(codingAgentsLocalOnly()).toBe(false);
  });
});

describe('opencodeWebAvailable', () => {
  it('uses the OpenCode web UI when LoomAI runs locally', () => {
    expect(opencodeWebAvailable()).toBe(true);
  });

  it('falls back to the terminal behind the hub path', () => {
    (window as any).__LOOMAI_BASE_PATH = '/user/test';
    (window as any).__LOOMAI_AGENT_BOUNDARY = true;
    expect(opencodeWebAvailable()).toBe(false);
  });
});
