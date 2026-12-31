import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import ConfigureView from '../components/ConfigureView';
import * as api from '../api/client';
import { confirmDialog } from '../components/AppDialogProvider';

vi.mock('../components/ToolInstallOverlay', () => ({
  default: () => <div data-testid="tool-install-overlay" />,
}));

vi.mock('../api/client', () => ({
  getConfig: vi.fn(),
  listSliceKeySets: vi.fn(),
  getSettings: vi.fn(),
  getToolConfigs: vi.fn(),
  getHarnessStatuses: vi.fn(),
  syncHarnessDefaults: vi.fn(),
  resetHarnessDefaults: vi.fn(),
  getHarnessDocsUrl: vi.fn(),
  uninstallTool: vi.fn(),
  listUsers: vi.fn(),
  getAiModels: vi.fn(),
  getAgents: vi.fn(),
  getSkills: vi.fn(),
  getToolInstallStatus: vi.fn(),
  getProjects: vi.fn(),
  listSites: vi.fn(),
  listChameleonKeypairs: vi.fn(),
  uploadChameleonKeypairPrivateKey: vi.fn(),
  saveSettings: vi.fn(),
  saveConfig: vi.fn(),
  testAllSettings: vi.fn(),
  testSetting: vi.fn(),
  testCustomProvider: vi.fn(),
  resetToolConfig: vi.fn(),
  getOnboarding: vi.fn(() => Promise.resolve({ show_tour_on_login: true, capture_conversations: false, capture_conversations_answered: false, capture_configured: true })),
  updateOnboarding: vi.fn(),
  saveAiKey: vi.fn(),
  removeAiKey: vi.fn(),
  createLlmKey: vi.fn(),
}));

vi.mock('../components/AppDialogProvider', () => ({
  confirmDialog: vi.fn(),
}));

function mockSettings() {
  return {
    schema_version: 1,
    paths: {
      storage_dir: '/home/fabric/work',
      config_dir: '/home/fabric/work/fabric_config',
      artifacts_dir: '/home/fabric/work/my_artifacts',
      slices_dir: '/home/fabric/work/my_slices',
      notebooks_dir: '/home/fabric/work/notebooks',
      ai_tools_dir: '/home/fabric/work/.ai-tools',
      token_file: '/home/fabric/work/fabric_config/id_token.json',
      bastion_key_file: '/home/fabric/work/fabric_config/fabric_bastion_key',
      slice_keys_dir: '/home/fabric/work/fabric_config/slice_keys',
      ssh_config_file: '/home/fabric/work/fabric_config/ssh_config',
      log_file: '/tmp/fablib/fablib.log',
    },
    fabric: {
      project_id: 'project-1',
      bastion_username: 'user_0000000000',
      hosts: {
        credmgr: 'cm.fabric-testbed.net',
        orchestrator: 'orchestrator.fabric-testbed.net',
        core_api: 'uis.fabric-testbed.net',
        bastion: 'bastion.fabric-testbed.net',
        artifact_manager: 'artifacts.fabric-testbed.net',
      },
      logging: { level: 'INFO' },
      avoid_sites: [],
      ssh_command_line: 'ssh {{ _self_.username }}@{{ _self_.management_ip }}',
    },
    ai: {
      fabric_api_key: 'mock-key',
      nrp_api_key: '',
      ai_server_url: 'https://ai.fabric-testbed.net',
      nrp_server_url: 'https://ellm.nrp-nautilus.io',
      custom_providers: [],
      tools: { aider: true, opencode: true, crush: true, deepagents: true },
    },
    chameleon: { enabled: true, sites: {}, ssh_key_file: '' },
    services: { jupyter_port: 8889, model_proxy_port: 9199 },
    tool_configs: {},
    views: { federated_enabled: true },
  };
}

function renderConfigure() {
  return render(<ConfigureView onConfigured={() => {}} allProjects={[{ uuid: 'project-1', name: 'TestProject' } as any]} />);
}

describe('ConfigureView', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getConfig).mockResolvedValue({
      configured: true,
      has_token: true,
      has_bastion_key: true,
      has_slice_key: true,
      project_id: 'project-1',
      bastion_username: 'user_0000000000',
    } as any);
    vi.mocked(api.listSliceKeySets).mockResolvedValue([]);
    vi.mocked(api.getSettings).mockResolvedValue(mockSettings() as any);
    vi.mocked(api.getToolConfigs).mockResolvedValue([]);
    vi.mocked(api.getHarnessStatuses).mockResolvedValue({
      status: 'ok',
      workspace: '/home/fabric/work',
      home: '/home/fabric',
      harnesses: [
        {
          name: 'opencode',
          label: 'OpenCode',
          description: 'Terminal coding harness with provider, agent, skill, and MCP defaults.',
          status: 'configured',
          status_label: 'Configured',
          configured: true,
          needs_sync: false,
          expected_files: 4,
          configured_files: 4,
          stale_files: 0,
          user_modified_files: 0,
          docs_url: '/api/ai/tools/harnesses/opencode/docs',
          files: [],
        },
        {
          name: 'pi',
          label: 'Pi',
          description: 'Minimal Pi terminal harness with direct provider defaults and surface guard.',
          status: 'stale',
          status_label: 'Stale',
          configured: false,
          needs_sync: true,
          expected_files: 5,
          configured_files: 3,
          stale_files: 2,
          user_modified_files: 0,
          docs_url: '/api/ai/tools/harnesses/pi/docs',
          files: [{ root: 'workspace', path: 'pi/agent/models.json', state: 'missing', state_label: 'Missing', reason: 'Expected generated file is absent.' }],
        },
      ],
    } as any);
    vi.mocked(api.syncHarnessDefaults).mockResolvedValue({
      status: 'ok',
      workspace: '/home/fabric/work',
      home: '/home/fabric',
      harness: {
        name: 'pi',
        label: 'Pi',
        description: 'Minimal Pi terminal harness with direct provider defaults and surface guard.',
        status: 'configured',
        status_label: 'Configured',
        configured: true,
        needs_sync: false,
        expected_files: 5,
        configured_files: 5,
        stale_files: 0,
        user_modified_files: 0,
        docs_url: '/api/ai/tools/harnesses/pi/docs',
        files: [],
      },
    } as any);
    vi.mocked(api.resetHarnessDefaults).mockResolvedValue({
      status: 'ok',
      workspace: '/home/fabric/work',
      home: '/home/fabric',
      reset_files: 5,
      harness: {
        name: 'pi',
        label: 'Pi',
        description: 'Minimal Pi terminal harness with direct provider defaults and surface guard.',
        status: 'configured',
        status_label: 'Configured',
        configured: true,
        needs_sync: false,
        expected_files: 5,
        configured_files: 5,
        stale_files: 0,
        user_modified_files: 0,
        docs_url: '/api/ai/tools/harnesses/pi/docs',
        files: [],
      },
    } as any);
    vi.mocked(confirmDialog).mockResolvedValue(true);
    vi.mocked(api.getHarnessDocsUrl).mockReturnValue('/api/ai/tools/harnesses/pi/docs');
    vi.mocked(api.listUsers).mockResolvedValue({ users: [], active_user: null } as any);
    vi.mocked(api.getAiModels).mockResolvedValue({
      default: 'fabric/mock-model',
      fabric: [{ id: 'fabric/mock-model', healthy: true }],
      nrp: [],
      custom: {},
      has_key: { fabric: true, nrp: false },
      models: ['fabric/mock-model'],
      nrp_models: [],
    } as any);
    vi.mocked(api.getAgents).mockResolvedValue([]);
    vi.mocked(api.getSkills).mockResolvedValue([]);
    vi.mocked(api.getToolInstallStatus).mockResolvedValue({});
    vi.mocked(api.uninstallTool).mockResolvedValue({ status: 'uninstalled', tool: 'pi', removed_config_files: 0 } as any);
    vi.mocked(api.getProjects).mockResolvedValue({
      projects: [{ uuid: 'project-1', name: 'TestProject' }],
      bastion_login: 'user_0000000000',
      email: 'test@example.com',
      name: 'Test User',
    } as any);
    vi.mocked(api.listSites).mockResolvedValue([{ name: 'RENC' }, { name: 'TACC' }] as any);
    vi.mocked(api.listChameleonKeypairs).mockResolvedValue([]);
    vi.mocked(api.uploadChameleonKeypairPrivateKey).mockResolvedValue({
      status: 'saved',
      site: 'CHI@TACC',
      name: 'site-key',
      key_path: '/home/fabric/work/fabric_config/chameleon_key_CHI@TACC_site-key',
      has_private_key: true,
    } as any);
    vi.mocked(api.saveSettings).mockImplementation(async settings => settings as any);
    vi.mocked(api.saveConfig).mockResolvedValue({ status: 'saved', configured: true });
    vi.mocked(api.testAllSettings).mockResolvedValue({
      token: { ok: true, message: 'Token ok' },
      fablib: { ok: true, message: 'FABlib ok' },
    });
    vi.mocked(api.testCustomProvider).mockResolvedValue({
      ok: true,
      message: 'Reachable (1 models: resp-model; responses verified with resp-model)',
      endpoint_style: 'responses',
      model_type: 'responses',
      models: ['resp-model'],
      warnings: [],
    });
  });

  it('renders settings sections and runs the all-settings check', async () => {
    renderConfigure();

    expect(await screen.findByTestId('configure-view')).toBeInTheDocument();
    expect(screen.getAllByTestId('configure-section-tab').length).toBeGreaterThan(3);

    fireEvent.click(screen.getByTestId('configure-test-all'));

    await waitFor(() => expect(api.testAllSettings).toHaveBeenCalled());
    expect(await screen.findByText('token')).toBeInTheDocument();
    expect(screen.getByText(/FABlib ok/)).toBeInTheDocument();
  });

  it('saves unified settings and the legacy FABlib config', async () => {
    renderConfigure();

    // Save is disabled until the form is dirty (dirty-tracking) — edit a field.
    const bastion = await screen.findByTestId('configure-bastion-login');
    fireEvent.change(bastion, { target: { value: 'user_0000000001' } });

    const save = await screen.findByTestId('configure-save');
    await waitFor(() => expect(save).not.toBeDisabled());
    fireEvent.click(save);

    await waitFor(() => expect(api.saveSettings).toHaveBeenCalled());
    expect(api.saveConfig).toHaveBeenCalledWith(expect.objectContaining({
      project_id: 'project-1',
      bastion_username: 'user_0000000001',
    }));
  });

  it('edits and saves the agent lease limit', async () => {
    const settings = mockSettings();
    (settings.fabric as any).slice_policy = { max_lease_hours: 6 };
    vi.mocked(api.getSettings).mockResolvedValue(settings as any);

    renderConfigure();

    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'ai-tools')!);

    const input = await screen.findByTestId('agent-lease-hours-input');
    await waitFor(() => expect(input).toHaveValue(6));
    fireEvent.change(input, { target: { value: '24' } });

    const save = await screen.findByTestId('configure-save');
    await waitFor(() => expect(save).not.toBeDisabled());
    fireEvent.click(save);

    await waitFor(() => expect(api.saveSettings).toHaveBeenCalled());
    expect(api.saveSettings).toHaveBeenCalledWith(expect.objectContaining({
      fabric: expect.objectContaining({ slice_policy: { max_lease_hours: 24 } }),
    }));
  });

  it('saves the conversation-capture opt-in at once through the consent endpoint, never the full save', async () => {
    vi.mocked(api.getOnboarding).mockResolvedValue({
      show_tour_on_login: true, capture_conversations: false, capture_conversations_answered: false,
      capture_conversations_decided_at: null, capture_configured: true,
    });
    vi.mocked(api.updateOnboarding).mockResolvedValue({
      show_tour_on_login: true, capture_conversations: true, capture_conversations_answered: true,
      capture_conversations_decided_at: '2026-11-11T12:00:00Z', capture_configured: true,
    });
    renderConfigure();

    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'llms')!);

    const save = await screen.findByTestId('configure-save');
    const optIn = await screen.findByTestId('settings-capture-conversations');
    await waitFor(() => expect(optIn).not.toBeChecked());
    expect(screen.queryByTestId('settings-capture-not-collected')).not.toBeInTheDocument();

    fireEvent.click(optIn);
    await waitFor(() => expect(api.updateOnboarding).toHaveBeenCalledWith({ capture_conversations: true }));
    expect(await screen.findByTestId('settings-capture-status')).toHaveTextContent('Saved');
    expect(optIn).toBeChecked();
    expect(save).toBeDisabled();                  // consent is not part of the form's dirty state

    // A later full save (another field) does not carry ai.improvement.
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'ai-tools')!);
    const lease = await screen.findByTestId('agent-lease-hours-input');
    fireEvent.change(lease, { target: { value: '12' } });
    await waitFor(() => expect(save).not.toBeDisabled());
    fireEvent.click(save);
    await waitFor(() => expect(api.saveSettings).toHaveBeenCalled());
    const sent = vi.mocked(api.saveSettings).mock.calls[0][0] as any;
    expect(sent.ai.improvement).toBeUndefined();
  });

  it('says nothing is collected when the deployment has no conversation collector', async () => {
    vi.mocked(api.getOnboarding).mockResolvedValue({
      show_tour_on_login: true, capture_conversations: false, capture_conversations_answered: false,
      capture_conversations_decided_at: null, capture_configured: false,
    });
    renderConfigure();
    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'llms')!);
    expect(await screen.findByTestId('settings-capture-not-collected')).toHaveTextContent('Nothing is being collected in this deployment');
  });

  it('puts the opt-in back if saving it fails', async () => {
    vi.mocked(api.updateOnboarding).mockRejectedValue(new Error('offline'));
    renderConfigure();
    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'llms')!);
    const optIn = await screen.findByTestId('settings-capture-conversations');
    await waitFor(() => expect(optIn).not.toBeChecked());
    fireEvent.click(optIn);
    expect(await screen.findByTestId('settings-capture-status')).toHaveTextContent('Could not save');
    expect(optIn).not.toBeChecked();
  });

  it('defaults the harness command-approval checkbox on, enables Save when unticked, and saves false', async () => {
    renderConfigure();

    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'ai-tools')!);

    const save = await screen.findByTestId('configure-save');
    const approval = await screen.findByTestId('settings-harness-command-approval');
    // The mock settings omit the key: a missing value means approval is on.
    await waitFor(() => expect(approval).toBeChecked());
    expect(screen.getByText('Ask before coding agents run shell commands (recommended)')).toBeInTheDocument();
    expect(save).toBeDisabled();

    fireEvent.click(approval);
    await waitFor(() => expect(save).not.toBeDisabled());

    // Re-ticking returns to the saved value, so the form is clean again.
    fireEvent.click(approval);
    await waitFor(() => expect(save).toBeDisabled());

    fireEvent.click(approval);
    await waitFor(() => expect(save).not.toBeDisabled());
    fireEvent.click(save);

    await waitFor(() => expect(api.saveSettings).toHaveBeenCalledWith(expect.objectContaining({
      ai: expect.objectContaining({ harness_command_approval: false }),
    })));
  });

  it('shows the harness command-approval checkbox unticked when the setting is false', async () => {
    const settings = mockSettings();
    (settings.ai as any).harness_command_approval = false;
    vi.mocked(api.getSettings).mockResolvedValue(settings as any);

    renderConfigure();

    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'ai-tools')!);

    const approval = await screen.findByTestId('settings-harness-command-approval');
    await waitFor(() => expect(approval).not.toBeChecked());
    const save = await screen.findByTestId('configure-save');
    expect(save).toBeDisabled();

    fireEvent.click(approval);
    await waitFor(() => expect(save).not.toBeDisabled());
    fireEvent.click(save);

    await waitFor(() => expect(api.saveSettings).toHaveBeenCalledWith(expect.objectContaining({
      ai: expect.objectContaining({ harness_command_approval: true }),
    })));
  });

  it('opens on the section it is given', async () => {
    render(<ConfigureView onConfigured={vi.fn()} initialSection="llms" />);
    expect(await screen.findByTestId('settings-capture-conversations')).toBeInTheDocument();
  });

  it('re-enables the tour on login from Appearance and saves it server-side', async () => {
    const settings = mockSettings();
    (settings as any).ui = { show_tour_on_login: false };
    vi.mocked(api.getSettings).mockResolvedValue(settings as any);

    renderConfigure();
    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'appearance')!);

    const save = await screen.findByTestId('configure-save');
    const toggle = await screen.findByTestId('settings-show-tour-on-login');
    await waitFor(() => expect(toggle).not.toBeChecked());
    expect(save).toBeDisabled();

    fireEvent.click(toggle);
    await waitFor(() => expect(save).not.toBeDisabled());
    fireEvent.click(save);

    await waitFor(() => expect(api.saveSettings).toHaveBeenCalledWith(expect.objectContaining({
      ui: expect.objectContaining({ show_tour_on_login: true }),
    })));
  });

  it('tests and saves custom provider endpoint style', async () => {
    const settings = mockSettings();
    settings.ai.custom_providers = [{
      name: 'Local',
      base_url: 'https://provider.example',
      api_key: 'provider-key',
      endpoint_style: 'responses',
    }] as any;
    vi.mocked(api.getSettings).mockResolvedValue(settings as any);

    renderConfigure();

    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'llms')!);

    const baseUrl = await screen.findByDisplayValue('https://provider.example');
    const row = baseUrl.closest('div')!;
    fireEvent.click(within(row).getByRole('button', { name: 'Test' }));

    await waitFor(() => expect(api.testCustomProvider).toHaveBeenCalledWith(
      'https://provider.example',
      'provider-key',
      'responses',
    ));

    const endpointStyleSelect = row.querySelector('select[title="Endpoint style"]') as HTMLSelectElement;
    fireEvent.change(endpointStyleSelect, { target: { value: 'chat' } });

    const save = await screen.findByTestId('configure-save');
    await waitFor(() => expect(save).not.toBeDisabled());
    fireEvent.click(save);

    await waitFor(() => expect(api.saveSettings).toHaveBeenCalled());
    expect(api.saveSettings).toHaveBeenCalledWith(expect.objectContaining({
      ai: expect.objectContaining({
        custom_providers: [expect.objectContaining({
          name: 'Local',
          endpoint_style: 'chat',
        })],
      }),
    }));
  });

  it('shows managed harness status and syncs one harness', async () => {
    renderConfigure();

    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'ai-tools')!);

    const piRow = await screen.findByTestId('harness-row-pi');
    expect(within(piRow).getByText('Pi')).toBeInTheDocument();
    expect(within(piRow).getByText('Stale')).toBeInTheDocument();

    fireEvent.click(within(piRow).getByTestId('harness-sync-pi'));

    await waitFor(() => expect(api.syncHarnessDefaults).toHaveBeenCalledWith('pi'));
    expect(await screen.findByText('Pi harness defaults synced')).toBeInTheDocument();
    expect(api.getHarnessStatuses).toHaveBeenCalled();
  });

  it('resets one managed harness after confirmation', async () => {
    renderConfigure();

    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'ai-tools')!);

    const piRow = await screen.findByTestId('harness-row-pi');
    fireEvent.click(within(piRow).getByTestId('harness-reset-pi'));

    await waitFor(() => expect(confirmDialog).toHaveBeenCalledWith(
      expect.stringContaining('Reset Pi harness defaults'),
      expect.objectContaining({ tone: 'danger', confirmLabel: 'Reset' }),
    ));
    await waitFor(() => expect(api.resetHarnessDefaults).toHaveBeenCalledWith('pi'));
    expect(await screen.findByText('Pi harness defaults reset')).toBeInTheDocument();
  });

  it('uninstalls one managed harness and keeps configuration by default', async () => {
    vi.mocked(api.getToolInstallStatus).mockResolvedValue({
      pi: { installed: true, display_name: 'Pi', size_estimate: '~700 MB' },
    } as any);
    renderConfigure();

    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'ai-tools')!);

    const piRow = await screen.findByTestId('harness-row-pi');
    fireEvent.click(within(piRow).getByTestId('harness-uninstall-pi'));

    const heading = await screen.findByRole('heading', { name: 'Uninstall Pi' });
    const dialog = heading.parentElement!;
    expect(within(dialog).getByLabelText('Also remove harness configuration')).not.toBeChecked();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Uninstall' }));

    await waitFor(() => expect(api.uninstallTool).toHaveBeenCalledWith('pi', false));
    expect(await screen.findByText('Pi uninstalled')).toBeInTheDocument();
    expect(api.getHarnessStatuses).toHaveBeenCalled();
  });

  it('passes the remove-configuration option from the harness uninstall dialog', async () => {
    vi.mocked(api.getToolInstallStatus).mockResolvedValue({
      pi: { installed: true, display_name: 'Pi', size_estimate: '~700 MB' },
    } as any);
    renderConfigure();

    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'ai-tools')!);

    const piRow = await screen.findByTestId('harness-row-pi');
    fireEvent.click(within(piRow).getByTestId('harness-uninstall-pi'));

    const heading = await screen.findByRole('heading', { name: 'Uninstall Pi' });
    const dialog = heading.parentElement!;
    fireEvent.click(within(dialog).getByLabelText('Also remove harness configuration'));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Uninstall' }));

    await waitFor(() => expect(api.uninstallTool).toHaveBeenCalledWith('pi', true));
  });


  it('uploads a private key for a registered Chameleon keypair', async () => {
    const settings = mockSettings();
    settings.chameleon = {
      enabled: true,
      ssh_key_file: '',
      sites: {
        'CHI@TACC': {
          auth_type: 'application_credential',
          auth_url: 'https://chi.tacc.chameleoncloud.org:5000/v3',
          app_credential_id: 'app-id',
          app_credential_secret: 'app-credential-fixture',
          project_id: 'project-id',
          default_key_name: 'site-key',
        },
      },
    } as any;
    vi.mocked(api.getSettings).mockResolvedValue(settings as any);
    vi.mocked(api.listChameleonKeypairs).mockResolvedValue([
      { name: 'site-key', fingerprint: 'aa:bb', _site: 'CHI@TACC', has_private_key: false },
    ] as any);

    renderConfigure();

    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'chameleon')!);

    await screen.findByText('private key missing');
    const keyFile = new File(['test-private-key-placeholder\n'], 'site-key.pem', { type: 'text/plain' });
    fireEvent.change(screen.getByTestId('chameleon-keypair-private-key-CHI@TACC-site-key'), {
      target: { files: [keyFile] },
    });

    await waitFor(() => expect(api.uploadChameleonKeypairPrivateKey).toHaveBeenCalledWith('CHI@TACC', 'site-key', keyFile));
    expect(await screen.findByText('Private key saved')).toBeInTheDocument();
  });

  it('saves a per-site Chameleon default SSH key', async () => {
    const settings = mockSettings();
    settings.chameleon = {
      enabled: true,
      ssh_key_file: '',
      sites: {
        'CHI@TACC': {
          auth_type: 'application_credential',
          auth_url: 'https://chi.tacc.chameleoncloud.org:5000/v3',
          app_credential_id: 'app-id',
          app_credential_secret: 'app-credential-fixture',
          project_id: 'project-id',
          default_key_name: '',
        },
      },
    } as any;
    vi.mocked(api.getSettings).mockResolvedValue(settings as any);
    vi.mocked(api.listChameleonKeypairs).mockResolvedValue([
      { name: 'site-key', _site: 'CHI@TACC' },
      { name: 'loomai-key', _site: 'CHI@TACC' },
    ] as any);

    renderConfigure();

    const tabs = await screen.findAllByTestId('configure-section-tab');
    fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'chameleon')!);

    await waitFor(() => expect(api.listChameleonKeypairs).toHaveBeenCalledWith('CHI@TACC'));
    await screen.findAllByText('site-key');
    fireEvent.change(screen.getByTestId('chameleon-default-key-CHI@TACC'), { target: { value: 'site-key' } });

    const save = await screen.findByTestId('configure-save');
    await waitFor(() => expect(save).not.toBeDisabled());
    fireEvent.click(save);

    await waitFor(() => expect(api.saveSettings).toHaveBeenCalled());
    expect(api.saveSettings).toHaveBeenCalledWith(expect.objectContaining({
      chameleon: expect.objectContaining({
        sites: expect.objectContaining({
          'CHI@TACC': expect.objectContaining({ default_key_name: 'site-key' }),
        }),
      }),
    }));
  });
  describe('model API keys', () => {
    const openLlms = async () => {
      renderConfigure();
      const tabs = await screen.findAllByTestId('configure-section-tab');
      fireEvent.click(tabs.find(tab => tab.getAttribute('data-section') === 'llms')!);
      return screen.findByTestId('ai-key-input-fabric');
    };

    it('saves a pasted key from its own card and refreshes the status', async () => {
      vi.mocked(api.saveAiKey).mockResolvedValue({ status: 'ok', saved: true, checked: true, message: 'Key accepted (12 models)', model_count: 12 });
      const input = await openLlms();
      const callsBefore = vi.mocked(api.getConfig).mock.calls.length;
      fireEvent.change(input, { target: { value: '  sk-abc12345 ' } });
      fireEvent.click(screen.getByTestId('ai-key-save-fabric'));
      await waitFor(() => expect(api.saveAiKey).toHaveBeenCalledWith('fabric', '  sk-abc12345 ', false));
      expect(await screen.findByTestId('ai-key-note-fabric')).toHaveTextContent('Saved. Key accepted (12 models)');
      expect(input).toHaveValue('');
      await waitFor(() => expect(vi.mocked(api.getConfig).mock.calls.length).toBeGreaterThan(callsBefore));
      expect(api.saveSettings).not.toHaveBeenCalled();
    });

    it('keeps the field and says why when the provider rejects the key', async () => {
      vi.mocked(api.saveAiKey).mockRejectedValue(new Error('The FABRIC AI server rejected this key (401)'));
      const input = await openLlms();
      fireEvent.change(input, { target: { value: 'sk-wrong123' } });
      fireEvent.keyDown(input, { key: 'Enter' });
      expect(await screen.findByTestId('ai-key-note-fabric')).toHaveTextContent('rejected this key (401)');
      expect(input).toHaveValue('sk-wrong123');
    });

    it('tests the key in the field, or the saved key when the field is empty', async () => {
      vi.mocked(api.testSetting).mockResolvedValue({ ok: true, message: 'Key accepted (3 models)' } as any);
      vi.mocked(api.getConfig).mockResolvedValue({ configured: true, has_token: true, ai_api_key_set: true } as any);
      const input = await openLlms();
      fireEvent.change(input, { target: { value: 'sk-candidate1' } });
      fireEvent.click(screen.getByTestId('ai-key-test-fabric'));
      await waitFor(() => expect(api.testSetting).toHaveBeenCalledWith('ai_server', { api_key: 'sk-candidate1' }));
      expect(await screen.findByTestId('ai-key-note-fabric')).toHaveTextContent('The key in the field: Key accepted');
      fireEvent.change(input, { target: { value: '' } });
      fireEvent.click(screen.getByTestId('ai-key-test-fabric'));
      await waitFor(() => expect(api.testSetting).toHaveBeenLastCalledWith('ai_server', undefined));
    });

    it('lets a FABRIC token be created whatever the project list says while logged in', async () => {
      await openLlms();
      expect(screen.getByTestId('ai-key-create-fabric')).not.toBeDisabled();
    });

    it('never sends a typed key with the page-wide save', async () => {
      const input = await openLlms();
      fireEvent.change(input, { target: { value: 'sk-typed-not-saved' } });
      const save = await screen.findByTestId('configure-save');
      expect(save).toBeDisabled();  // a typed key is not a pending page change
      fireEvent.click(screen.getAllByTestId('configure-section-tab').find(t => t.getAttribute('data-section') === 'ai-tools')!);
      fireEvent.change(await screen.findByTestId('agent-lease-hours-input'), { target: { value: '12' } });
      await waitFor(() => expect(save).not.toBeDisabled());
      fireEvent.click(save);
      await waitFor(() => expect(api.saveSettings).toHaveBeenCalled());
      const sent = vi.mocked(api.saveSettings).mock.calls[0][0] as any;
      expect(sent.ai.fabric_api_key).toBe('********');  // the server keeps what is stored
      expect(sent.ai.nrp_api_key).toBe('********');
      expect(JSON.stringify(vi.mocked(api.saveConfig).mock.calls)).not.toContain('sk-typed-not-saved');
    });

    it('a key action keeps the unsaved edits elsewhere on the page', async () => {
      vi.mocked(api.saveAiKey).mockResolvedValue({ status: 'ok', saved: true, checked: true, message: 'Key accepted (1 models)' });
      const input = await openLlms();
      const tabs = screen.getAllByTestId('configure-section-tab');
      fireEvent.click(tabs.find(t => t.getAttribute('data-section') === 'ai-tools')!);
      fireEvent.change(await screen.findByTestId('agent-lease-hours-input'), { target: { value: '12' } });
      const settingsLoads = vi.mocked(api.getSettings).mock.calls.length;
      fireEvent.click(tabs.find(t => t.getAttribute('data-section') === 'llms')!);
      fireEvent.change(await screen.findByTestId('ai-key-input-fabric'), { target: { value: 'sk-newkey-123' } });
      fireEvent.click(screen.getByTestId('ai-key-save-fabric'));
      expect(await screen.findByTestId('ai-key-note-fabric')).toHaveTextContent('Saved');
      expect(vi.mocked(api.getSettings).mock.calls.length).toBe(settingsLoads);
      fireEvent.click(tabs.find(t => t.getAttribute('data-section') === 'ai-tools')!);
      expect(await screen.findByTestId('agent-lease-hours-input')).toHaveValue(12);
      expect(await screen.findByTestId('configure-save')).not.toBeDisabled();
      void input;
    });
  });
});
