import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import BackbonePaths, { sitePairs } from '../components/editor/BackbonePaths';
import * as api from '../api/client';
import type { BackbonePath, BackbonePathsResult } from '../types/fabric';

vi.mock('../api/client', () => ({ findLinkPaths: vi.fn() }));

function path(sites: string[], usable: Array<number | null>, links?: Array<string | null>): BackbonePath {
  const hops = sites.slice(1).map((to, i) => ({
    from: sites[i],
    to,
    link: links ? links[i] : `${sites[i]}-${to}`,
    capacity: usable[i] === null ? null : 100,
    allocated: usable[i] === null ? null : 100 - (usable[i] as number),
    port_speed: null,
    usable: usable[i],
    unknown_alternative: false,
  }));
  const known = usable.every((u) => u !== null);
  return {
    path: sites,
    route_hops: sites.slice(1, -1),
    hops,
    bottleneck: known ? Math.min(...(usable as number[])) : null,
  };
}

function result(over: Partial<BackbonePathsResult> = {}): BackbonePathsResult {
  return { source: 'RENC', dest: 'UCSD', bandwidth: null, paths: [], unknown: [], widest: null, selected: null, ...over };
}

const viaLosa = path(['RENC', 'LOSA', 'UCSD'], [80, 60]);
const direct = path(['RENC', 'UCSD'], [5]);

describe('sitePairs', () => {
  it('pairs distinct sites once and ignores repeats and blanks', () => {
    expect(sitePairs(['RENC', 'UCSD', 'RENC', '', 'LOSA'])).toEqual([
      ['RENC', 'UCSD'], ['RENC', 'LOSA'], ['UCSD', 'LOSA'],
    ]);
    expect(sitePairs(['RENC', 'RENC'])).toEqual([]);
  });
});

describe('BackbonePaths', () => {
  beforeEach(() => {
    vi.mocked(api.findLinkPaths).mockReset();
  });

  it('renders nothing and asks nothing when the network stays on one site', () => {
    const { container } = render(<BackbonePaths sites={['RENC', 'RENC']} />);
    expect(container).toBeEmptyDOMElement();
    expect(api.findLinkPaths).not.toHaveBeenCalled();
  });

  it('lists paths as information only when the route cannot be chosen', async () => {
    vi.mocked(api.findLinkPaths).mockResolvedValue(result({ paths: [viaLosa, direct] }));
    render(<BackbonePaths sites={['RENC', 'UCSD']} bandwidth={10} routeHops={['LOSA']} onSelectRoute={vi.fn()} />);

    await waitFor(() => expect(screen.getAllByTestId('backbone-path')).toHaveLength(2));
    expect(screen.getByText(/FABRIC chooses the route for this network/)).toBeInTheDocument();
    expect(screen.getByText('RENC → LOSA → UCSD')).toBeInTheDocument();
    expect(screen.getByText(/up to 60 Gbps/)).toBeInTheDocument();
    expect(screen.getByText(/RENC – LOSA: 80 Gbps free of 100 Gbps/)).toBeInTheDocument();
    expect(screen.queryByTestId('backbone-path-use')).not.toBeInTheDocument();
    // No bandwidth or hops are sent: the request is not for a reservation.
    expect(api.findLinkPaths).toHaveBeenCalledWith('RENC', 'UCSD', { limit: 3 });
  });

  it('asks for the requested bandwidth and sets the route hops of the picked path', async () => {
    vi.mocked(api.findLinkPaths).mockResolvedValue(result({ bandwidth: 10, paths: [viaLosa] }));
    const onSelectRoute = vi.fn();
    render(<BackbonePaths sites={['RENC', 'UCSD']} selectable bandwidth={10} routeHops={[]} onSelectRoute={onSelectRoute} />);

    const use = await screen.findByTestId('backbone-path-use');
    expect(api.findLinkPaths).toHaveBeenCalledWith('RENC', 'UCSD', { bandwidth: 10 });
    expect(screen.getByText(/No route hops set, so FABRIC chooses the path. Use a path below/)).toBeInTheDocument();
    fireEvent.click(use);
    expect(onSelectRoute).toHaveBeenCalledWith(['LOSA']);
  });

  it('marks nothing as selected while no hops are set, and offers to clear hops once they are', async () => {
    vi.mocked(api.findLinkPaths).mockResolvedValue(result({ bandwidth: 5, paths: [direct, viaLosa], selected: viaLosa }));
    const onSelectRoute = vi.fn();
    const { rerender } = render(
      <BackbonePaths sites={['RENC', 'UCSD']} selectable bandwidth={5} routeHops={[]} onSelectRoute={onSelectRoute} />,
    );
    await waitFor(() => expect(screen.getAllByTestId('backbone-path')).toHaveLength(2));
    expect(screen.queryByText('selected')).not.toBeInTheDocument();
    // Only the path with hops can be picked; the direct one is what no hops already means.
    expect(screen.getAllByTestId('backbone-path-use')).toHaveLength(1);

    rerender(<BackbonePaths sites={['RENC', 'UCSD']} selectable bandwidth={5} routeHops={['LOSA']} onSelectRoute={onSelectRoute} />);
    const clear = await screen.findByText('Clear hops');
    fireEvent.click(clear);
    expect(onSelectRoute).toHaveBeenCalledWith([]);
  });

  it('does not invite picking a path when there is none to pick', async () => {
    vi.mocked(api.findLinkPaths).mockResolvedValue(result({ bandwidth: 10, widest: direct }));
    render(<BackbonePaths sites={['RENC', 'UCSD']} selectable bandwidth={10} routeHops={[]} onSelectRoute={vi.fn()} />);
    await screen.findByTestId('backbone-no-paths');
    expect(screen.getByText(/No route hops set, so FABRIC chooses the path\.$/)).toBeInTheDocument();
    expect(screen.queryByText(/Paths that can carry/)).not.toBeInTheDocument();
  });

  it('marks the path that matches the current route hops instead of offering it', async () => {
    vi.mocked(api.findLinkPaths).mockResolvedValue(result({ bandwidth: 10, paths: [viaLosa], selected: viaLosa }));
    render(<BackbonePaths sites={['RENC', 'UCSD']} selectable bandwidth={10} routeHops={['LOSA']} onSelectRoute={vi.fn()} />);

    expect(await screen.findByText('selected')).toBeInTheDocument();
    expect(api.findLinkPaths).toHaveBeenCalledWith('RENC', 'UCSD', { bandwidth: 10, hops: ['LOSA'] });
    expect(screen.queryByTestId('backbone-path-use')).not.toBeInTheDocument();
    expect(screen.queryByTestId('backbone-route-warning')).not.toBeInTheDocument();
  });

  it('warns when the chosen route cannot carry the requested bandwidth', async () => {
    vi.mocked(api.findLinkPaths).mockResolvedValue(result({ bandwidth: 70, selected: viaLosa, widest: viaLosa }));
    render(<BackbonePaths sites={['RENC', 'UCSD']} selectable bandwidth={70} routeHops={['LOSA']} onSelectRoute={vi.fn()} />);

    expect(await screen.findByTestId('backbone-route-warning'))
      .toHaveTextContent('Requested 70 Gbps is more than this route can carry now (60 Gbps).');
    expect(screen.getByTestId('backbone-no-paths'))
      .toHaveTextContent('No path of known capacity can carry 70 Gbps now. The widest is RENC → LOSA → UCSD (60 Gbps).');
  });

  it('says a route is not valid when two of its sites have no direct link', async () => {
    const broken = path(['RENC', 'STAR', 'UCSD'], [null, 40], [null, 'STAR-UCSD']);
    vi.mocked(api.findLinkPaths).mockResolvedValue(result({ bandwidth: 10, selected: broken }));
    render(<BackbonePaths sites={['RENC', 'UCSD']} selectable bandwidth={10} routeHops={['STAR']} onSelectRoute={vi.fn()} />);

    expect(await screen.findByTestId('backbone-route-warning'))
      .toHaveTextContent('RENC and STAR have no direct backbone link, so this route is not valid.');
    expect(screen.getByText(/RENC – STAR: no direct backbone link/)).toBeInTheDocument();
  });

  it('shows unknown capacity as unknown, never as a number', async () => {
    const unknown = path(['RENC', 'LOSA', 'UCSD'], [80, null]);
    vi.mocked(api.findLinkPaths).mockResolvedValue(result({ bandwidth: 10, unknown: [unknown], selected: unknown }));
    render(<BackbonePaths sites={['RENC', 'UCSD']} selectable bandwidth={10} routeHops={['LOSA']} onSelectRoute={vi.fn()} />);

    expect(await screen.findByTestId('backbone-route-warning'))
      .toHaveTextContent('A hop on this route has unknown capacity, so 10 Gbps cannot be confirmed.');
    expect(screen.getAllByText(/capacity unknown/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/LOSA – UCSD: unknown free of unknown/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/LOSA – UCSD: \d/)).not.toBeInTheDocument();
    expect(screen.queryByText(/up to/)).not.toBeInTheDocument();
  });

  it('shows the error when paths cannot be loaded', async () => {
    vi.mocked(api.findLinkPaths).mockRejectedValue(new Error('No backbone link data for site EDUKY'));
    render(<BackbonePaths sites={['RENC', 'EDUKY']} />);
    expect(await screen.findByText('No backbone link data for site EDUKY')).toBeInTheDocument();
    expect(screen.queryByTestId('backbone-path')).not.toBeInTheDocument();
  });

  it('shows one block per site pair and never offers a route for more than one pair', async () => {
    vi.mocked(api.findLinkPaths).mockResolvedValue(result({ paths: [viaLosa] }));
    render(<BackbonePaths sites={['RENC', 'UCSD', 'LOSA']} selectable bandwidth={10} routeHops={['STAR']} onSelectRoute={vi.fn()} />);

    await waitFor(() => expect(screen.getAllByTestId('backbone-path')).toHaveLength(3));
    expect(screen.getAllByTestId('backbone-pair')).toHaveLength(3);
    expect(screen.queryByTestId('backbone-path-use')).not.toBeInTheDocument();
    expect(api.findLinkPaths).toHaveBeenCalledTimes(3);
    expect(api.findLinkPaths).toHaveBeenCalledWith('RENC', 'UCSD', { limit: 3 });
    expect(screen.getByText(/FABRIC chooses the route for this network/)).toBeInTheDocument();
  });
});
