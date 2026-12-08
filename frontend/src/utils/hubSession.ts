// Hosted deployment only: the hub stops a session that is not in use. The
// page tells the hub when the user is active, and asks when the session will
// be stopped so it can warn first. Same origin as the hub, authenticated by
// the hub session cookie. See hub/app/routes/activity.py.

export interface HubSessionStatus {
  running: boolean;
  cull_enabled?: boolean;
  /** Why the session would be stopped. */
  cull_reason?: 'idle' | 'max_age' | 'legacy' | null;
  /** Seconds until the session may be stopped, by the hub's clock. */
  seconds_remaining?: number | null;
  /** The hub checks this often; a stop can be this late after the deadline. */
  check_interval?: number;
  reports_activity?: boolean;
}

/** True when this page is served from a hub-spawned session (/user/<name>/). */
export function isHostedSession(): boolean {
  const base = typeof window !== 'undefined' ? (window as any).__LOOMAI_BASE_PATH : '';
  return typeof base === 'string' && base.startsWith('/user/');
}

async function hubFetch(path: string, method: 'GET' | 'POST'): Promise<HubSessionStatus | null> {
  try {
    const res = await fetch(`/hub/api/${path}`, { method, credentials: 'same-origin', cache: 'no-store' });
    if (!res.ok) return null;
    if (!(res.headers.get('content-type') || '').includes('json')) return null;
    const body = await res.json();
    return body && typeof body.running === 'boolean' ? (body as HubSessionStatus) : null;
  } catch {
    return null;
  }
}

/** The user did something: the session is in use. Returns the new status. */
export function reportHubActivity(): Promise<HubSessionStatus | null> {
  return hubFetch('activity', 'POST');
}

/** When the session will be stopped if nothing changes (does not count as activity). */
export function getHubSession(): Promise<HubSessionStatus | null> {
  return hubFetch('session', 'GET');
}
