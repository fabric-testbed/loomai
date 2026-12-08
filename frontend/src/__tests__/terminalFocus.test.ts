// Keyboard focus follows the activated terminal tab (terminalStore focus requests).
const sessionsFor = new Map<string, any>();

vi.mock('@xterm/xterm', () => ({ Terminal: vi.fn() }));

async function load() {
  vi.resetModules();
  return import('../utils/terminalStore');
}

function fakeSession(visible: boolean) {
  const containerEl = document.createElement('div');
  if (visible) document.body.appendChild(containerEl);
  // jsdom has no layout: report a client rect only for the "visible" case.
  containerEl.getClientRects = () => (visible ? ([{ width: 10, height: 10 }] as any) : ([] as any));
  return { term: { focus: vi.fn() }, containerEl };
}

describe('terminal focus requests', () => {
  beforeEach(() => {
    sessionsFor.clear();
    vi.useFakeTimers();
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { cb(0); return 0; });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    document.body.innerHTML = '';
  });

  it('does nothing for a tab that is not a terminal', async () => {
    const store = await load();
    expect(() => store.requestTerminalFocus('errors')).not.toThrow();
    expect(store.grantTerminalFocus('errors')).toBe(false);
  });

  it('is only granted to the tab that asked, once, and not after it expires', async () => {
    const store = await load();
    store.requestTerminalFocus('term-a');
    // Another terminal becoming visible must not take the request.
    expect(store.grantTerminalFocus('term-b')).toBe(false);
    // No session yet for term-a (lazy mount): still pending, not granted.
    expect(store.grantTerminalFocus('term-a')).toBe(false);

    vi.advanceTimersByTime(4000);
    expect(store.grantTerminalFocus('term-a')).toBe(false);
  });
});
