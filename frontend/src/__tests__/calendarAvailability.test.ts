import type { CalendarData, CalendarHostSlot } from '../types/fabric';
import {
  amount, compactCount, componentFamily, componentModels, freeHostsText, hostRows,
  resourceLabel, siteRows, summarizeSlot, summaryText,
} from '../utils/calendarAvailability';

function host(name: string, cores: [number, number], comps: Record<string, [number, number]> = {}): CalendarHostSlot {
  return {
    name,
    cores_available: cores[0], cores_capacity: cores[1],
    ram_available: 100, ram_capacity: 200, disk_available: 1000, disk_capacity: 2000,
    components: Object.fromEntries(Object.entries(comps).map(([k, [a, c]]) => [k, { available: a, capacity: c }])),
  } as CalendarHostSlot;
}

// Two days. TACC has 4 A40s free on day 1, but spread 1 per host except w3.
const data: CalendarData = {
  interval: 'day', query_start: '', query_end: '', total: 2,
  data: [
    {
      start: '2026-11-20T00:00:00Z', end: '2026-11-21T00:00:00Z',
      sites: [{ name: 'TACC' } as any, { name: 'RENC' } as any],
      hosts: [
        host('tacc-w1.fabric-testbed.net', [10, 64], { 'GPU-A40': [1, 2] }),
        host('tacc-w2.fabric-testbed.net', [0, 64], { 'GPU-A40': [1, 2] }),
        host('tacc-w3.fabric-testbed.net', [32, 64], { 'GPU-A40': [2, 2], 'SharedNIC-ConnectX-6': [100, 127] }),
        host('renc-w1.fabric-testbed.net', [48, 64], { 'GPU-Brand-New-X': [3, 4], 'NVME-P4510': [2, 4] }),
      ],
    },
    {
      start: '2026-11-21T00:00:00Z', end: '2026-11-22T00:00:00Z',
      sites: [{ name: 'TACC' } as any, { name: 'RENC' } as any],
      hosts: [
        host('tacc-w1.fabric-testbed.net', [64, 64], { 'GPU-A40': [0, 2] }),
        host('tacc-w3.fabric-testbed.net', [64, 64], { 'GPU-A40': [0, 2] }),
      ],
    },
  ],
};

describe('calendar availability', () => {
  it('discovers component models from the data, including unknown ones', () => {
    expect(componentModels(data)).toEqual(['GPU-A40', 'GPU-Brand-New-X', 'NVME-P4510', 'SharedNIC-ConnectX-6']);
    expect(componentFamily('GPU-Brand-New-X')).toBe('GPU');
    expect(componentFamily('SmartNIC-ConnectX-7')).toBe('SmartNIC');
    expect(componentFamily('SharedNIC-ConnectX-6')).toBe('SharedNIC');
    expect(resourceLabel('GPU-Brand-New-X')).toBe('GPU Brand New X');
    expect(resourceLabel('family:GPU')).toBe('Any GPU');
  });

  it('sums a component family across models', () => {
    const h = data.data[0].hosts![3];
    expect(amount(h, 'family:GPU')).toEqual({ free: 3, total: 4 });
    expect(amount(h, 'GPU-A40')).toEqual({ free: 0, total: 0 });
    expect(amount(h, 'cores')).toEqual({ free: 48, total: 64 });
  });

  it('summarizes per host: the most one VM can get, and where', () => {
    const rows = hostRows(data);
    const [a40] = summarizeSlot(rows, 0, ['GPU-A40'], false);
    expect(a40.free).toBe(4);
    expect(a40.total).toBe(6);
    expect(a40.maxOnHost).toBe(2);
    expect(a40.hosts.map((h) => h.host.split('.')[0])).toEqual(['tacc-w3', 'tacc-w1', 'tacc-w2']);
    expect(freeHostsText(a40)).toBe('tacc-w3 2, tacc-w1 1, tacc-w2 1');
  });

  it('reports none free when every host is busy, and fills hosts missing from a slot', () => {
    const rows = hostRows(data);
    const [a40] = summarizeSlot(rows, 1, ['GPU-A40'], false);
    expect(a40.free).toBe(0);
    expect(a40.maxOnHost).toBe(0);
    expect(freeHostsText(a40)).toBe('none free');
  });

  it('builds a paste-able answer', () => {
    const text = summaryText(summarizeSlot(hostRows(data), 0, ['GPU-A40']), 'Nov 20');
    expect(text).toContain('FABRIC availability for Nov 20');
    expect(text).toContain('- GPU A40: 4 / 6 free; up to 2 on one host (tacc-w3 2, tacc-w1 1, tacc-w2 1)');
    expect(text).toContain('- Cores: 90 / 256 cores free; up to 48 cores on one host');
  });

  it('aggregates site rows from hosts', () => {
    const tacc = siteRows(data).find((r) => r.name === 'TACC')!;
    expect(amount(tacc.slots[0], 'GPU-A40')).toEqual({ free: 4, total: 6 });
  });

  it('formats cell counts compactly', () => {
    expect(compactCount(7)).toBe('7');
    expect(compactCount(1200)).toBe('1.2k');
    expect(compactCount(15000)).toBe('15k');
  });
});

import { earliestFit, fittingHosts, hostFits, hostListText, slotsForHours } from '../utils/calendarAvailability';

describe('finding a host for one VM', () => {
  const rows = hostRows(data);
  const twoA40 = { cores: 8, ram: 0, disk: 0, component: 'GPU-A40', count: 2, site: '' };

  it('needs everything on one host at once', () => {
    // Day 1: only tacc-w3 has 2 A40s free, and it has 32 cores.
    expect(fittingHosts(rows, 0, twoA40)).toEqual(['tacc-w3.fabric-testbed.net']);
    expect(fittingHosts(rows, 0, { ...twoA40, cores: 40 })).toEqual([]);
    expect(hostFits(data.data[0].hosts![1], { ...twoA40, count: 1 })).toBe(false); // tacc-w2: 0 cores free
  });

  it('honours the site and a component family', () => {
    const anyGpu = { cores: 0, ram: 0, disk: 0, component: 'family:GPU', count: 3, site: '' };
    expect(fittingHosts(rows, 0, anyGpu)).toEqual(['renc-w1.fabric-testbed.net']);
    expect(fittingHosts(rows, 0, { ...anyGpu, site: 'TACC' })).toEqual([]);
  });

  it('finds the earliest start that lasts long enough', () => {
    expect(earliestFit(rows, twoA40, 1)).toEqual({ slotIndex: 0, hosts: ['tacc-w3.fabric-testbed.net'] });
    // Two days of 2 A40s: day 2 has none free anywhere.
    expect(earliestFit(rows, twoA40, 2)).toBeNull();
    const cores = { cores: 60, ram: 0, disk: 0, component: '', count: 1, site: '' };
    expect(earliestFit(rows, cores, 1)?.slotIndex).toBe(1);
  });

  it('converts hours to calendar slots', () => {
    expect(slotsForHours(24, 'day')).toBe(1);
    expect(slotsForHours(25, 'day')).toBe(2);
    expect(slotsForHours(6, 'hour')).toBe(6);
    expect(slotsForHours(200, 'week')).toBe(2);
  });

  it('lists hosts briefly', () => {
    expect(hostListText(['a.x', 'b.x', 'c.x', 'd.x', 'e.x', 'f.x'])).toBe('a, b, c, d and 2 more');
  });
});
