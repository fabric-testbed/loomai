import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import TitleBar from '../components/TitleBar';

vi.mock('../api/client', () => ({
  checkForUpdate: vi.fn().mockResolvedValue({ update_available: false }),
  listApprovals: vi.fn().mockResolvedValue({ approvals: [] }),
}));

const AI_TOOLS = [
  { id: 'loomai', name: 'LoomAI', icon: 'L' },
  { id: 'opencode', name: 'OpenCode', icon: 'O' },
  { id: 'claude', name: 'Claude Code', icon: 'C' },
] as any[];

function renderBar(extra: Record<string, unknown> = {}) {
  return render(
    <TitleBar
      dark={false}
      currentView="landing"
      onToggleDark={vi.fn()}
      onViewChange={vi.fn()}
      onOpenSettings={vi.fn()}
      onOpenHelp={vi.fn()}
      onGoHome={vi.fn()}
      aiTools={AI_TOOLS}
      onLaunchAiTool={vi.fn()}
      hasToken
      userEmail="user@example.org"
      onLogout={vi.fn()}
      {...(extra as any)}
    />,
  );
}

function openAccountMenu() {
  fireEvent.click(screen.getByTitle('user@example.org'));
}

afterEach(() => {
  delete (window as any).__LOOMAI_BASE_PATH;
  delete (window as any).__LOOMAI_AGENT_BOUNDARY;
});

describe('TitleBar account menu', () => {
  it('links Feedback & support to the FABRIC forums in a new tab', () => {
    renderBar();
    openAccountMenu();
    const link = screen.getByTestId('titlebar-feedback');
    expect(link).toHaveAttribute('href', 'https://learn.fabric-testbed.net/forums/');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'));
  });

  it('opens Privacy & data through onOpenPrivacy and closes the menu', () => {
    const onOpenPrivacy = vi.fn();
    renderBar({ onOpenPrivacy });
    openAccountMenu();
    fireEvent.click(screen.getByTestId('titlebar-privacy'));
    expect(onOpenPrivacy).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('titlebar-privacy')).not.toBeInTheDocument();
  });

  it('hides Privacy & data when no handler is given', () => {
    renderBar();
    openAccountMenu();
    expect(screen.queryByTestId('titlebar-privacy')).not.toBeInTheDocument();
  });
});

describe('TitleBar view tabs', () => {
  it('renders Home, FABRIC, Marketplace and a JupyterLab link inside a nav', () => {
    renderBar();
    const nav = screen.getByRole('navigation', { name: 'Views' });
    expect(nav).toContainElement(screen.getByTestId('titlebar-tab-landing'));
    expect(screen.getByTestId('titlebar-tab-landing')).toHaveTextContent('Home');
    expect(screen.getByTestId('titlebar-tab-infrastructure')).toHaveTextContent('FABRIC');
    expect(screen.getByTestId('titlebar-tab-artifacts')).toHaveTextContent('Marketplace');
    const jupyter = screen.getByTestId('titlebar-tab-jupyter');
    expect(jupyter.tagName).toBe('A');
    expect(jupyter).toHaveAttribute('href', '/jupyter/lab');
    expect(jupyter).toHaveAttribute('target', '_blank');
  });

  it('marks only the current view with aria-current', () => {
    renderBar({ currentView: 'infrastructure' });
    expect(screen.getByTestId('titlebar-tab-infrastructure')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('titlebar-tab-infrastructure')).toHaveClass('active');
    expect(screen.getByTestId('titlebar-tab-landing')).not.toHaveAttribute('aria-current');
    expect(screen.getByTestId('titlebar-tab-artifacts')).not.toHaveAttribute('aria-current');
  });

  it('switches views through onViewChange', () => {
    const onViewChange = vi.fn();
    renderBar({ onViewChange });
    fireEvent.click(screen.getByTestId('titlebar-tab-artifacts'));
    expect(onViewChange).toHaveBeenCalledWith('artifacts');
  });

  it('prefixes the JupyterLab link with the hub base path', () => {
    (window as any).__LOOMAI_BASE_PATH = '/user/test';
    renderBar();
    expect(screen.getByTestId('titlebar-tab-jupyter')).toHaveAttribute('href', '/user/test/jupyter/lab');
  });
});

describe('TitleBar Facilities menu', () => {
  it('is hidden when no extra facility or federated slices are enabled', () => {
    renderBar();
    expect(screen.queryByTestId('titlebar-tab-facilities')).not.toBeInTheDocument();
  });

  it('lists only the enabled facilities, then federated, then the Settings link', () => {
    const onOpenFacilitySettings = vi.fn();
    renderBar({ chameleonEnabled: true, federatedEnabled: true, onOpenFacilitySettings });
    const tab = screen.getByTestId('titlebar-tab-facilities');
    expect(tab).toHaveTextContent('Facilities');
    expect(tab).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(tab);
    expect(tab).toHaveAttribute('aria-expanded', 'true');
    const menu = screen.getByRole('menu', { name: 'Facilities' });
    expect(menu).toHaveTextContent('Chameleon Cloud');
    expect(menu).toHaveTextContent('Federated slices');
    expect(menu).not.toHaveTextContent('SPHERE');
    const items = screen.getAllByRole('menuitem').map((el) => el.getAttribute('data-testid'));
    expect(items).toEqual(['titlebar-facility-chameleon', 'titlebar-facility-slices', 'titlebar-add-facility']);
    fireEvent.click(screen.getByTestId('titlebar-add-facility'));
    expect(onOpenFacilitySettings).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('menu', { name: 'Facilities' })).not.toBeInTheDocument();
  });

  it('opens a facility view and closes the menu', () => {
    const onViewChange = vi.fn();
    renderBar({ sphereEnabled: true, onViewChange });
    fireEvent.click(screen.getByTestId('titlebar-tab-facilities'));
    expect(screen.queryByTestId('titlebar-facility-chameleon')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('titlebar-facility-sphere'));
    expect(onViewChange).toHaveBeenCalledWith('sphere');
    expect(screen.queryByRole('menu', { name: 'Facilities' })).not.toBeInTheDocument();
  });

  it('shows as the active tab with the facility name while that view is open', () => {
    renderBar({ chameleonEnabled: true, currentView: 'chameleon' });
    const tab = screen.getByTestId('titlebar-tab-facilities');
    expect(tab).toHaveTextContent('Chameleon');
    expect(tab).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('titlebar-tab-infrastructure')).not.toHaveAttribute('aria-current');
  });

  it('closes on Escape and on an outside click', () => {
    renderBar({ chameleonEnabled: true });
    fireEvent.click(screen.getByTestId('titlebar-tab-facilities'));
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('menu', { name: 'Facilities' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('titlebar-tab-facilities'));
    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole('menu', { name: 'Facilities' })).not.toBeInTheDocument();
  });
});

describe('TitleBar Ask LoomAI', () => {
  it('calls onAskLoomAI and reflects the panel state with aria-pressed', () => {
    const onAskLoomAI = vi.fn();
    renderBar({ onAskLoomAI, assistantOpen: false });
    const btn = screen.getByTestId('titlebar-ask-loomai');
    expect(btn).toHaveTextContent('Ask LoomAI');
    expect(btn).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(btn);
    expect(onAskLoomAI).toHaveBeenCalledTimes(1);
  });
});

describe('TitleBar AI tools menu', () => {
  function openAiMenu() {
    fireEvent.click(screen.getByTestId('titlebar-ai-tools-toggle'));
  }

  it('lists every tool when running locally', () => {
    const onLaunchAiTool = vi.fn();
    renderBar({ onLaunchAiTool });
    openAiMenu();
    expect(screen.getByText('LoomAI (full screen)')).toBeInTheDocument();
    expect(screen.getByText('OpenCode')).toBeInTheDocument();
    expect(screen.getByText('Claude Code')).toBeInTheDocument();
    expect(screen.queryByTestId('titlebar-local-tools-note')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('OpenCode'));
    expect(onLaunchAiTool).toHaveBeenCalledWith('opencode');
  });

  it('on the hub shows only the LoomAI assistant plus one note for local-only agents', () => {
    (window as any).__LOOMAI_BASE_PATH = '/user/test';
    renderBar();
    openAiMenu();
    expect(screen.getByText('LoomAI (full screen)')).toBeInTheDocument();
    expect(screen.queryByText('OpenCode')).not.toBeInTheDocument();
    const note = screen.getByTestId('titlebar-local-tools-note');
    expect(note).toHaveTextContent('2 coding agents');
    expect(note).toHaveAttribute('title', expect.stringContaining('OpenCode, Claude Code'));
  });

  it('on a hub pod behind the credential boundary offers the coding agents', () => {
    (window as any).__LOOMAI_BASE_PATH = '/user/test';
    (window as any).__LOOMAI_AGENT_BOUNDARY = true;
    const onLaunchAiTool = vi.fn();
    renderBar({ onLaunchAiTool });
    openAiMenu();
    expect(screen.getByText('OpenCode')).toBeInTheDocument();
    expect(screen.queryByTestId('titlebar-local-tools-note')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('OpenCode'));
    expect(onLaunchAiTool).toHaveBeenCalledWith('opencode');
  });

  it('opens a coding agent beside the slice views', () => {
    const onLaunchAiTool = vi.fn();
    const onOpenAiToolBeside = vi.fn();
    renderBar({ onLaunchAiTool, onOpenAiToolBeside });
    openAiMenu();
    expect(screen.queryByTestId('titlebar-ai-beside-loomai')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('titlebar-ai-beside-opencode'));
    expect(onOpenAiToolBeside).toHaveBeenCalledWith('opencode', 'OpenCode');
    expect(onLaunchAiTool).not.toHaveBeenCalled();
    expect(screen.queryByTestId('titlebar-ai-beside-opencode')).not.toBeInTheDocument(); // menu closed
  });

  it('shows no beside button without a handler', () => {
    renderBar();
    openAiMenu();
    expect(screen.queryByTestId('titlebar-ai-beside-opencode')).not.toBeInTheDocument();
  });
});

describe('TitleBar account pill', () => {
  it('keeps the token status visible on the bar and moves the email into the menu header', () => {
    renderBar();
    expect(screen.getByText('Active')).toBeInTheDocument();
    openAccountMenu();
    expect(screen.getByTestId('titlebar-account-header')).toHaveTextContent('user@example.org');
  });

  it('shows Expired when the token has expired', () => {
    renderBar({ tokenExpired: true });
    expect(screen.getByText('Expired')).toBeInTheDocument();
  });
});
