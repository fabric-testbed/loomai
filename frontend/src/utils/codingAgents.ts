/**
 * Whether the coding agents (OpenCode, Claude Code, Aider and the others) are
 * offered only when LoomAI runs locally.
 *
 * On the hosted hub they used to be hidden outright (PR #145): they would run
 * as the user with the FABRIC token. A hub pod started with the credential
 * boundary (LOOMAI_AGENT_BOUNDARY=1) runs them as a separate user without the
 * token, so there they are offered. The entrypoint sets the flag only after
 * the boundary's start-up check has passed.
 */
export function codingAgentsLocalOnly(): boolean {
  if (typeof window === 'undefined') return false;
  const w = window as any;
  return !!w.__LOOMAI_BASE_PATH && w.__LOOMAI_AGENT_BOUNDARY !== true;
}

/**
 * Whether OpenCode can open in its web UI. The web UI loads its scripts and
 * calls its API at the site root (/assets/..., /session), so behind the hub's
 * per-user path (/user/<id>/opencode/) those requests miss and the pane stays
 * blank. There OpenCode opens in the terminal instead, like the other agents.
 */
export function opencodeWebAvailable(): boolean {
  if (typeof window === 'undefined') return true;
  return !(window as any).__LOOMAI_BASE_PATH;
}
