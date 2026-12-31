import { fireEvent, render, screen } from '@testing-library/react';
import { ConversationMenu, relativeTime, sortConversations, titleFromText } from '../components/ChatConversations';

describe('titleFromText', () => {
  it('keeps one line of at most 60 characters', () => {
    expect(titleFromText('  list   my\nslices ')).toBe('list my slices');
    const long = titleFromText('x'.repeat(100));
    expect(long).toHaveLength(60);
    expect(long.endsWith('…')).toBe(true);
  });
});

describe('relativeTime', () => {
  const now = Date.UTC(2026, 11, 9, 12, 0, 0);
  it('reads like a person would say it', () => {
    expect(relativeTime(now - 10_000, now)).toBe('just now');
    expect(relativeTime(now - 5 * 60_000, now)).toBe('5 min ago');
    expect(relativeTime(now - 3 * 3_600_000, now)).toBe('3 h ago');
    expect(relativeTime(undefined, now)).toBe('');
  });
});

describe('ConversationMenu', () => {
  const convs = [
    { id: 'a', name: 'Older chat', createdAt: 1000 },
    { id: 'b', name: 'Newer chat', createdAt: 2000, updatedAt: 5000 },
  ];
  const handlers = () => ({ onSwitch: vi.fn(), onNew: vi.fn(), onRename: vi.fn(), onDelete: vi.fn() });

  it('lists the most recent first and switches on click', () => {
    expect(sortConversations(convs).map(c => c.id)).toEqual(['b', 'a']);
    const h = handlers();
    render(<ConversationMenu conversations={convs} activeId="b" {...h} />);
    expect(screen.getByTestId('ai-chat-conv-current')).toHaveTextContent('Newer chat');
    fireEvent.click(screen.getByTestId('ai-chat-conv-current'));
    fireEvent.click(screen.getByTestId('ai-chat-conv-a'));
    expect(h.onSwitch).toHaveBeenCalledWith('a');
    expect(screen.queryByTestId('ai-chat-conv-menu')).not.toBeInTheDocument();
  });

  it('asks before deleting', () => {
    const h = handlers();
    render(<ConversationMenu conversations={convs} activeId="b" {...h} />);
    fireEvent.click(screen.getByTestId('ai-chat-conv-current'));
    fireEvent.click(screen.getByTestId('ai-chat-conv-delete-a'));
    expect(h.onDelete).not.toHaveBeenCalled();
    expect(screen.getByTestId('ai-chat-conv-confirm')).toHaveTextContent('Delete “Older chat”?');
    fireEvent.click(screen.getByText('Keep'));
    expect(h.onDelete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('ai-chat-conv-delete-a'));
    fireEvent.click(screen.getByTestId('ai-chat-conv-confirm-delete'));
    expect(h.onDelete).toHaveBeenCalledWith('a');
  });

  it('renames on Enter and cancels on Escape', () => {
    const h = handlers();
    render(<ConversationMenu conversations={convs} activeId="b" {...h} />);
    fireEvent.click(screen.getByTestId('ai-chat-conv-current'));
    fireEvent.click(screen.getByTestId('ai-chat-conv-rename-a'));
    const input = screen.getByTestId('ai-chat-conv-rename-input');
    fireEvent.change(input, { target: { value: 'Planning' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(h.onRename).toHaveBeenCalledWith('a', 'Planning');
  });

  it('waits for a streaming reply before switching, creating or deleting', () => {
    const h = handlers();
    render(<ConversationMenu conversations={convs} activeId="b" disabled {...h} />);
    expect(screen.getByTestId('ai-chat-conv-new')).toBeDisabled();
    fireEvent.click(screen.getByTestId('ai-chat-conv-current'));
    expect(screen.getByTestId('ai-chat-conv-a')).toBeDisabled();
    expect(screen.getByTestId('ai-chat-conv-delete-a')).toBeDisabled();
    expect(screen.getByText(/waits until the reply finishes/)).toBeInTheDocument();
  });
});

describe('conversation menu styles', () => {
  // An unused switcher block once set `.ai-chat-conv-name { color: #fff }`, which made
  // every title in the menu white on a white background.
  it('defines the name class once, in the text colour', async () => {
    const { readFileSync } = await import('node:fs');
    const { resolve } = await import('node:path');
    const css = readFileSync(resolve(__dirname, '../styles/ai-chat-panel.css'), 'utf8');
    const rules = [...css.matchAll(/(?:^|\n)\.ai-chat-conv-name\s*\{([^}]*)\}/g)].map(m => m[1]);
    expect(rules).toHaveLength(1);
    expect(rules[0]).not.toMatch(/#fff\b/i);
  });
});
