'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import * as api from '../api/client';
import type { PublicIpConfigureResult } from '../api/client';
import type { SliceData, SliceNetwork } from '../types/fabric';
import { extNetworkFamily, splitList } from '../utils/extNetwork';
import { Modal } from './Modal';
import '../styles/live-ops-modal.css';

/**
 * Request public IPs on a FABNetv4Ext/FABNetv6Ext network of a live slice and
 * put the granted addresses on the VMs.
 *
 * An Ext network is not reachable from outside until addresses are requested
 * (a slice modify). FABRIC may grant different addresses than asked for, so
 * the dialog only ever shows and configures what the slice reports as granted
 * once it is back in StableOK.
 */
export interface PublicIpModalProps {
  sliceId: string;
  networkName: string;
  onClose: () => void;
  /** Called when the slice changed (request submitted, or back to StableOK). */
  onSliceChanged?: (data: SliceData) => void;
}

const POLL_MS = 8000;
const FAILED_STATES = new Set(['StableError', 'ModifyError', 'Dead', 'Closing']);
// A modify already under way (possibly started before the dialog opened).
const SETTLING_STATES = new Set(['Configuring', 'ModifyOK', 'Modifying', 'Nascent']);

function errorMessage(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export default function PublicIpModal({ sliceId, networkName, onClose, onSliceChanged }: PublicIpModalProps) {
  const [slice, setSlice] = useState<SliceData | null>(null);
  const [loadError, setLoadError] = useState('');
  const [mode, setMode] = useState<'count' | 'addresses'>('count');
  const [count, setCount] = useState('');
  const [addresses, setAddresses] = useState('');
  const [requesting, setRequesting] = useState(false);
  const [requested, setRequested] = useState<string[] | null>(null);
  const [requestError, setRequestError] = useState('');
  const [routes, setRoutes] = useState('');
  const [configuring, setConfiguring] = useState(false);
  const [configResult, setConfigResult] = useState<PublicIpConfigureResult | null>(null);
  const [configError, setConfigError] = useState('');
  const onSliceChangedRef = useRef(onSliceChanged);
  onSliceChangedRef.current = onSliceChanged;

  const network: SliceNetwork | undefined = slice?.networks?.find((n) => n.name === networkName);
  const state = slice?.state || '';
  const ready = state === 'StableOK';
  const failed = FAILED_STATES.has(state);
  const family = extNetworkFamily(network?.type);
  const ifaceCount = network?.interfaces?.length || 0;
  // While a request made here is in flight, the slice still lists the
  // requested addresses; they only count as granted once it is StableOK again.
  const waiting = !ready && !failed && (requested !== null || SETTLING_STATES.has(state));
  const granted = ready ? (network?.public_ips || []) : [];
  // Never default below what the network already holds: a lower total would release addresses.
  const defaultCount = Math.max(1, ifaceCount, network?.public_ips?.length || 0);

  useEffect(() => {
    let cancelled = false;
    api.getSlice(sliceId)
      .then((data) => { if (!cancelled) setSlice(data); })
      .catch((e) => { if (!cancelled) setLoadError(errorMessage(e)); });
    return () => { cancelled = true; };
  }, [sliceId]);

  // Follow the modify until the slice settles.
  useEffect(() => {
    if (!waiting) return;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const data = await api.refreshSlice(sliceId);
        if (cancelled) return;
        setSlice(data);
        if (data.state === 'StableOK' || FAILED_STATES.has(data.state)) {
          onSliceChangedRef.current?.(data);
        }
      } catch {
        // Transient refresh errors are expected mid-modify; keep polling.
      }
    }, POLL_MS);
    return () => { cancelled = true; clearInterval(timer); };
  }, [waiting, sliceId]);

  const handleRequest = useCallback(async () => {
    setRequestError('');
    setConfigResult(null);
    const body: { count?: number; addresses?: string[] } = {};
    if (mode === 'addresses') {
      body.addresses = splitList(addresses);
      if (body.addresses.length === 0) {
        setRequestError('Enter at least one address, or switch to "How many".');
        return;
      }
    } else {
      const n = parseInt(count || String(defaultCount), 10);
      if (!Number.isFinite(n) || n < 1) {
        setRequestError('Enter how many public IPs the network should have.');
        return;
      }
      body.count = n;
    }
    setRequesting(true);
    try {
      const res = await api.requestPublicIps(sliceId, networkName, body);
      if (res.status === 'unchanged') {
        setRequestError(`The network already holds ${res.requested.length} public IP${res.requested.length === 1 ? '' : 's'}; nothing to request. Ask for a higher total to add more.`);
        return;
      }
      setRequested(res.requested);
      setSlice((prev) => {
        if (!prev) return prev;
        const next = { ...prev, state: 'Configuring' };
        onSliceChangedRef.current?.(next);
        return next;
      });
    } catch (e) {
      setRequestError(errorMessage(e));
    } finally {
      setRequesting(false);
    }
  }, [mode, addresses, count, defaultCount, sliceId, networkName]);

  const handleConfigure = useCallback(async () => {
    setConfigError('');
    setConfigResult(null);
    setConfiguring(true);
    try {
      setConfigResult(await api.configurePublicIps(sliceId, networkName, splitList(routes)));
    } catch (e) {
      setConfigError(errorMessage(e));
    } finally {
      setConfiguring(false);
    }
  }, [sliceId, networkName, routes]);

  const substituted = ready && requested
    ? requested.filter((ip) => !granted.includes(ip))
    : [];

  return (
    <Modal
      overlayClassName="toolbar-modal-overlay"
      className="toolbar-modal toolbar-modal-wide"
      onClose={onClose}
      data-testid="public-ip-modal"
      aria-label="Public IPs"
    >
      <h4>Public IPs: {networkName}</h4>
      {loadError && <div className="live-ops-status error">{loadError}</div>}
      {!slice && !loadError && <p>Loading slice…</p>}
      {slice && !network && (
        <div className="live-ops-status error">Network “{networkName}” is not in this slice.</div>
      )}
      {slice && network && !family && (
        <div className="live-ops-status error">
          Public IPs are only available on FABNetv4Ext and FABNetv6Ext networks; this one is {network.type}.
        </div>
      )}
      {slice && network && family && (
        <>
          <dl className="live-ops-facts">
            <dt>Type</dt><dd>{network.type}</dd>
            <dt>Subnet</dt><dd>{network.subnet || '—'}</dd>
            <dt>Gateway</dt><dd>{network.gateway || '—'}</dd>
            <dt>Slice state</dt><dd data-testid="public-ip-slice-state">{state || '—'}</dd>
            <dt>Public IPs</dt>
            <dd className="live-ops-ip-list" data-testid="public-ip-granted">
              {granted.length > 0 ? granted.join(', ') : (waiting ? 'waiting for FABRIC…' : 'none yet')}
            </dd>
          </dl>

          {!ready && !waiting && (
            <div className="live-ops-status error">
              {failed
                ? `The slice is ${state}. Check the slice errors, then try again.`
                : `Public IPs can be requested once the slice is StableOK (it is ${state || 'not provisioned'}).`}
            </div>
          )}

          <div className="live-ops-section">
            <h5>1. Request public IPs</h5>
            <div className="live-ops-choice">
              <label>
                <input type="radio" name="public-ip-mode" checked={mode === 'count'} onChange={() => setMode('count')} />
                How many
              </label>
              <label>
                <input type="radio" name="public-ip-mode" checked={mode === 'addresses'} onChange={() => setMode('addresses')} />
                Specific addresses
              </label>
            </div>
            <div className="live-ops-row">
              {mode === 'count' ? (
                <input
                  type="number"
                  min={1}
                  max={16}
                  className="toolbar-modal-input"
                  aria-label="Number of public IPs"
                  data-testid="public-ip-count"
                  placeholder={String(defaultCount)}
                  value={count}
                  onChange={(e) => setCount(e.target.value)}
                />
              ) : (
                <input
                  type="text"
                  className="toolbar-modal-input"
                  aria-label="Addresses to request"
                  data-testid="public-ip-addresses"
                  placeholder={family === 'ipv4' ? 'e.g. 23.134.233.66, 23.134.233.67' : 'e.g. 2602:fcfb:1d:3::2'}
                  value={addresses}
                  onChange={(e) => setAddresses(e.target.value)}
                />
              )}
              <button
                className="primary"
                data-testid="public-ip-request"
                onClick={handleRequest}
                disabled={!ready || requesting || waiting}
              >
                {requesting ? 'Requesting…' : 'Request'}
              </button>
            </div>
            <p className="live-ops-hint">
              {mode === 'count'
                ? 'Total the network should hold; addresses it already has are always kept. One per VM interface is typical.'
                : 'This list replaces the current one: a granted address you leave out is released.'}
              {' '}This modifies the slice, which takes a minute or two.
            </p>
            {requestError && <div className="live-ops-status error" data-testid="public-ip-request-error">{requestError}</div>}
            {waiting && (
              <div className="live-ops-status pending" data-testid="public-ip-waiting">
                {requested ? `Requested ${requested.join(', ')}. ` : ''}FABRIC is modifying the slice ({state}); the
                granted addresses appear here when it is StableOK again.
              </div>
            )}
            {substituted.length > 0 && (
              <div className="live-ops-status pending">
                FABRIC granted different addresses than requested ({substituted.join(', ')} not granted, usually
                because another slice holds them). Use the granted ones above.
              </div>
            )}
          </div>

          <div className="live-ops-section">
            <h5>2. Configure on the VMs</h5>
            <div className="live-ops-row">
              <input
                type="text"
                className="toolbar-modal-input"
                aria-label="Routes through this network"
                data-testid="public-ip-routes"
                placeholder={family === 'ipv4' ? 'Routes (optional): 8.8.8.0/24, default' : 'Routes (optional): 2605:d9c0:2:10::/64'}
                value={routes}
                onChange={(e) => setRoutes(e.target.value)}
              />
              <button
                className="primary"
                data-testid="public-ip-configure"
                onClick={handleConfigure}
                disabled={!ready || granted.length === 0 || configuring}
              >
                {configuring ? 'Configuring…' : 'Configure'}
              </button>
            </div>
            <p className="live-ops-hint">
              Puts one granted address on each VM interface of this network ({ifaceCount} interface{ifaceCount === 1 ? '' : 's'})
              and adds the routes you list through the gateway, using NetworkManager or netplan so the settings survive a
              reboot. The management route is never replaced: when the VM already has a default route, “default” only
              applies to traffic from the public address (policy routing), so SSH keeps working.
            </p>
            {configError && <div className="live-ops-status error" data-testid="public-ip-configure-error">{configError}</div>}
            {configResult && (
              <ul className="live-ops-results" data-testid="public-ip-configure-result">
                {configResult.assignments.map((a) => (
                  <li key={`a-${a.node}-${a.interface}`}>
                    <span className={`mark ${a.ok ? 'ok' : 'fail'}`}>{a.ok ? '✓' : '✕'}</span>
                    <span>
                      {a.node}: {a.ip}/{a.prefixlen} on {a.device}
                      {a.ok && a.backend ? (
                        <span className="detail">
                          {' '}({a.persistent ? `${a.backend}, persistent` : 'ip commands, lost on reboot'})
                        </span>
                      ) : null}
                      {a.mgmt_restored ? <span className="detail"> (management route was restored)</span> : null}
                      {a.warning ? <span className="detail"> ({a.warning})</span> : null}
                      {!a.ok && a.error ? <span className="detail"> ({a.error})</span> : null}
                    </span>
                  </li>
                ))}
                {configResult.routes.map((r) => (
                  <li key={`r-${r.node}-${r.interface}-${r.destination}`}>
                    <span className={`mark ${r.ok ? 'ok' : 'fail'}`}>{r.ok ? '✓' : '✕'}</span>
                    <span>
                      {r.node}: route {r.destination} via {r.gateway || configResult.gateway}
                      {r.ok && r.policy_table ? (
                        <span className="detail" title={r.note}> (for traffic from the public address; management route kept)</span>
                      ) : null}
                      {!r.ok && r.error ? <span className="detail"> ({r.error})</span> : null}
                    </span>
                  </li>
                ))}
                {configResult.skipped.map((s) => (
                  <li key={`s-${s.node}-${s.interface}`}>
                    <span className="mark fail">–</span>
                    <span>
                      {s.node || s.interface}: skipped
                      <span className="detail">
                        {' '}({s.reason === 'no-public-ip-left' ? 'no public IP left; request more' : s.reason})
                      </span>
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      )}
      <div className="toolbar-modal-actions">
        <button onClick={onClose} data-testid="public-ip-close">Close</button>
      </div>
    </Modal>
  );
}
