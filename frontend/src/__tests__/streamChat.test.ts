import { vi } from 'vitest';
import { streamChat } from '../api/client';

const enc = new TextEncoder();

/** A fetch Response whose body yields each chunk in turn, then optionally hangs. */
function sseResponse(chunks: string[], hang = false): Response {
  let i = 0;
  const reader = {
    read: () => {
      if (i < chunks.length) return Promise.resolve({ done: false, value: enc.encode(chunks[i++]) });
      if (hang) return new Promise(() => { /* never resolves */ });
      return Promise.resolve({ done: true, value: undefined });
    },
    cancel: vi.fn(() => Promise.resolve()),
  };
  return { ok: true, status: 200, body: { getReader: () => reader } } as unknown as Response;
}

async function collect(gen: AsyncGenerator<Record<string, unknown>>) {
  const out: Record<string, unknown>[] = [];
  for await (const chunk of gen) out.push(chunk);
  return out;
}

describe('streamChat', () => {
  const originalFetch = global.fetch;
  afterEach(() => { global.fetch = originalFetch; });

  it('yields events and stops at [DONE]', async () => {
    global.fetch = vi.fn().mockResolvedValue(sseResponse([
      'data: {"content":"hi"}\n\n',
      ': keepalive\n\n',
      'data: [DONE]\n\n',
    ])) as unknown as typeof fetch;
    expect(await collect(streamChat([], 'm'))).toEqual([{ content: 'hi' }, { done: true }]);
  });

  it('reports a stream that closes without [DONE] as interrupted', async () => {
    global.fetch = vi.fn().mockResolvedValue(sseResponse([
      'data: {"content":"partial"}\n\n',
    ])) as unknown as typeof fetch;
    const out = await collect(streamChat([], 'm'));
    expect(out[0]).toEqual({ content: 'partial' });
    expect(out[1]).toMatchObject({ interrupted: true });
    expect(String(out[1].error)).toContain('closed before the reply finished');
  });

  it('gives up on a silent stream and asks the backend to stop the turn', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(sseResponse(['data: {"content":"x"}\n\n'], true))
      .mockResolvedValue({ ok: true, status: 200, json: async () => ({ status: 'stopping' }), text: async () => '{}' });
    global.fetch = fetchMock as unknown as typeof fetch;
    const out = await collect(streamChat([], 'm', { stallMs: 20, requestId: 'chat-1' }));
    expect(out[1]).toMatchObject({ interrupted: true });
    expect(String(out[1].error)).toContain('Lost contact');
    const stopCall = fetchMock.mock.calls.find((c) => String(c[0]).endsWith('/ai/chat/stop'));
    expect(stopCall).toBeTruthy();
    expect(JSON.parse(stopCall![1].body)).toEqual({ request_id: 'chat-1' });
  });

  it('keepalives reset the silence timer', async () => {
    let i = 0;
    const chunks = [...Array(6).fill(': keepalive\n\n'), 'data: [DONE]\n\n'];
    const reader = {
      read: () => new Promise((resolve) => setTimeout(
        () => resolve({ done: false, value: enc.encode(chunks[i++]) }), 10,
      )),
      cancel: vi.fn(() => Promise.resolve()),
    };
    global.fetch = vi.fn().mockResolvedValue(
      { ok: true, status: 200, body: { getReader: () => reader } },
    ) as unknown as typeof fetch;
    // 7 reads x 10 ms = 70 ms in total, longer than the 50 ms limit, but no single gap reaches it.
    expect(await collect(streamChat([], 'm', { stallMs: 50 }))).toEqual([{ done: true }]);
  });
});
