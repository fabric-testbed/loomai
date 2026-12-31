import { describe, expect, it } from 'vitest';
import { linkStyle } from '../components/GeoView';

describe('linkStyle (capacity mode)', () => {
  it('greys out an unknown pair and never dashes it', () => {
    const s = linkStyle(undefined, 'capacity', null, true);
    expect(s.dashArray).toBeUndefined();
    expect(s.weight).toBe(3);
  });

  it('dashes a known pair that also has a parallel link of unknown capacity', () => {
    expect(linkStyle(undefined, 'capacity', 8, true).dashArray).toBeTruthy();
    expect(linkStyle(undefined, 'capacity', 400, true).dashArray).toBeTruthy();
  });

  it('draws a fully known pair solid', () => {
    expect(linkStyle(undefined, 'capacity', 8, false).dashArray).toBeUndefined();
  });

  it('colors by the best single link tiers', () => {
    const low = linkStyle(undefined, 'capacity', 24, false).color;
    const mid = linkStyle(undefined, 'capacity', 25, false).color;
    const high = linkStyle(undefined, 'capacity', 100, false).color;
    expect(new Set([low, mid, high]).size).toBe(3);
  });

  it('ignores capacity flags in traffic mode', () => {
    expect(linkStyle(undefined, 'traffic', 8, true).dashArray).toBeUndefined();
  });
});
