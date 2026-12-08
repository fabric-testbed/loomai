// FABNetv4Ext / FABNetv6Ext: L3 networks with external reachability. A node on
// one is only reachable from outside once public IPs have been requested.
const EXT_V4 = new Set(['FABNetv4Ext', 'IPv4Ext']);
const EXT_V6 = new Set(['FABNetv6Ext', 'IPv6Ext']);

export function isExtNetworkType(type: string | undefined | null): boolean {
  const t = String(type || '');
  return EXT_V4.has(t) || EXT_V6.has(t);
}

export function extNetworkFamily(type: string | undefined | null): 'ipv4' | 'ipv6' | null {
  const t = String(type || '');
  if (EXT_V4.has(t)) return 'ipv4';
  if (EXT_V6.has(t)) return 'ipv6';
  return null;
}

/** Split a comma/space/newline separated list typed by the user. */
export function splitList(text: string): string[] {
  return text.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean);
}
