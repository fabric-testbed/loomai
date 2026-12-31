import { useState } from 'react';
import * as api from '../api/client';

/**
 * One model provider's API key: its own Save, Test and Remove, so a key never
 * waits for the page-wide Save. The stored key is write-only (the server only
 * reports whether one is set), so the field starts empty and shows a
 * placeholder when a key is saved.
 *
 * - Save cleans and checks the key with the provider first; a key the
 *   provider rejects is not stored, and the reason is shown here.
 * - Test tries the key in the field if there is one, otherwise the stored key.
 * - After any change the parent reloads status and the model list (onChanged).
 *
 * Kept a top-level component on purpose: defined inside the settings view it
 * was remounted on every render, which swallowed clicks.
 */
export interface AiKeyCardProps {
  provider: api.AiKeyProvider;
  title: string;
  description: React.ReactNode;
  configured: boolean;
  /** Shown next to "Configured", e.g. "expires Jan 25, 2027" */
  detail?: string;
  /** The stored key has expired: show it as a problem, not as configured */
  expired?: boolean;
  /** Extra actions for this provider (Create token, a link to get one) */
  extra?: React.ReactNode;
  onChanged: () => Promise<void> | void;
}

type Note = { text: string; ok: boolean } | null;

export default function AiKeyCard({
  provider, title, description, configured, detail, expired, extra, onChanged,
}: AiKeyCardProps) {
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState<'' | 'save' | 'test' | 'remove'>('');
  const [note, setNote] = useState<Note>(null);
  const [offerForce, setOfferForce] = useState(false);
  const testKey = provider === 'fabric' ? 'ai_server' : 'nrp_server';

  const save = async (force = false) => {
    if (!value.trim()) return;
    setBusy('save');
    setNote(null);
    setOfferForce(false);
    try {
      const r = await api.saveAiKey(provider, value, force);
      setValue('');
      setNote({ text: `Saved. ${r.message}`, ok: r.checked });
      await onChanged();
    } catch (e: any) {
      const text = e?.message || 'Could not save the key';
      setNote({ text, ok: false });
      // The provider could not be reached (not a rejection): allow storing it unchecked
      setOfferForce(/not saved/.test(text));
    } finally {
      setBusy('');
    }
  };

  const test = async () => {
    setBusy('test');
    setNote(null);
    try {
      const r = await api.testSetting(testKey, value.trim() ? { api_key: value } : undefined);
      const which = value.trim() ? 'The key in the field' : 'The saved key';
      setNote({ text: `${which}: ${r.message}`, ok: !!r.ok });
    } catch (e: any) {
      setNote({ text: e?.message || 'Test failed', ok: false });
    } finally {
      setBusy('');
    }
  };

  const remove = async () => {
    setBusy('remove');
    setNote(null);
    try {
      await api.removeAiKey(provider);
      setNote({ text: 'Key removed', ok: true });
      await onChanged();
    } catch (e: any) {
      setNote({ text: e?.message || 'Could not remove the key', ok: false });
    } finally {
      setBusy('');
    }
  };

  const status = !configured
    ? <span className="ai-key-status ai-key-unset">Not set</span>
    : expired
      ? <span className="ai-key-status ai-key-bad">{'⚠'} Expired{detail ? ` ${detail}` : ''}</span>
      : <span className="ai-key-status ai-key-ok">{'✓'} Configured{detail ? ` · ${detail}` : ''}</span>;

  return (
    <div className="configure-section ai-key-card" data-testid={`ai-key-card-${provider}`}>
      <div className="ai-key-header">
        <h3>{title}</h3>
        {status}
      </div>
      <p>{description}</p>
      <div className="ai-key-row">
        <input
          type="password"
          value={value}
          autoComplete="off"
          spellCheck={false}
          data-testid={`ai-key-input-${provider}`}
          onChange={(e) => { setValue(e.target.value); setOfferForce(false); }}
          onKeyDown={(e) => { if (e.key === 'Enter') save(); }}
          placeholder={configured ? '•••••••• saved — paste a new key to replace it' : 'Paste an API key'}
        />
        <button
          className="btn-sm primary ai-key-btn"
          data-testid={`ai-key-save-${provider}`}
          disabled={!value.trim() || !!busy}
          onClick={() => save()}
        >
          {busy === 'save' ? 'Checking…' : 'Save'}
        </button>
        <button
          className="btn-sm ai-key-btn"
          data-testid={`ai-key-test-${provider}`}
          disabled={!!busy || (!configured && !value.trim())}
          title={value.trim() ? 'Test the key in the field' : 'Test the saved key'}
          onClick={test}
        >
          {busy === 'test' ? 'Testing…' : 'Test'}
        </button>
        {configured && (
          <button
            className="btn-sm danger ai-key-btn"
            data-testid={`ai-key-remove-${provider}`}
            disabled={!!busy}
            onClick={remove}
          >
            {busy === 'remove' ? 'Removing…' : 'Remove'}
          </button>
        )}
      </div>
      {extra && <div className="ai-key-extra">{extra}</div>}
      {note && (
        <p className={`ai-key-note ${note.ok ? 'ai-key-ok' : 'ai-key-bad'}`} data-testid={`ai-key-note-${provider}`}>
          {note.text}
          {offerForce && (
            <> {' '}<button className="ai-key-link" onClick={() => save(true)}>Save anyway</button></>
          )}
        </p>
      )}
    </div>
  );
}
