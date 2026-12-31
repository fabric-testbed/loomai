'use client';
/**
 * The assistant's conversation menu: the current conversation's title, a list
 * of the others (switch, rename, delete) and "New chat".
 *
 * State lives in AIChatPanel; this component only renders it and reports what
 * the user picked. Conversations are saved per id in this browser and, once a
 * message is sent, on the backend (app/routes/chat_history.py).
 */
import React, { useEffect, useRef, useState } from 'react';

export interface ConversationMeta {
  id: string;
  name: string;
  createdAt: number;
  /** Last activity, epoch ms (absent for conversations created before this field). */
  updatedAt?: number;
  /** Where the name came from: the user, the first message, or nowhere yet. */
  titleSource?: 'user' | 'auto';
}

export const NEW_CHAT_NAME = 'New chat';
const TITLE_MAX = 60;

/** A title from the first message: one line, at most 60 characters. */
export function titleFromText(text: string): string {
  const flat = text.split(/\s+/).filter(Boolean).join(' ');
  return flat.length <= TITLE_MAX ? flat : `${flat.slice(0, TITLE_MAX - 1).trimEnd()}…`;
}

/** "just now", "5 min ago", "3 h ago", then the date. */
export function relativeTime(ms: number | undefined, now = Date.now()): string {
  if (!ms) return '';
  const diff = Math.max(0, now - ms);
  const min = Math.floor(diff / 60000);
  if (min < 1) return 'just now';
  if (min < 60) return `${min} min ago`;
  const h = Math.floor(min / 60);
  if (h < 24) return `${h} h ago`;
  return new Date(ms).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

export function sortConversations(convs: ConversationMeta[]): ConversationMeta[] {
  return [...convs].sort((a, b) => (b.updatedAt || b.createdAt) - (a.updatedAt || a.createdAt));
}

export function ConversationMenu({ conversations, activeId, disabled, onSwitch, onNew, onRename, onDelete }: {
  conversations: ConversationMeta[];
  activeId: string;
  /** True while a reply streams: switching, new and delete wait for it. */
  disabled?: boolean;
  onSwitch: (id: string) => void;
  onNew: () => void;
  onRename: (id: string, name: string) => void;
  onDelete: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const active = conversations.find(c => c.id === activeId);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { setOpen(false); setEditing(null); setConfirmDelete(null); }
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  useEffect(() => { if (!open) { setEditing(null); setConfirmDelete(null); } }, [open]);

  const commitRename = (id: string) => {
    onRename(id, draft);
    setEditing(null);
  };

  return (
    <div className="ai-chat-conv" ref={wrapRef}>
      <button
        className="ai-chat-conv-current"
        onClick={() => setOpen(o => !o)}
        onMouseDown={e => e.stopPropagation()}
        aria-haspopup="listbox"
        aria-expanded={open}
        title="Your conversations"
        data-testid="ai-chat-conv-current"
      >
        <span className="ai-chat-conv-current-name">{active?.name || NEW_CHAT_NAME}</span>
        <span aria-hidden="true">{open ? '▴' : '▾'}</span>
      </button>
      <button
        className="ai-chat-conv-new"
        onClick={() => { onNew(); setOpen(false); }}
        onMouseDown={e => e.stopPropagation()}
        disabled={disabled}
        title={disabled ? 'Wait for the reply to finish' : 'New chat'}
        aria-label="New chat"
        data-testid="ai-chat-conv-new"
      >
        +
      </button>
      {open && (
        <div className="ai-chat-conv-menu" role="listbox" aria-label="Conversations" data-testid="ai-chat-conv-menu"
          onMouseDown={e => e.stopPropagation()}>
          {disabled && <div className="ai-chat-conv-note">Switching waits until the reply finishes.</div>}
          {sortConversations(conversations).map(c => {
            const selected = c.id === activeId;
            if (editing === c.id) {
              return (
                <div key={c.id} className="ai-chat-conv-row editing">
                  <input
                    className="ai-chat-conv-input"
                    value={draft}
                    autoFocus
                    maxLength={120}
                    aria-label="Conversation name"
                    onChange={e => setDraft(e.target.value)}
                    onKeyDown={e => {
                      if (e.key === 'Enter') { e.preventDefault(); commitRename(c.id); }
                      if (e.key === 'Escape') { e.stopPropagation(); setEditing(null); }
                    }}
                    onBlur={() => commitRename(c.id)}
                    data-testid="ai-chat-conv-rename-input"
                  />
                </div>
              );
            }
            if (confirmDelete === c.id) {
              return (
                <div key={c.id} className="ai-chat-conv-row confirming" data-testid="ai-chat-conv-confirm">
                  <span className="ai-chat-conv-confirm-text">Delete &ldquo;{c.name}&rdquo;?</span>
                  <button className="ai-chat-conv-danger" onClick={() => { onDelete(c.id); setConfirmDelete(null); }}
                    data-testid="ai-chat-conv-confirm-delete">Delete</button>
                  <button className="ai-chat-conv-plain" onClick={() => setConfirmDelete(null)}>Keep</button>
                </div>
              );
            }
            return (
              <div key={c.id} className={`ai-chat-conv-row${selected ? ' selected' : ''}`}>
                <button
                  className="ai-chat-conv-pick"
                  role="option"
                  aria-selected={selected}
                  disabled={disabled && !selected}
                  onClick={() => { if (!selected) onSwitch(c.id); setOpen(false); }}
                  data-testid={`ai-chat-conv-${c.id}`}
                >
                  <span className="ai-chat-conv-name">{c.name}</span>
                  <span className="ai-chat-conv-time">{relativeTime(c.updatedAt || c.createdAt)}</span>
                </button>
                <button className="ai-chat-conv-icon" title="Rename" aria-label={`Rename ${c.name}`}
                  onClick={() => { setDraft(c.name); setEditing(c.id); }} data-testid={`ai-chat-conv-rename-${c.id}`}>
                  {'✎'}
                </button>
                <button className="ai-chat-conv-icon" title="Delete" aria-label={`Delete ${c.name}`}
                  disabled={disabled} onClick={() => setConfirmDelete(c.id)} data-testid={`ai-chat-conv-delete-${c.id}`}>
                  {'✕'}
                </button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
