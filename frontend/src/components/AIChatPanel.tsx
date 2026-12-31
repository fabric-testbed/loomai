'use client';
import InAppSelect from './InAppSelect';
import React, { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { cleanAnswer } from '../utils/chatAnswer';
import { getAiModels, getDefaultModel, setDefaultModel as apiSetDefaultModel, refreshAiModels, getChatAgents, streamChat, stopChatStream, getConfig, getModelCapabilities, sendChatFeedback, sendChatGiveUp, getChatCaptureStatus, listChatSessions, getChatSession, renameChatSession, deleteChatSession } from '../api/client';
import type { AIModelCapabilities, ChatAgent, GiveUpTag, ToolGateDecision } from '../api/client';
import '../styles/ai-chat-panel.css';
import { assetUrl } from '../utils/assetUrl';
import { Modal } from './Modal';
import { GateChip, GuideOffer, ModeBar, usePolicyMode } from './AssistantProtection';
import { ApprovalButtons, ScopeTag, StatusChip, StepDetails, stepIcon, stepState } from './ToolStep';
import type { ToolScope, ToolStatus } from '../api/client';
import { ConversationMenu, NEW_CHAT_NAME, sortConversations, titleFromText } from './ChatConversations';
import type { ConversationMeta } from './ChatConversations';
import { ASSISTANT_DRAFT_EVENT, ensureEpisodeForChat, linkTurnToEpisode, takePendingDraft } from '../utils/assistantHandoff';

const VISIBLE_TOOL_COUNT = 3;

const MARKDOWN_PLUGINS = [remarkGfm];
/** Wide tables scroll inside the bubble instead of widening the panel. */
const MARKDOWN_COMPONENTS = {
  table: ({ node: _node, ...props }: React.ComponentPropsWithoutRef<'table'> & { node?: unknown }) => (
    <div className="ai-chat-table-wrap"><table {...props} /></div>
  ),
};

interface ToolCall {
  name: string;
  arguments: Record<string, unknown>;
  /** What the policy gate decided for this call (absent from older backends). */
  gate?: ToolGateDecision;
  /** The model's own account of why it made the call (shown labelled as such). */
  reason?: string;
  /** Where the call acts, and the FABlib for it: built by the backend (app/tool_steps.py). */
  scope?: ToolScope;
  code?: string;
  result?: string;
  status?: ToolStatus;
  summary?: string;
  /** Set when the user opens or closes the step; unset follows "Explain every step". */
  expanded?: boolean;
}

interface ChatMessage {
  role: 'user' | 'assistant' | 'tool-activity';
  content: string;
  toolCalls?: ToolCall[];
  /** Client-generated id of an assistant message: the key its rating is stored under. */
  id?: string;
  /** Langfuse trace id for this turn, sent by the backend when capture is configured. */
  traceId?: string;
  /** The user's current thumbs rating for this turn (absent = not rated / cleared). */
  feedback?: 1 | -1;
  /** Model and agent that produced this reply (the pickers may change later). */
  model?: string;
  agent?: string;
}

/** A stopped or failed turn the user may tag (wrong direction / too slow / error / other). */
export interface GiveUpState {
  reason: 'stop' | 'error';
  requestId: string;
  model: string;
  agent: string;
  conversationId?: string;
}

export const GIVE_UP_TAGS: Array<{ tag: GiveUpTag; label: string }> = [
  { tag: 'wrong_direction', label: 'Wrong direction' },
  { tag: 'too_slow', label: 'Too slow' },
  { tag: 'error', label: 'Error' },
  { tag: 'other', label: 'Other' },
];

const RATING_COMMENT_MAX = 4000;

/** Id for a new assistant message; matches the backend's [A-Za-z0-9_-]{8,80}. */
export function newMessageId(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return `m-${crypto.randomUUID()}`;
  } catch { /* fall through */ }
  return `m-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

/**
 * Per-message request chains, so quick clicks on the same reply reach the
 * server in the order they were made (👍 then un-rate must not land as un-rate
 * then 👍). Module-level because a rating outlives one mount of the panel.
 */
const ratingQueue = new Map<string, Promise<unknown>>();
/** Bumped per click; a failure reverts only if no later click superseded it. */
const ratingSeq = new Map<string, number>();

export function enqueueRating<T>(messageId: string, run: () => Promise<T>): Promise<T> {
  const prev = ratingQueue.get(messageId) ?? Promise.resolve();
  const next = prev.catch(() => undefined).then(run);
  ratingQueue.set(messageId, next);
  void next.catch(() => undefined).finally(() => {
    if (ratingQueue.get(messageId) === next) ratingQueue.delete(messageId);
  });
  return next;
}

// ---------------------------------------------------------------------------
// Module-level persistent chat store — survives component unmount/remount
// ---------------------------------------------------------------------------

interface ChatStore {
  messages: ChatMessage[];
  selectedModel: string;
  selectedAgent: string;
  streaming: boolean;
  error: string;
  abortController: AbortController | null;
  requestId: string;
  didMutate: boolean;
  /** Mounted component registers a listener to receive updates */
  listener: (() => void) | null;
  /** Queued onSliceChanged callback from component props */
  pendingSliceRefresh: boolean;
  /** Tool limit was reached — show Continue button */
  toolLimitReached: boolean;
  /** Epoch ms when the current stream started; null when not streaming */
  streamStartTime: number | null;
  /** A stopped/failed turn awaiting an optional give-up tag. */
  giveUp: GiveUpState | null;
  /** Model/agent of the running stream (for the give-up row). */
  streamModel: string;
  streamAgent: string;
}

const _stores = new Map<string, ChatStore>();

/** For tests: forget every conversation held in memory. */
export function _resetChatStoresForTests() { _stores.clear(); }

function getStore(id: string): ChatStore {
  let s = _stores.get(id);
  if (!s) {
    // Restore messages from localStorage if available
    let savedMessages: ChatMessage[] = [];
    try {
      const saved = localStorage.getItem(`loomai-chat-${id}`);
      if (saved) savedMessages = JSON.parse(saved);
    } catch { /* ignore */ }

    // Restore saved model preference
    let savedModel = '';
    try {
      savedModel = localStorage.getItem('loomai-chat-selected-model') || '';
    } catch { /* ignore */ }

    s = {
      messages: savedMessages, selectedModel: savedModel, selectedAgent: '',
      streaming: false, error: '', abortController: null,
      requestId: '', didMutate: false, listener: null,
      pendingSliceRefresh: false, toolLimitReached: false,
      streamStartTime: null, giveUp: null, streamModel: '', streamAgent: '',
    };
    _stores.set(id, s);
  }
  return s;
}

function _persistMessages(id: string, messages: ChatMessage[]) {
  try {
    // Keep last 50 messages to avoid bloating localStorage
    const toSave = messages.slice(-50).map(m => {
      const out: ChatMessage = { role: m.role, content: m.content };
      // Keep what the rating needs so thumbs survive a reload.
      if (m.id) out.id = m.id;
      if (m.traceId) out.traceId = m.traceId;
      if (m.feedback) out.feedback = m.feedback;
      if (m.model) out.model = m.model;
      if (m.agent) out.agent = m.agent;
      return out;
    });
    localStorage.setItem(`loomai-chat-${id}`, JSON.stringify(toSave));
  } catch { /* storage full or unavailable */ }
}

// ---------------------------------------------------------------------------
// Conversation list management (persisted to localStorage)
// ---------------------------------------------------------------------------

const CONV_LIST_KEY = 'loomai-conversations';
const ACTIVE_CONV_KEY = 'loomai-active-conversation';

function _loadConversations(): ConversationMeta[] {
  try {
    const raw = localStorage.getItem(CONV_LIST_KEY);
    return raw ? JSON.parse(raw) : [];
  } catch { return []; }
}

function _saveConversations(convs: ConversationMeta[]) {
  try { localStorage.setItem(CONV_LIST_KEY, JSON.stringify(convs)); } catch { /* ignore */ }
}

function _getActiveConvId(): string {
  try { return localStorage.getItem(ACTIVE_CONV_KEY) || ''; } catch { return ''; }
}

function _setActiveConvId(id: string) {
  try { localStorage.setItem(ACTIVE_CONV_KEY, id); } catch { /* ignore */ }
}

function _ensureDefaultConversation(): { convs: ConversationMeta[]; activeId: string } {
  let convs = _loadConversations();
  let activeId = _getActiveConvId();
  if (convs.length === 0) {
    const defaultConv: ConversationMeta = { id: 'default', name: NEW_CHAT_NAME, createdAt: Date.now() };
    convs = [defaultConv];
    activeId = 'default';
    _saveConversations(convs);
    _setActiveConvId(activeId);
  }
  if (!activeId || !convs.find(c => c.id === activeId)) {
    activeId = convs[0].id;
    _setActiveConvId(activeId);
  }
  return { convs, activeId };
}

const MUTATING_TOOLS = new Set([
  'create_slice', 'add_node', 'add_component', 'add_network',
  'submit_slice', 'delete_slice', 'renew_slice', 'load_template',
  'save_as_template', 'remove_node', 'remove_network',
]);

/** Format elapsed ms as "M:SS" (or "H:MM:SS" for long sessions) for the progress strip. */
function formatElapsed(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(s / 3600);
  const mm = Math.floor((s % 3600) / 60);
  const ss = s % 60;
  if (h > 0) return `${h}:${mm.toString().padStart(2, '0')}:${ss.toString().padStart(2, '0')}`;
  return `${mm}:${ss.toString().padStart(2, '0')}`;
}

/** Run a chat stream at the module level — continues even if component unmounts */
async function runModuleStream(
  storeId: string,
  apiMessages: Array<{ role: string; content: string }>,
  model: string,
  agent: string,
  sliceContext: string | undefined,
) {
  const store = getStore(storeId);
  const reqId = `chat-${Date.now()}`;
  const controller = new AbortController();

  store.streaming = true;
  store.error = '';
  store.abortController = controller;
  store.requestId = reqId;
  store.didMutate = false;
  store.pendingSliceRefresh = false;
  store.streamStartTime = Date.now();
  store.giveUp = null;
  store.streamModel = model;
  store.streamAgent = agent;

  // Add empty assistant message to stream into
  store.messages = [...store.messages, { role: 'assistant' as const, content: '', toolCalls: [], id: newMessageId(), model, agent }];
  store.listener?.();

  let currentToolCalls: ToolCall[] = [];

  try {
    for await (const chunk of streamChat(apiMessages, model, {
      agent: agent || undefined,
      sliceContext,
      requestId: reqId,
      conversationId: storeId,
      signal: controller.signal,
    })) {
      if (chunk.error) {
        store.error = chunk.error;
        store.giveUp = { reason: 'error', requestId: reqId, model, agent, conversationId: storeId };
        const last = store.messages[store.messages.length - 1];
        if (last?.role === 'assistant' && !last.content && (!last.toolCalls || last.toolCalls.length === 0)) {
          store.messages = store.messages.slice(0, -1);
        }
        store.listener?.();
        break;
      }

      // Langfuse trace id for this turn (enables thumbs feedback)
      if ((chunk as any).capture) {
        const traceId = (chunk as any).capture.trace_id as string | undefined;
        const msgs = [...store.messages];
        const last = msgs[msgs.length - 1];
        if (traceId && last?.role === 'assistant') {
          msgs[msgs.length - 1] = { ...last, traceId };
          store.messages = msgs;
          store.listener?.();
        }
        linkTurnToEpisode(traceId);
        continue;
      }

      // Tool call notification
      if ((chunk as any).tool_call) {
        const tc = (chunk as any).tool_call;
        currentToolCalls = [...currentToolCalls, { name: tc.name, arguments: tc.arguments, gate: tc.gate, reason: tc.reason, scope: tc.scope, code: tc.code }];
        if (MUTATING_TOOLS.has(tc.name)) store.didMutate = true;
        const msgs = [...store.messages];
        const last = msgs[msgs.length - 1];
        if (last?.role === 'assistant') {
          msgs[msgs.length - 1] = { ...last, toolCalls: [...currentToolCalls] };
        }
        store.messages = msgs;
        store.listener?.();
        continue;
      }

      // Tool result notification
      if ((chunk as any).tool_result) {
        const tr = (chunk as any).tool_result;
        currentToolCalls = currentToolCalls.map(tc =>
          tc.name === tr.name && !tc.result ? { ...tc, result: tr.result, summary: tr.summary, status: tr.status } : tc
        );
        const msgs = [...store.messages];
        const last = msgs[msgs.length - 1];
        if (last?.role === 'assistant') {
          msgs[msgs.length - 1] = { ...last, toolCalls: [...currentToolCalls] };
        }
        store.messages = msgs;
        store.listener?.();
        continue;
      }

      // Regular content
      if (chunk.content) {
        const msgs = [...store.messages];
        const last = msgs[msgs.length - 1];
        if (last?.role === 'assistant') {
          msgs[msgs.length - 1] = { ...last, content: last.content + chunk.content };
        }
        store.messages = msgs;
        store.listener?.();
      }

      // Warning (context nearly full, etc.)
      if ((chunk as any).warning) {
        store.messages = [...store.messages, { role: 'system' as any, content: `⚠️ ${(chunk as any).warning}` }];
        store.listener?.();
      }

      // Usage stats (token count, tool calls, duration)
      if ((chunk as any).usage) {
        const u = (chunk as any).usage;
        const msgs = [...store.messages];
        const last = msgs[msgs.length - 1];
        if (last?.role === 'assistant') {
          const usageText = `\n\n---\n*~${u.tokens} tokens, ${u.tool_calls} tool calls, ${(u.duration_ms / 1000).toFixed(1)}s*`;
          msgs[msgs.length - 1] = { ...last, content: last.content + usageText };
          store.messages = msgs;
          store.listener?.();
        }
      }

      // Tool limit reached — flag for Continue button
      if ((chunk as any).tool_limit_reached) {
        store.toolLimitReached = true;
        store.listener?.();
      }

      // Execution progress (LoomAI-side tool execution)
      if ((chunk as any).execution_progress) {
        const msgs = [...store.messages];
        const last = msgs[msgs.length - 1];
        if (last?.role === 'assistant') {
          const progress = `*${(chunk as any).execution_progress}*\n`;
          msgs[msgs.length - 1] = { ...last, content: last.content + progress };
        }
        store.messages = msgs;
        store.listener?.();
      }

      if (chunk.done) break;
    }
  } catch (e: any) {
    if (e.name !== 'AbortError') {
      store.error = e.message || 'Stream failed';
      store.giveUp = { reason: 'error', requestId: reqId, model, agent, conversationId: storeId };
      const last = store.messages[store.messages.length - 1];
      if (last?.role === 'assistant' && !last.content && (!last.toolCalls || last.toolCalls.length === 0)) {
        store.messages = store.messages.slice(0, -1);
      }
      store.listener?.();
    }
  } finally {
    store.streaming = false;
    store.abortController = null;
    store.requestId = '';
    store.streamStartTime = null;
    if (store.didMutate) store.pendingSliceRefresh = true;
    _persistMessages(storeId, store.messages);
    store.listener?.();
  }
}

function stopModuleStream(storeId: string, userStopped = false) {
  const store = getStore(storeId);
  if (userStopped && store.streaming && store.requestId) {
    store.giveUp = { reason: 'stop', requestId: store.requestId, model: store.streamModel, agent: store.streamAgent, conversationId: storeId };
  }
  if (store.abortController) store.abortController.abort();
  if (store.requestId) stopChatStream(store.requestId).catch(() => {});
  store.streaming = false;
  store.abortController = null;
  store.requestId = '';
  store.listener?.();
}

function clearModuleChat(storeId: string) {
  const store = getStore(storeId);
  if (store.streaming) stopModuleStream(storeId);
  store.messages = [];
  store.error = '';
  store.giveUp = null;
  store.listener?.();
}

// ---------------------------------------------------------------------------
// GiveUpRow — one inline, skippable question under a stopped or failed turn
// ---------------------------------------------------------------------------

export function GiveUpRow({ reason, onPick, onClose }: {
  reason: 'stop' | 'error';
  onPick: (tag: GiveUpTag) => void;
  onClose: () => void;
}) {
  const question = reason === 'stop' ? 'Why did you stop it?' : 'What went wrong?';
  return (
    <div className="ai-chat-giveup" role="group" aria-label={question} data-testid="ai-chat-giveup">
      <span className="ai-chat-giveup-question">{question}</span>
      {GIVE_UP_TAGS.map(t => (
        <button key={t.tag} type="button" className="ai-chat-giveup-tag" onClick={() => onPick(t.tag)} data-testid={`ai-chat-giveup-${t.tag}`}>
          {t.label}
        </button>
      ))}
      <button type="button" className="ai-chat-giveup-close" aria-label="Hide this question" title="Hide" onClick={onClose}>{'\u2715'}</button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// ToolCallsView — collapsible tool call list
// ---------------------------------------------------------------------------

function ToolCallsView({ toolCalls, msgIdx, onToggle, onUpdate, isStreaming, explainAll }: {
  toolCalls: ToolCall[];
  msgIdx: number;
  onToggle: (msgIdx: number, toolIdx: number, open: boolean) => void;
  /** Change one step, e.g. its result after the Approve button ran it. */
  onUpdate?: (msgIdx: number, toolIdx: number, patch: Partial<ToolCall>) => void;
  isStreaming: boolean;
  /** "Explain every step" (always on in Guide me): steps open unless the user closed them. */
  explainAll?: boolean;
}) {
  const [showAll, setShowAll] = useState(false);
  const total = toolCalls.length;
  const hiddenCount = total - VISIBLE_TOOL_COUNT;

  // During streaming or when few tools, decide what to show
  const visibleTools = useMemo(() => {
    if (showAll || total <= VISIBLE_TOOL_COUNT) return toolCalls;
    // Show last VISIBLE_TOOL_COUNT tools
    return toolCalls.slice(total - VISIBLE_TOOL_COUNT);
  }, [toolCalls, showAll, total]);

  // Offset for mapping visible indices back to original indices
  const offset = showAll || total <= VISIBLE_TOOL_COUNT ? 0 : total - VISIBLE_TOOL_COUNT;

  return (
    <div className="ai-chat-tools">
      {/* Show "N earlier tools" toggle when collapsed */}
      {!showAll && hiddenCount > 0 && (
        <button className="ai-chat-tools-toggle" onClick={() => setShowAll(true)}>
          {'\u25B6'} {hiddenCount} earlier tool{hiddenCount > 1 ? 's' : ''}{isStreaming ? '' : ` \u2014 click to expand`}
        </button>
      )}
      {/* Show collapse toggle when expanded and there are many tools */}
      {showAll && hiddenCount > 0 && (
        <button className="ai-chat-tools-toggle" onClick={() => setShowAll(false)}>
          {'\u25BC'} Collapse — showing all {total} tools
        </button>
      )}
      {visibleTools.map((tc, vi) => {
        const ti = offset + vi;
        const state = stepState(tc, isStreaming);
        const open = tc.expanded ?? !!explainAll;
        return (
          <div key={ti} className={`ai-chat-tool-card ai-step-${state}${open ? ' open' : ''}`} data-testid="ai-chat-tool-card">
            <button
              className="ai-chat-tool-header"
              onClick={() => onToggle(msgIdx, ti, !open)}
              aria-expanded={open}
            >
              <span className="ai-chat-tool-step">{ti + 1}.</span>
              <span className={`ai-chat-tool-icon ${state}`} aria-hidden="true">{stepIcon(state)}</span>
              <span className={`ai-chat-tool-name${MUTATING_TOOLS.has(tc.name) ? ' mutating' : ''}`}>{tc.name.replace(/_/g, ' ')}</span>
              <ScopeTag scope={tc.scope} />
              {tc.summary && <span className="ai-chat-tool-summary">{'\u2014'} {tc.summary}</span>}
              <span className="ai-step-chips">
                {tc.gate && tc.gate.decision !== 'auto' && <GateChip gate={tc.gate} state={state} />}
                <StatusChip state={state} call={tc} />
              </span>
              <span className="ai-chat-tool-toggle">{open ? '\u25B4' : '\u25BE'}</span>
            </button>
            {state === 'waiting' && onUpdate && (
              <ApprovalButtons call={tc} onDone={patch => onUpdate(msgIdx, ti, patch)} />
            )}
            {open && <StepDetails call={tc} />}
          </div>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

interface AIChatPanelProps {
  onCollapse: () => void;
  dragHandleProps?: Record<string, unknown>;
  panelIcon?: string;
  sliceContext?: string;
  onSliceChanged?: () => void;
  fullScreen?: boolean;
  /** Persist chat state across remounts — provide a stable id */
  persistId?: string;
  /** Show a pop-out button in the header */
  showPopout?: boolean;
  /** Receive prefilled drafts handed over by other views (the sidebar panel only). */
  acceptDrafts?: boolean;
}

type ModelInfo = {
  id: string;
  healthy?: boolean;
  context_length?: number;
  tier?: string;
  supports_tools?: boolean;
  model_type?: string;
  endpoint_style?: string;
  warnings?: string[];
};

function formatModelLabel(m: ModelInfo, isDefault: boolean): string {
  const ctx = m.context_length;
  const ctxLabel = ctx ? (ctx >= 100000 ? '128K+' : ctx >= 30000 ? '32K' : ctx >= 12000 ? '16K' : '8K') : '';
  const badges: string[] = [];
  if (ctxLabel) badges.push(ctxLabel);
  // Speed tier from backend profile
  const tierLabel = m.tier === 'compact' ? 'fast' : m.tier === 'large' ? 'powerful' : '';
  if (tierLabel) badges.push(tierLabel);
  if (m.model_type === 'responses' || m.endpoint_style === 'responses') badges.push('responses');
  if (m.model_type === 'non-chat') badges.push('non-chat');
  if (m.supports_tools) badges.push('tools');
  if (m.supports_tools === false) badges.push('no tools');
  const badgeStr = badges.length ? ` [${badges.join(', ')}]` : '';
  const star = isDefault ? ' \u2605' : '';
  const unavail = m.healthy === false ? ' (unavailable)' : '';
  return `${m.id}${badgeStr}${star}${unavail}`;
}

function modelSourceForValue(value: string, customModels: Record<string, ModelInfo[]>): string {
  if (value.startsWith('nrp:')) return 'nrp';
  for (const name of Object.keys(customModels)) {
    if (value.startsWith(`${name}:`)) return `custom:${name}`;
  }
  return 'fabric';
}

function toModelInfo(m: any): ModelInfo {
  return {
    id: m.id || m,
    healthy: m.healthy !== false,
    context_length: m.context_length,
    tier: m.tier,
    supports_tools: m.supports_tools,
    model_type: m.model_type,
    endpoint_style: m.endpoint_style,
    warnings: m.warnings || [],
  };
}

export default React.memo(function AIChatPanel({ onCollapse, dragHandleProps, panelIcon, sliceContext, onSliceChanged, fullScreen, persistId, showPopout, acceptDrafts }: AIChatPanelProps) {
  // Force-update trigger for store-driven re-renders
  const [, bump] = useState(0);

  // --- Conversation management ---
  const [conversations, setConversations] = useState<ConversationMeta[]>(() => _ensureDefaultConversation().convs);
  const [activeConvId, setActiveConvId] = useState<string>(() => _ensureDefaultConversation().activeId);

  // Use conversation ID as store key (falls back to persistId for backward compat)
  const storeKey = persistId ? `conv-${activeConvId}` : null;
  const store = storeKey ? getStore(storeKey) : null;

  /** The backend keys a conversation by the panel's store key. */
  const serverId = (id: string) => `conv-${id}`;

  const updateConversations = useCallback((change: (prev: ConversationMeta[]) => ConversationMeta[]) => {
    setConversations(prev => {
      const next = change(prev);
      _saveConversations(next);
      return next;
    });
  }, []);

  /** Fill a conversation this browser has no messages for from the backend copy. */
  const hydrateConversation = useCallback((id: string) => {
    const key = `conv-${id}`;
    const target = getStore(key);
    if (target.messages.length > 0) return;
    getChatSession(serverId(id)).then(detail => {
      if (target.messages.length > 0 || !detail?.messages?.length) return;
      target.messages = detail.messages.map(m => (
        m.role === 'assistant' ? { ...m, id: newMessageId(), model: detail.model || undefined } : { ...m }
      ));
      _persistMessages(key, target.messages);
      target.listener?.();
    }).catch(() => { /* not saved on the backend: start empty */ });
  }, []);

  // Conversations saved on the backend (e.g. from another browser) join the list.
  useEffect(() => {
    if (!persistId) return;
    listChatSessions().then(({ sessions }) => {
      updateConversations(prev => {
        const byId = new Map(prev.map(c => [c.id, c]));
        for (const sess of sessions || []) {
          if (!sess.id.startsWith('conv-')) continue;
          const id = sess.id.slice('conv-'.length);
          const updatedAt = Date.parse(sess.updated_at) || undefined;
          const local = byId.get(id);
          if (!local) {
            if (!sess.message_count && !sess.title) continue;
            byId.set(id, {
              id, name: sess.title || NEW_CHAT_NAME, createdAt: Date.parse(sess.created_at) || updatedAt || Date.now(),
              updatedAt, titleSource: sess.title ? 'auto' : undefined,
            });
          } else {
            const next = { ...local };
            if (sess.title && local.titleSource !== 'user') { next.name = sess.title; next.titleSource = 'auto'; }
            if (updatedAt && (!local.updatedAt || updatedAt > local.updatedAt)) next.updatedAt = updatedAt;
            byId.set(id, next);
          }
        }
        return [...byId.values()];
      });
    }).catch(() => { /* backend list unavailable: the local list still works */ });
    hydrateConversation(activeConvId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [persistId]);

  // A pop-out window shares this browser's storage: follow its list.
  useEffect(() => {
    if (!persistId) return;
    const onStorage = (e: StorageEvent) => {
      if (e.key === CONV_LIST_KEY) setConversations(_loadConversations());
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, [persistId]);

  const handleSwitchConversation = useCallback((id: string) => {
    setActiveConvId(id);
    _setActiveConvId(id);
    hydrateConversation(id);
  }, [hydrateConversation]);

  const handleNewConversation = useCallback(() => {
    const current = conversations.find(c => c.id === activeConvId);
    // An empty conversation is already a new chat: reuse it.
    if (current && getStore(`conv-${current.id}`).messages.length === 0) return;
    const rand = (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function')
      ? crypto.randomUUID().slice(0, 8) : Math.random().toString(36).slice(2, 10);
    const conv: ConversationMeta = { id: `c-${Date.now().toString(36)}-${rand}`, name: NEW_CHAT_NAME, createdAt: Date.now() };
    updateConversations(prev => [conv, ...prev]);
    setActiveConvId(conv.id);
    _setActiveConvId(conv.id);
  }, [conversations, activeConvId, updateConversations]);

  const handleRenameConversation = useCallback((id: string, name: string) => {
    const clean = name.split(/\s+/).filter(Boolean).join(' ').slice(0, 120);
    const current = conversations.find(c => c.id === id);
    if (!clean || !current || clean === current.name) return;
    updateConversations(prev => prev.map(c => (c.id === id ? { ...c, name: clean, titleSource: 'user' } : c)));
    renameChatSession(serverId(id), clean).catch(() => { /* kept locally */ });
  }, [conversations, updateConversations]);

  const handleDeleteConversation = useCallback((id: string) => {
    // Clean up localStorage for this conversation
    try { localStorage.removeItem(`loomai-chat-conv-${id}`); } catch { /* ignore */ }
    _stores.delete(`conv-${id}`);
    deleteChatSession(serverId(id)).catch(() => { /* not saved on the backend */ });
    const updated = conversations.filter(c => c.id !== id);
    if (updated.length === 0) {
      updated.push({ id: `c-${Date.now().toString(36)}`, name: NEW_CHAT_NAME, createdAt: Date.now() });
    }
    setConversations(updated);
    _saveConversations(updated);
    if (id === activeConvId) {
      const next = sortConversations(updated)[0].id;
      setActiveConvId(next);
      _setActiveConvId(next);
      hydrateConversation(next);
    }
  }, [conversations, activeConvId, hydrateConversation]);

  /** After a message is sent: record the activity and name an unnamed conversation. */
  const noteConversationMessage = useCallback((text: string) => {
    updateConversations(prev => prev.map(c => {
      if (c.id !== activeConvId) return c;
      const next = { ...c, updatedAt: Date.now() };
      if (!c.titleSource) { next.name = titleFromText(text) || c.name; next.titleSource = 'auto'; }
      return next;
    }));
  }, [activeConvId, updateConversations]);

  // --- Local state (used when no persistId) ---
  const [localMessages, setLocalMessages] = useState<ChatMessage[]>([]);
  const [localStreaming, setLocalStreaming] = useState(false);
  const [localError, setLocalError] = useState('');
  const [localGiveUp, setLocalGiveUp] = useState<GiveUpState | null>(null);
  /** Assistant message whose optional rating comment box is open. */
  const [commentFor, setCommentFor] = useState<string | null>(null);
  const [commentText, setCommentText] = useState('');
  /** Messages whose comment was just sent (brief confirmation). */
  const [commentSent, setCommentSent] = useState<Record<string, boolean>>({});
  /** A rating save failed: the thumb was put back; say so briefly. */
  const [ratingFailed, setRatingFailed] = useState<string | null>(null);
  const [captureStatus, setCaptureStatus] = useState<{ configured: boolean; optIn: boolean }>({ configured: false, optIn: false });
  const localAbortRef = useRef<AbortController | null>(null);
  const localReqIdRef = useRef('');
  const localDidMutateRef = useRef(false);
  const localStreamStartRef = useRef<number | null>(null);

  // --- Common state ---
  const [input, setInput] = useState('');
  // Command history (up/down arrow navigation)
  const historyRef = useRef<string[]>([]);
  if (historyRef.current.length === 0) {
    try { historyRef.current = JSON.parse(localStorage.getItem('loomai-chat-history') || '[]'); } catch {}
  }
  const historyIndexRef = useRef(-1);
  const savedInputRef = useRef(''); // saves current input when browsing history
  const [hasKey, setHasKey] = useState<boolean | null>(null);
  const [models, setModels] = useState<string[]>([]);
  const [fabricModels, setFabricModels] = useState<ModelInfo[]>([]);
  const [nrpModels, setNrpModels] = useState<ModelInfo[]>([]);
  const [defaultModel, setDefaultModel] = useState('');
  const [hasProviderKey, setHasProviderKey] = useState<{fabric: boolean; nrp: boolean}>({fabric: false, nrp: false});
  const [customModels, setCustomModels] = useState<Record<string, ModelInfo[]>>({});
  const [selectedCapabilities, setSelectedCapabilities] = useState<AIModelCapabilities | null>(null);
  const [showKeyModal, setShowKeyModal] = useState<'fabric' | 'nrp' | null>(null);
  const [refreshingModels, setRefreshingModels] = useState(false);
  const [refreshMsg, setRefreshMsg] = useState('');
  const [selectedModel, setSelectedModel] = useState(store?.selectedModel || '');
  // The WARP mode and the "Explain every step" switch (app/routes/policy.py).
  const [policyMode, setPolicyMode] = usePolicyMode(selectedModel || undefined);
  const selectedModelRef = useRef(selectedModel);
  useEffect(() => { selectedModelRef.current = selectedModel; }, [selectedModel]);
  const [selectedAgent, setSelectedAgent] = useState(store?.selectedAgent || '');
  const [agents, setAgents] = useState<ChatAgent[]>([]);
  const messagesEndRef = useRef<HTMLDivElement>(null);

  // Effective state: read from store if persistent, local state otherwise
  const messages = store ? store.messages : localMessages;
  const streaming = store ? store.streaming : localStreaming;
  const error = store ? store.error : localError;
  const toolLimitReached = store ? store.toolLimitReached : false;
  const giveUp = store ? store.giveUp : localGiveUp;

  useEffect(() => {
    try {
      getChatCaptureStatus()
        .then(st => setCaptureStatus({ configured: !!st?.configured, optIn: !!(st?.configured && st?.capture_conversations) }))
        .catch(() => { /* default: not configured */ });
    } catch { /* api unavailable */ }
  }, []);

  useEffect(() => {
    if (!ratingFailed) return;
    const t = setTimeout(() => setRatingFailed(null), 4000);
    return () => clearTimeout(t);
  }, [ratingFailed]);

  // Live-updating elapsed time for the progress strip — ticks every 1s while
  // streaming so users can see how long a long tool-calling session has been
  // running without scrolling through the tool card list.
  const [elapsedMs, setElapsedMs] = useState(0);
  useEffect(() => {
    if (!streaming) { setElapsedMs(0); return; }
    const getStart = () => (store ? store.streamStartTime : localStreamStartRef.current);
    const tick = () => {
      const start = getStart();
      setElapsedMs(start ? Date.now() - start : 0);
    };
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, [streaming, store]);

  // Subscribe to store updates
  useEffect(() => {
    if (!store) return;
    store.listener = () => bump(n => n + 1);
    return () => { if (store.listener) store.listener = null; };
  }, [store]);

  // Prefilled drafts from elsewhere in the UI (e.g. "Explain this failure").
  // The draft lands in the input box unsent so the user can edit it first.
  const inputRef = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (!acceptDrafts) return;
    const apply = () => {
      const draft = takePendingDraft();
      if (!draft) return;
      setInput(draft.text);
      setTimeout(() => inputRef.current?.focus(), 0);
    };
    apply();
    window.addEventListener(ASSISTANT_DRAFT_EVENT, apply);
    return () => window.removeEventListener(ASSISTANT_DRAFT_EVENT, apply);
  }, [acceptDrafts]);

  // Sync model/agent selection back to store
  useEffect(() => {
    if (store) {
      store.selectedModel = selectedModel;
      store.selectedAgent = selectedAgent;
    }
  }, [store, selectedModel, selectedAgent]);

  // Drain pending slice refresh when component is mounted
  useEffect(() => {
    if (store?.pendingSliceRefresh && onSliceChanged) {
      store.pendingSliceRefresh = false;
      onSliceChanged();
    }
  });

  useEffect(() => {
    getConfig().then(s => setHasKey(!!s.ai_api_key_set)).catch(() => setHasKey(false));

    // Fast path: get the first healthy model immediately so chat is usable
    if (!store?.selectedModel) {
      getDefaultModel().then(data => {
        if (data.default && !selectedModel) {
          setSelectedModel(data.default);
          try { localStorage.setItem('loomai-chat-selected-model', data.default); } catch { /* ignore */ }
        }
      }).catch(() => {});
    }

    // Full model list with health checks (slower — loads in background)
    getAiModels().then(data => {
      const fab = (data.fabric || []).map(toModelInfo);
      const nrp = (data.nrp || []).map(toModelInfo);
      setDefaultModel(data.default || '');
      setFabricModels(fab);
      setNrpModels(nrp);
      setHasProviderKey(data.has_key || {fabric: false, nrp: false});
      // Custom providers
      const custom = (data as any).custom || {};
      const customParsed: Record<string, ModelInfo[]> = {};
      for (const [name, models] of Object.entries(custom)) {
        customParsed[name] = ((models as any[]) || []).map(toModelInfo);
      }
      setCustomModels(customParsed);
      // Flat list for internal use
      const customIds = Object.entries(customParsed).flatMap(([name, ms]) => ms.map(m => `${name}:${m.id}`));
      setModels([...fab.map(m => m.id), ...nrp.map(m => `nrp:${m.id}`), ...customIds]);
      if (!store?.selectedModel && !selectedModel) {
        const fallback = data.default || fab.find(m => m.healthy)?.id || fab[0]?.id || '';
        setSelectedModel(fallback);
        if (fallback) { try { localStorage.setItem('loomai-chat-selected-model', fallback); } catch { /* ignore */ } }
      }
    }).catch(() => {});
    getChatAgents().then(setAgents).catch(() => {});

    // Poll for external model changes (e.g., CLI /model command) every 30s.
    // Only update if the *backend default* changed (not if local selection differs).
    let lastKnownDefault = '';
    getDefaultModel().then(d => { lastKnownDefault = d.default || ''; }).catch(() => {});
    const pollInterval = setInterval(() => {
      getDefaultModel().then(data => {
        const backendDefault = data.default || '';
        if (backendDefault && backendDefault !== lastKnownDefault) {
          // Backend default changed externally (CLI /model, startup discovery)
          lastKnownDefault = backendDefault;
          setSelectedModel(backendDefault);
          try { localStorage.setItem('loomai-chat-selected-model', backendDefault); } catch { /* ignore */ }
        }
      }).catch(() => {});
    }, 30_000);
    return () => clearInterval(pollInterval);
  }, []);

  useEffect(() => {
    if (!selectedModel) {
      setSelectedCapabilities(null);
      return;
    }
    let cancelled = false;
    const source = modelSourceForValue(selectedModel, customModels);
    getModelCapabilities(selectedModel, source)
      .then((capabilities) => {
        if (!cancelled) setSelectedCapabilities(capabilities);
      })
      .catch(() => {
        if (!cancelled) setSelectedCapabilities(null);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedModel, customModels]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  // --- Continue after tool limit ---
  const handleContinue = useCallback(() => {
    if (!store || !storeKey || streaming) return;
    store.toolLimitReached = false;
    // Send a continuation message
    const continueMsg: ChatMessage = { role: 'user', content: 'Continue where you left off.' };
    store.messages = [...store.messages, continueMsg];
    store.listener?.();
    const apiMessages = store.messages
      .filter(m => m.role === 'user' || m.role === 'assistant')
      .map(m => ({ role: m.role as string, content: m.content }));
    runModuleStream(storeKey, apiMessages, selectedModel, selectedAgent, sliceContext || undefined);
  }, [store, storeKey, streaming, selectedModel, selectedAgent, sliceContext]);

  // --- Send ---
  const handleSend = useCallback(async () => {
    const text = input.trim();
    if (!text || streaming) return;
    setInput('');
    if (store) store.giveUp = null; else setLocalGiveUp(null);
    // Failure episodes ("Did the assistant help?"): link this turn to one.
    ensureEpisodeForChat(sliceContext);

    // Save to command history (persist to localStorage)
    const history = historyRef.current;
    if (text && (history.length === 0 || history[history.length - 1] !== text)) {
      history.push(text);
      // Keep last 100 entries
      if (history.length > 100) history.splice(0, history.length - 100);
      try { localStorage.setItem('loomai-chat-history', JSON.stringify(history)); } catch {}
    }
    historyIndexRef.current = -1;
    savedInputRef.current = '';

    const userMsg: ChatMessage = { role: 'user', content: text };

    if (store && storeKey) {
      // Persistent mode: delegate to module-level stream runner
      noteConversationMessage(text);
      store.toolLimitReached = false;
      store.messages = [...store.messages, userMsg];
      store.listener?.();
      const apiMessages = store.messages
        .filter(m => m.role === 'user' || m.role === 'assistant')
        .map(m => ({ role: m.role as string, content: m.content }));
      runModuleStream(storeKey, apiMessages, selectedModel, selectedAgent, sliceContext || undefined);
    } else {
      // Local mode: run stream in component (original behavior)
      const newMessages = [...localMessages, userMsg];
      setLocalMessages(newMessages);
      setLocalStreaming(true);
      setLocalError('');
      localDidMutateRef.current = false;
      localStreamStartRef.current = Date.now();

      const reqId = `chat-${Date.now()}`;
      localReqIdRef.current = reqId;
      const controller = new AbortController();
      localAbortRef.current = controller;

      setLocalMessages(prev => [...prev, { role: 'assistant', content: '', toolCalls: [], id: newMessageId(), model: selectedModel, agent: selectedAgent }]);
      let currentToolCalls: ToolCall[] = [];

      try {
        const apiMessages = newMessages
          .filter(m => m.role === 'user' || m.role === 'assistant')
          .map(m => ({ role: m.role as string, content: m.content }));

        for await (const chunk of streamChat(apiMessages, selectedModel, {
          agent: selectedAgent || undefined,
          sliceContext: sliceContext || undefined,
          requestId: reqId,
          signal: controller.signal,
        })) {
          if (chunk.error) {
            setLocalError(chunk.error);
            setLocalGiveUp({ reason: 'error', requestId: reqId, model: selectedModel, agent: selectedAgent });
            setLocalMessages(prev => {
              const last = prev[prev.length - 1];
              if (last?.role === 'assistant' && !last.content && (!last.toolCalls || last.toolCalls.length === 0)) return prev.slice(0, -1);
              return prev;
            });
            break;
          }
          if ((chunk as any).capture) {
            const traceId = (chunk as any).capture.trace_id as string | undefined;
            linkTurnToEpisode(traceId);
            if (traceId) {
              setLocalMessages(prev => {
                const u = [...prev]; const l = u[u.length - 1];
                if (l?.role === 'assistant') u[u.length - 1] = { ...l, traceId };
                return u;
              });
            }
            continue;
          }
          if ((chunk as any).tool_call) {
            const tc = (chunk as any).tool_call;
            currentToolCalls = [...currentToolCalls, { name: tc.name, arguments: tc.arguments, gate: tc.gate, reason: tc.reason, scope: tc.scope, code: tc.code }];
            if (MUTATING_TOOLS.has(tc.name)) localDidMutateRef.current = true;
            setLocalMessages(prev => {
              const u = [...prev]; const l = u[u.length - 1];
              if (l?.role === 'assistant') u[u.length - 1] = { ...l, toolCalls: [...currentToolCalls] };
              return u;
            });
            continue;
          }
          if ((chunk as any).tool_result) {
            const tr = (chunk as any).tool_result;
            currentToolCalls = currentToolCalls.map(tc => tc.name === tr.name && !tc.result ? { ...tc, result: tr.result, summary: tr.summary, status: tr.status } : tc);
            setLocalMessages(prev => {
              const u = [...prev]; const l = u[u.length - 1];
              if (l?.role === 'assistant') u[u.length - 1] = { ...l, toolCalls: [...currentToolCalls] };
              return u;
            });
            continue;
          }
          if (chunk.content) {
            setLocalMessages(prev => {
              const u = [...prev]; const l = u[u.length - 1];
              if (l?.role === 'assistant') u[u.length - 1] = { ...l, content: l.content + chunk.content };
              return u;
            });
          }
          if (chunk.done) break;
        }
      } catch (e: any) {
        if (e.name !== 'AbortError') {
          setLocalError(e.message || 'Stream failed');
          setLocalGiveUp({ reason: 'error', requestId: reqId, model: selectedModel, agent: selectedAgent });
          setLocalMessages(prev => {
            const last = prev[prev.length - 1];
            if (last?.role === 'assistant' && !last.content && (!last.toolCalls || last.toolCalls.length === 0)) return prev.slice(0, -1);
            return prev;
          });
        }
      } finally {
        setLocalStreaming(false);
        localAbortRef.current = null;
        localReqIdRef.current = '';
        localStreamStartRef.current = null;
        if (localDidMutateRef.current && onSliceChanged) onSliceChanged();
      }
    }
  }, [input, messages, streaming, selectedModel, selectedAgent, sliceContext, onSliceChanged, store, storeKey, localMessages, noteConversationMessage]);

  const handleStop = useCallback(() => {
    if (store && storeKey) {
      stopModuleStream(storeKey, true);
    } else {
      if (localReqIdRef.current) {
        setLocalGiveUp({ reason: 'stop', requestId: localReqIdRef.current, model: selectedModel, agent: selectedAgent });
      }
      if (localAbortRef.current) localAbortRef.current.abort();
      if (localReqIdRef.current) stopChatStream(localReqIdRef.current).catch(() => {});
      setLocalStreaming(false);
    }
  }, [store, storeKey, selectedModel, selectedAgent]);

  const closeGiveUp = useCallback(() => {
    if (store) { store.giveUp = null; store.listener?.(); } else setLocalGiveUp(null);
  }, [store]);

  const pickGiveUp = useCallback((tag: GiveUpTag) => {
    const current = store ? store.giveUp : localGiveUp;
    if (!current) return;
    sendChatGiveUp({
      tag, reason: current.reason, requestId: current.requestId, model: current.model,
      agent: current.agent, conversationId: current.conversationId,
    }).catch(() => { /* feedback is best effort */ });
    closeGiveUp();
  }, [store, localGiveUp, closeGiveUp]);

  const handleClear = useCallback(() => {
    if (store && storeKey) {
      clearModuleChat(storeKey);
      _persistMessages(storeKey, []);
      // The backend copy would otherwise be merged back into the next turn.
      deleteChatSession(storeKey).catch(() => { /* not saved on the backend */ });
      updateConversations(prev => prev.map(c => (
        c.id === activeConvId && c.titleSource === 'auto' ? { ...c, name: NEW_CHAT_NAME, titleSource: undefined } : c
      )));
    } else {
      if (localStreaming) handleStop();
      setLocalMessages([]);
      setLocalError('');
      setLocalGiveUp(null);
    }
  }, [store, storeKey, localStreaming, handleStop, activeConvId, updateConversations]);

  const handleKeyDown = useCallback((e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); handleSend(); return; }

    const history = historyRef.current;
    if (e.key === 'ArrowUp' && history.length > 0) {
      e.preventDefault();
      if (historyIndexRef.current === -1) {
        savedInputRef.current = input; // save current input before browsing
      }
      const newIdx = Math.min(historyIndexRef.current + 1, history.length - 1);
      historyIndexRef.current = newIdx;
      setInput(history[history.length - 1 - newIdx]);
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (historyIndexRef.current <= 0) {
        historyIndexRef.current = -1;
        setInput(savedInputRef.current);
      } else {
        historyIndexRef.current -= 1;
        setInput(history[history.length - 1 - historyIndexRef.current]);
      }
    }
  }, [handleSend, input]);

  const handleInputChange = useCallback((e: React.ChangeEvent<HTMLTextAreaElement>) => {
    setInput(e.target.value);
    const el = e.target;
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, 120) + 'px';
  }, []);

  /** Patch one message by id in whichever list this panel uses. */
  const patchMessage = useCallback((id: string, patch: Partial<ChatMessage>) => {
    const apply = (list: ChatMessage[]) => list.map(m => (m.id === id ? { ...m, ...patch } : m));
    if (store) {
      store.messages = apply(store.messages);
      if (storeKey) _persistMessages(storeKey, store.messages);
      store.listener?.();
    } else {
      setLocalMessages(prev => apply(prev));
    }
  }, [store, storeKey]);

  /** 👍/👎 on one finished reply. Clicking the lit thumb again clears the rating.
   *  Optimistic; requests for one message are serialized; a failed save puts
   *  back what was shown before the click, unless a later click superseded it. */
  const rateMessage = useCallback((msg: ChatMessage, value: 1 | -1) => {
    if (!msg.id) return;
    const id = msg.id;
    const before = msg.feedback ?? 0;
    const next: 1 | -1 | 0 = before === value ? 0 : value;
    const seq = (ratingSeq.get(id) ?? 0) + 1;
    ratingSeq.set(id, seq);
    setRatingFailed(null);
    patchMessage(id, { feedback: next === 0 ? undefined : next });
    if (next === -1) { setCommentFor(id); setCommentText(''); }
    else if (commentFor === id) setCommentFor(null);
    enqueueRating(id, () => sendChatFeedback({
      messageId: id, value: next, traceId: msg.traceId, model: msg.model, agent: msg.agent,
      conversationId: storeKey || undefined,
    })).catch(() => {
      if (ratingSeq.get(id) !== seq) return;
      patchMessage(id, { feedback: before === 0 ? undefined : before });
      setRatingFailed(id);
    });
  }, [patchMessage, storeKey, commentFor]);

  const submitComment = useCallback((msg: ChatMessage) => {
    if (!msg.id || !msg.feedback) return;
    const id = msg.id;
    const text = commentText.trim().slice(0, RATING_COMMENT_MAX);
    setCommentFor(null);
    setCommentText('');
    if (!text) return;
    enqueueRating(id, () => sendChatFeedback({
      messageId: id, value: msg.feedback as 1 | -1, traceId: msg.traceId, comment: text,
      model: msg.model, agent: msg.agent, conversationId: storeKey || undefined,
    })).then(() => setCommentSent(prev => ({ ...prev, [id]: true })))
      .catch(() => setRatingFailed(id));
  }, [commentText, storeKey]);

  const updateToolCall = useCallback((msgIdx: number, toolIdx: number, patch: Partial<ToolCall>) => {
    if (store) {
      const msgs = [...store.messages];
      const msg = msgs[msgIdx];
      if (msg?.toolCalls) {
        const tcs = [...msg.toolCalls];
        tcs[toolIdx] = { ...tcs[toolIdx], ...patch };
        msgs[msgIdx] = { ...msg, toolCalls: tcs };
        store.messages = msgs;
        store.listener?.();
      }
    } else {
      setLocalMessages(prev => {
        const updated = [...prev];
        const msg = updated[msgIdx];
        if (msg?.toolCalls) {
          const tcs = [...msg.toolCalls];
          tcs[toolIdx] = { ...tcs[toolIdx], ...patch };
          updated[msgIdx] = { ...msg, toolCalls: tcs };
        }
        return updated;
      });
    }
  }, [store]);

  const toggleToolExpanded = useCallback((msgIdx: number, toolIdx: number, open: boolean) => {
    updateToolCall(msgIdx, toolIdx, { expanded: open });
  }, [updateToolCall]);

  /** After Approve ran a call (or Deny refused it): show the outcome, refresh slices if it changed one. */
  const settleApproval = useCallback((msgIdx: number, toolIdx: number, patch: Partial<ToolCall>) => {
    // The backend summarised the call while it waited; say how it ended instead
    const summary = patch.status === 'ok' ? 'Approved and run'
      : patch.status === 'not_run' ? 'Not run'
      : 'Approved; it did not finish cleanly';
    updateToolCall(msgIdx, toolIdx, { summary, ...patch });
    if (patch.status === 'ok' && onSliceChanged) onSliceChanged();
  }, [updateToolCall, onSliceChanged]);

  const selectedSource = modelSourceForValue(selectedModel, customModels);
  const selectedLocalModel =
    selectedSource === 'nrp'
      ? nrpModels.find(m => `nrp:${m.id}` === selectedModel)
      : selectedSource.startsWith('custom:')
        ? customModels[selectedSource.slice('custom:'.length)]?.find(m => `${selectedSource.slice('custom:'.length)}:${m.id}` === selectedModel)
        : fabricModels.find(m => m.id === selectedModel);
  const selectedWarnings = selectedCapabilities?.warnings?.length
    ? selectedCapabilities.warnings
    : selectedLocalModel?.warnings || [];

  if (hasKey === false) {
    return (
      <div className={`ai-chat-panel${fullScreen ? ' ai-chat-fullscreen' : ''}`}>
        <div className="ai-chat-header" {...(fullScreen ? {} : dragHandleProps)}>
          {panelIcon && !fullScreen && <span style={{ cursor: 'grab' }}>{panelIcon === '__loomai_icon__' ? <img src={assetUrl('/loomai-icon-transparent.svg')} alt="" style={{ height: 14 }} /> : panelIcon}</span>}
          <img src={assetUrl('/loomai-icon-transparent.svg')} alt="" className="ai-chat-header-icon-img" />
          <img src={assetUrl('/loomai-wordmark-transparent-light-ink-trimmed.svg')} alt="LoomAI" className="ai-chat-header-wordmark ai-chat-wordmark-light" />
          <img src={assetUrl('/loomai-wordmark-transparent-dark-ink-trimmed.svg')} alt="LoomAI" className="ai-chat-header-wordmark ai-chat-wordmark-dark" />
          {showPopout && <button className="ai-chat-popout-btn" onClick={() => window.open(`${(typeof window !== 'undefined' && window.__LOOMAI_BASE_PATH) || ''}/popout?tool=loomai`, '_blank')} title="Open in new tab"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" width="14" height="14"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" /><polyline points="15 3 21 3 21 9" /><line x1="10" y1="14" x2="21" y2="3" /></svg></button>}
          {!fullScreen && <button className="ai-chat-collapse-btn" onClick={onCollapse} title="Collapse">{'\u2715'}</button>}
        </div>
        <div className="ai-chat-no-key">
          <span style={{ fontSize: 24 }}>{'\u26A0'}</span>
          <span>FABRIC API key required</span>
          <span style={{ fontSize: 11, opacity: 0.7 }}>Configure your API key in Settings to use LoomAI assistant</span>
        </div>
      </div>
    );
  }

  return (
    <div className={`ai-chat-panel${fullScreen ? ' ai-chat-fullscreen' : ''}`} data-help-id="ai-chat.panel">
      <div className="ai-chat-header" data-help-id="ai-chat.panel" {...(fullScreen ? {} : dragHandleProps)}>
        {panelIcon && !fullScreen && <span style={{ cursor: 'grab' }}>{panelIcon === '__loomai_icon__' ? <img src={assetUrl('/loomai-icon-transparent.svg')} alt="" style={{ height: 14 }} /> : panelIcon}</span>}
        <img src={assetUrl('/loomai-wordmark-transparent-light-ink-trimmed.svg')} alt="LoomAI" className="ai-chat-header-wordmark ai-chat-wordmark-light" />
        <img src={assetUrl('/loomai-wordmark-transparent-dark-ink-trimmed.svg')} alt="LoomAI" className="ai-chat-header-wordmark ai-chat-wordmark-dark" />
        {store && (
          <ConversationMenu
            conversations={conversations}
            activeId={activeConvId}
            disabled={streaming}
            onSwitch={handleSwitchConversation}
            onNew={handleNewConversation}
            onRename={handleRenameConversation}
            onDelete={handleDeleteConversation}
          />
        )}
        <button className="ai-chat-new-btn" onClick={handleClear} title="Clear this chat">{'\u21BA'}</button>
        {showPopout && <button className="ai-chat-popout-btn" onClick={() => window.open(`${(typeof window !== 'undefined' && window.__LOOMAI_BASE_PATH) || ''}/popout?tool=loomai`, '_blank')} title="Open in new tab"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" width="14" height="14"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" /><polyline points="15 3 21 3 21 9" /><line x1="10" y1="14" x2="21" y2="3" /></svg></button>}
        {!fullScreen && <button className="ai-chat-collapse-btn" onClick={onCollapse} title="Collapse">{'\u2715'}</button>}
      </div>

      <div className="ai-chat-config">
        <InAppSelect className="ai-chat-select" value={selectedModel} onChange={e => {
          const val = e.target.value;
          const isNrp = nrpModels.some(m => m.id === val.replace('nrp:', ''));
          const isFabric = fabricModels.some(m => m.id === val);
          if (isFabric && !hasProviderKey.fabric) { setShowKeyModal('fabric'); return; }
          if (isNrp && !hasProviderKey.nrp) { setShowKeyModal('nrp'); return; }
          setSelectedModel(val);
          try { localStorage.setItem('loomai-chat-selected-model', val); } catch { /* ignore */ }
          apiSetDefaultModel(val, modelSourceForValue(val, customModels)).catch(() => { /* best-effort */ });
        }} title="Model" data-help-id="ai-chat.model" data-testid="ai-chat-model-select" disabled={streaming}>
          {fabricModels.length === 0 && nrpModels.length === 0 && <option value="">Loading...</option>}
          {fabricModels.length > 0 && (
            <optgroup label="FABRIC AI Models">
              {fabricModels.map(m => (
                <option key={m.id} value={m.id} disabled={!m.healthy}>
                  {formatModelLabel(m, m.id === defaultModel)}{m.healthy === false ? ' (down)' : ''}
                </option>
              ))}
            </optgroup>
          )}
          {nrpModels.length > 0 && (
            <optgroup label="NRP/Nautilus Models">
              {nrpModels.map(m => (
                <option key={`nrp:${m.id}`} value={`nrp:${m.id}`} disabled={!m.healthy}>
                  {formatModelLabel(m, m.id === defaultModel)}{m.healthy === false ? ' (down)' : ''}
                </option>
              ))}
            </optgroup>
          )}
          {Object.entries(customModels).map(([name, ms]) => ms.length > 0 && (
            <optgroup key={name} label={`${name} Models`}>
              {ms.map(m => (
                <option key={`${name}:${m.id}`} value={`${name}:${m.id}`} disabled={!m.healthy}>
                  {formatModelLabel(m, false)}{m.healthy === false ? ' (down)' : ''}
                </option>
              ))}
            </optgroup>
          ))}
        </InAppSelect>
        <button
          className="ai-chat-refresh-models-btn"
          onClick={async () => {
            setRefreshingModels(true);
            setRefreshMsg('');
            try {
              const result = await refreshAiModels();
              setRefreshMsg(result.message || 'Models up to date');
              // Reload model list
              const data = await getAiModels();
              setFabricModels((data.fabric || []).map(toModelInfo));
              setNrpModels((data.nrp || []).map(toModelInfo));
              setCustomModels(Object.fromEntries(
                Object.entries(data.custom || {}).map(([name, ms]) => [
                  name,
                  (ms || []).map(toModelInfo),
                ]),
              ));
              setHasProviderKey(data.has_key || { fabric: false, nrp: false });
              if (data.default) setDefaultModel(data.default);
            } catch (e: any) {
              setRefreshMsg(`Refresh failed: ${e.message}`);
            } finally {
              setRefreshingModels(false);
              setTimeout(() => setRefreshMsg(''), 5000);
            }
          }}
          disabled={refreshingModels || streaming}
          title="Refresh model list from FABRIC AI and NRP"
          data-testid="ai-chat-refresh-models"
          style={{ marginLeft: 4, padding: '2px 8px', fontSize: 11, cursor: refreshingModels ? 'wait' : 'pointer' }}
        >
          {refreshingModels ? '\u21BB...' : '\u21BB'}
        </button>
        {refreshMsg && <span style={{ fontSize: 10, color: 'var(--fabric-text-muted)', marginLeft: 6 }}>{refreshMsg}</span>}
        {selectedWarnings.length > 0 && (
          <div className="ai-chat-model-warning" data-testid="ai-chat-model-warning">
            {selectedWarnings.join(' ')}
          </div>
        )}
      </div>

      <ModeBar status={policyMode} model={selectedModel || undefined} disabled={streaming} onChange={setPolicyMode} />

      <div className="ai-chat-messages">
        {messages.length === 0 && !error && (
          <div className="ai-chat-empty">
            <div className="ai-chat-empty-icon"><img src={assetUrl('/loomai-icon-transparent.svg')} alt="" style={{ height: 32, opacity: 0.5 }} /></div>
            <div className="ai-chat-empty-text">
              Ask about your slice, FABRIC resources, or tell me to create and deploy experiments.
              {sliceContext && <><br /><strong>Slice context active</strong> — I can see your topology.</>}
            </div>
            <GuideOffer status={policyMode} model={selectedModel || undefined} onChange={setPolicyMode} />
          </div>
        )}
        {messages.map((msg, i) => (
          <div key={i} className={`ai-chat-msg ${msg.role === 'user' ? 'user' : 'assistant'}`} data-testid="ai-chat-message">
            <span className="ai-chat-msg-role">{msg.role === 'user' ? 'You' : 'AI'}</span>
            <div className="ai-chat-msg-bubble">
              {streaming && i === messages.length - 1 && msg.toolCalls && msg.toolCalls.length > 0 && (() => {
                const running = [...msg.toolCalls].reverse().find(tc => !tc.result);
                const n = msg.toolCalls.length;
                return (
                  <div className="ai-chat-progress-strip" role="status" aria-live="polite">
                    <span className="ai-chat-progress-count">
                      ⏳ {n} tool call{n === 1 ? '' : 's'}
                    </span>
                    <span className="ai-chat-progress-elapsed">{formatElapsed(elapsedMs)}</span>
                    {running && (
                      <span className="ai-chat-progress-current" title={running.name}>
                        ▸ {running.name}
                      </span>
                    )}
                  </div>
                );
              })()}
              {msg.toolCalls && msg.toolCalls.length > 0 && (
                <ToolCallsView
                  toolCalls={msg.toolCalls}
                  msgIdx={i}
                  onToggle={toggleToolExpanded}
                  onUpdate={settleApproval}
                  isStreaming={streaming && i === messages.length - 1}
                  explainAll={!!policyMode?.explain_steps}
                />
              )}
              {msg.role === 'user' ? (
                msg.content
              ) : (
                <>
                  {msg.content && <ReactMarkdown remarkPlugins={MARKDOWN_PLUGINS} components={MARKDOWN_COMPONENTS}>{cleanAnswer(msg.content)}</ReactMarkdown>}
                  {streaming && i === messages.length - 1 && !msg.content && msg.toolCalls && msg.toolCalls.length > 0 && !msg.toolCalls[msg.toolCalls.length - 1].result && (
                    <div className="ai-chat-tool-running">Running tool...</div>
                  )}
                  {streaming && i === messages.length - 1 && !msg.content && (!msg.toolCalls || msg.toolCalls.length === 0) && (
                    // Before the first token or tool call there was only a small
                    // blinking cursor, which reads as "nothing is happening".
                    <div className="ai-chat-tool-running" data-testid="ai-chat-thinking" role="status">
                      Working on it… {formatElapsed(elapsedMs)}
                      {elapsedMs >= 30000 ? ' (large requests can take a few minutes; Stop cancels)' : ''}
                    </div>
                  )}
                  {streaming && i === messages.length - 1 && (msg.content || (msg.toolCalls && msg.toolCalls.every(tc => tc.result))) && <span className="ai-chat-streaming" />}
                  {msg.id && !(streaming && i === messages.length - 1) && (msg.content || (msg.toolCalls && msg.toolCalls.length > 0)) && (
                    <div className="ai-chat-feedback" data-testid="ai-chat-feedback">
                      <button
                        type="button"
                        className={`ai-chat-feedback-btn${msg.feedback === 1 ? ' selected' : ''}`}
                        aria-label={msg.feedback === 1 ? 'Helpful answer (click to clear)' : 'Helpful answer'}
                        aria-pressed={msg.feedback === 1}
                        title={msg.feedback === 1 ? 'Helpful answer (click again to clear)' : 'Helpful answer'}
                        onClick={() => rateMessage(msg, 1)}
                        data-testid="ai-chat-feedback-up"
                      >👍</button>
                      <button
                        type="button"
                        className={`ai-chat-feedback-btn${msg.feedback === -1 ? ' selected' : ''}`}
                        aria-label={msg.feedback === -1 ? 'Not helpful (click to clear)' : 'Not helpful'}
                        aria-pressed={msg.feedback === -1}
                        title={msg.feedback === -1 ? 'Not helpful (click again to clear)' : 'Not helpful: this helps us find gaps in skills and docs'}
                        onClick={() => rateMessage(msg, -1)}
                        data-testid="ai-chat-feedback-down"
                      >👎</button>
                      {ratingFailed === msg.id && <span className="ai-chat-feedback-thanks" role="status">Couldn&apos;t save that, try again</span>}
                      {ratingFailed !== msg.id && msg.feedback && commentFor !== msg.id && (
                        <>
                          <span className="ai-chat-feedback-thanks">{commentSent[msg.id] ? 'Thanks, comment saved' : 'Thanks for the feedback'}</span>
                          {!commentSent[msg.id] && (
                            <button type="button" className="ai-chat-feedback-comment-link" onClick={() => { setCommentFor(msg.id!); setCommentText(''); }} data-testid="ai-chat-feedback-add-comment">
                              Add a comment
                            </button>
                          )}
                        </>
                      )}
                    </div>
                  )}
                  {msg.id && commentFor === msg.id && msg.feedback && (
                    <div className="ai-chat-feedback-comment" data-testid="ai-chat-feedback-comment">
                      <textarea
                        value={commentText}
                        maxLength={RATING_COMMENT_MAX}
                        onChange={e => setCommentText(e.target.value.slice(0, RATING_COMMENT_MAX))}
                        placeholder={msg.feedback === -1 ? 'What was wrong? (optional)' : 'What was good? (optional)'}
                        aria-label="Optional comment on this answer"
                        rows={2}
                        data-testid="ai-chat-feedback-comment-input"
                      />
                      <div className="ai-chat-feedback-comment-actions">
                        <button type="button" onClick={() => submitComment(msg)} disabled={!commentText.trim()} data-testid="ai-chat-feedback-comment-send">Send</button>
                        <button type="button" onClick={() => { setCommentFor(null); setCommentText(''); }}>Skip</button>
                      </div>
                      <div className="ai-chat-feedback-comment-note">
                        {!captureStatus.configured
                          ? 'Your comment stays in LoomAI.'
                          : captureStatus.optIn
                            ? 'Your comment is shared (redacted) with the LoomAI team, as you opted in to conversation sharing.'
                            : 'Your comment stays in LoomAI. Only the rating is shared with the LoomAI team.'}
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
          </div>
        ))}
        {error && <div className="ai-chat-error">{error}</div>}
        {giveUp && !streaming && <GiveUpRow reason={giveUp.reason} onPick={pickGiveUp} onClose={closeGiveUp} />}
        <div ref={messagesEndRef} />
      </div>

      {toolLimitReached && !streaming && (
        <div style={{ display: 'flex', justifyContent: 'center', padding: '6px 12px', borderTop: '1px solid var(--border-color, #333)' }}>
          <button
            className="btn btn-primary"
            onClick={handleContinue}
            style={{ fontSize: 12, padding: '4px 16px' }}
          >
            Continue
          </button>
        </div>
      )}

      <div className="ai-chat-input-area">
        <textarea
          ref={inputRef}
          className="ai-chat-input"
          value={input}
          onChange={handleInputChange}
          onKeyDown={handleKeyDown}
          placeholder={streaming ? 'Working...' : 'Ask about FABRIC...'}
          disabled={streaming}
          rows={1}
          data-testid="ai-chat-input"
        />
        {streaming ? (
          <button className="ai-chat-stop-btn" onClick={handleStop} title="Stop" data-help-id="ai-chat.stop">{'\u25A0'}</button>
        ) : (
          <button className="ai-chat-send-btn" onClick={handleSend} disabled={!input.trim()} title="Send (Enter)" data-help-id="ai-chat.send" data-testid="ai-chat-send">{'\u2191'}</button>
        )}
      </div>

      {/* API key modal — shown when user selects a model from a provider without a key */}
      {showKeyModal && (
        <Modal overlayClassName="ai-chat-key-modal-overlay" className="ai-chat-key-modal" onClose={() => setShowKeyModal(null)} data-testid="ai-model-key-modal">
            <h3>API Key Required</h3>
            <p>
              {showKeyModal === 'fabric' ? (
                <>
                  A <strong>FABRIC AI API key</strong> is required to use FABRIC AI models.
                  Keys are free but opt-in — membership in the <strong>FABRIC-LLM</strong> project is required.
                </>
              ) : (
                <>
                  An <strong>NRP API key</strong> is required to use NRP/Nautilus models.
                </>
              )}
            </p>
            <p style={{ fontSize: 13 }}>
              {showKeyModal === 'fabric' ? (
                <>
                  To get your key: request to join the <strong>FABRIC-LLM</strong> project (via the FABRIC
                  Help Desk or forums), then create a token on the <strong>LLM Tokens</strong> page of the
                  FABRIC Credential Manager. Then enter it in <strong>LoomAI Settings &rarr; LLMs &rarr; API Keys &rarr; FABRIC AI API key</strong>.
                </>
              ) : (
                <>
                  Enter your NRP API key in <strong>LoomAI Settings &rarr; LLMs &rarr; API Keys &rarr; NRP API key</strong>.
                </>
              )}
            </p>
            <button className="ai-chat-key-modal-close" onClick={() => setShowKeyModal(null)}>Close</button>
        </Modal>
      )}
    </div>
  );
});
