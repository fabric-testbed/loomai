'use client';

import React, { useCallback, useState } from 'react';
import * as api from '../api/client';
import type { SliverKeyInfo, SshKeyUpdateResult } from '../api/client';
import { Modal } from './Modal';
import '../styles/live-ops-modal.css';

/**
 * Give another user SSH access to a slice's VMs by adding their public key
 * (or take it away again). The key is either one of their sliver keys from
 * the FABRIC portal, found by email, or a pasted public key.
 */
export interface SshKeyModalProps {
  sliceId: string;
  sliceName: string;
  /** VMs to change; empty means every VM in the slice. */
  nodeNames: string[];
  onClose: () => void;
}

function errorMessage(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export default function SshKeyModal({ sliceId, sliceName, nodeNames, onClose }: SshKeyModalProps) {
  const [source, setSource] = useState<'portal' | 'paste'>('portal');
  const [email, setEmail] = useState('');
  const [keys, setKeys] = useState<SliverKeyInfo[] | null>(null);
  const [keyName, setKeyName] = useState('');
  const [lookingUp, setLookingUp] = useState(false);
  const [lookupError, setLookupError] = useState('');
  const [publicKey, setPublicKey] = useState('');
  const [busy, setBusy] = useState<'add' | 'remove' | null>(null);
  const [result, setResult] = useState<SshKeyUpdateResult | null>(null);
  const [error, setError] = useState('');

  const target = nodeNames.length === 0
    ? `every VM in ${sliceName}`
    : nodeNames.length === 1 ? `VM ${nodeNames[0]}` : `${nodeNames.length} VMs (${nodeNames.join(', ')})`;

  const handleLookup = useCallback(async () => {
    setLookupError('');
    setKeys(null);
    setKeyName('');
    setLookingUp(true);
    try {
      const res = await api.listSliverKeys(email.trim());
      setKeys(res.keys);
      if (res.keys.length > 0) setKeyName(res.keys[0].name);
    } catch (e) {
      setLookupError(errorMessage(e));
    } finally {
      setLookingUp(false);
    }
  }, [email]);

  const canSubmit = source === 'portal' ? !!keyName : !!publicKey.trim();

  const handleSubmit = useCallback(async (remove: boolean) => {
    setError('');
    setResult(null);
    setBusy(remove ? 'remove' : 'add');
    try {
      const body = source === 'portal'
        ? { nodes: nodeNames, sliver_key_name: keyName, email: email.trim(), remove }
        : { nodes: nodeNames, public_key: publicKey.trim(), remove };
      setResult(await api.updateSliceSshKeys(sliceId, body));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  }, [source, nodeNames, keyName, email, publicKey, sliceId]);

  return (
    <Modal
      overlayClassName="toolbar-modal-overlay"
      className="toolbar-modal toolbar-modal-wide"
      onClose={busy ? undefined : onClose}
      data-testid="ssh-key-modal"
      aria-label="SSH key access"
    >
      <h4>SSH key access</h4>
      <p>
        Add a public key to <strong data-testid="ssh-key-target">{target}</strong> so its owner can log in,
        or remove one that was added earlier.
      </p>

      <div className="live-ops-choice">
        <label>
          <input type="radio" name="ssh-key-source" checked={source === 'portal'} onChange={() => setSource('portal')} />
          FABRIC portal key
        </label>
        <label>
          <input type="radio" name="ssh-key-source" checked={source === 'paste'} onChange={() => setSource('paste')} />
          Paste a public key
        </label>
      </div>

      {source === 'portal' ? (
        <>
          <label className="toolbar-modal-label" htmlFor="ssh-key-email">Collaborator’s FABRIC email</label>
          <div className="live-ops-row">
            <input
              id="ssh-key-email"
              type="email"
              className="toolbar-modal-input"
              data-testid="ssh-key-email"
              placeholder="Leave empty for your own keys"
              value={email}
              onChange={(e) => { setEmail(e.target.value); setKeys(null); setKeyName(''); }}
              onKeyDown={(e) => { if (e.key === 'Enter') handleLookup(); }}
              autoFocus
            />
            <button onClick={handleLookup} disabled={lookingUp} data-testid="ssh-key-lookup">
              {lookingUp ? 'Looking up…' : 'Find keys'}
            </button>
          </div>
          {lookupError && <div className="live-ops-status error" data-testid="ssh-key-lookup-error">{lookupError}</div>}
          {keys && keys.length === 0 && (
            <div className="live-ops-status error" data-testid="ssh-key-no-keys">
              No sliver keys are registered in the FABRIC portal for {email.trim() || 'your account'}. Ask them to
              add one under Experiments → SSH Keys, or paste their public key instead.
            </div>
          )}
          {keys && keys.length > 0 && (
            <>
              <label className="toolbar-modal-label" htmlFor="ssh-key-name">Sliver key</label>
              <select
                id="ssh-key-name"
                className="toolbar-modal-input"
                data-testid="ssh-key-name"
                value={keyName}
                onChange={(e) => setKeyName(e.target.value)}
              >
                {keys.map((k) => (
                  <option key={`${k.name}-${k.fingerprint}`} value={k.name}>
                    {k.name}{k.type ? ` (${k.type})` : ''}{k.fingerprint ? ` · ${k.fingerprint}` : ''}
                  </option>
                ))}
              </select>
            </>
          )}
        </>
      ) : (
        <>
          <label className="toolbar-modal-label" htmlFor="ssh-key-public">Public key</label>
          <textarea
            id="ssh-key-public"
            className="toolbar-modal-input"
            data-testid="ssh-key-public"
            placeholder="ecdsa-sha2-nistp256 AAAA… (the single line from the .pub file)"
            rows={3}
            style={{ resize: 'vertical', fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace' }}
            value={publicKey}
            onChange={(e) => setPublicKey(e.target.value)}
          />
          <p className="live-ops-hint">Never paste a private key here; only the public half is needed.</p>
        </>
      )}

      {error && <div className="live-ops-status error" data-testid="ssh-key-error">{error}</div>}
      {result && (
        <>
          <div className={`live-ops-status ${result.status === 'ok' ? 'ok' : 'error'}`} data-testid="ssh-key-result">
            {result.status === 'ok'
              ? `Key ${result.operation === 'add' ? 'added to' : 'removed from'} ${result.results.length} VM${result.results.length === 1 ? '' : 's'}.`
              : `Key ${result.operation} ${result.status === 'partial' ? 'worked on some VMs only' : 'failed'}.`}
          </div>
          <ul className="live-ops-results">
            {result.results.map((r) => (
              <li key={r.node}>
                <span className={`mark ${r.ok ? 'ok' : 'fail'}`}>{r.ok ? '✓' : '✕'}</span>
                <span>{r.node}{!r.ok && r.error ? <span className="detail"> ({r.error})</span> : null}</span>
              </li>
            ))}
          </ul>
        </>
      )}

      <div className="toolbar-modal-actions">
        <button onClick={onClose} disabled={!!busy} data-testid="ssh-key-close">Close</button>
        <button
          className="danger"
          onClick={() => handleSubmit(true)}
          disabled={!canSubmit || !!busy}
          data-testid="ssh-key-remove"
        >
          {busy === 'remove' ? 'Removing…' : 'Remove key'}
        </button>
        <button
          className="success"
          onClick={() => handleSubmit(false)}
          disabled={!canSubmit || !!busy}
          data-testid="ssh-key-add"
        >
          {busy === 'add' ? 'Adding…' : 'Add key'}
        </button>
      </div>
    </Modal>
  );
}
