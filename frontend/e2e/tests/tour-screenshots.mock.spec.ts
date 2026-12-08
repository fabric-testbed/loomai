/**
 * Regenerates the six images shown in the "Discover LoomAI" onboarding tour
 * (frontend/public/tours/overview-*.png) from the mocked frontend: no backend,
 * no login, neutral fake data only.
 *
 *   UPDATE_TOUR_SCREENSHOTS=1 npx playwright test -c e2e/playwright.config.ts \
 *     --project=mocked-e2e tour-screenshots
 *
 * The topology fixture (e2e/fixtures/tour-gpu-pipeline-slice.json) was produced
 * by backend/app/graph_builder.build_graph, so the graph matches what the real
 * backend sends for the same slice.
 */
import { expect, test, type Page, type Route } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { mockAllApis } from '../fixtures/api-mocks';
import { openTitleView } from '../helpers/gui-helpers';
import {
  configStatus,
  makeArtifact,
  makeDefaultApiScenario,
  makeFileEntry,
  makeRemoteArtifact,
} from '../fixtures/test-data';

const gpuPipelineSlice = JSON.parse(readFileSync(
  fileURLToPath(new URL('../fixtures/tour-gpu-pipeline-slice.json', import.meta.url)),
  'utf8',
));

const outDir = process.env.TOUR_SCREENSHOT_DIR
  || fileURLToPath(new URL('../../public/tours/', import.meta.url));
const outPath = (name: string) => path.join(outDir, name);

const VIEWPORT = { width: 1280, height: 800 };

const tourConfigStatus = {
  ...configStatus,
  project_id: 'tour-project',
  token_info: {
    ...configStatus.token_info,
    email: '',
    name: 'Docs User',
    projects: [{ uuid: 'tour-project', name: 'Docs Project' }],
  },
};

function site(name: string, lat: number, lon: number, hosts: number, coresAvail: number, coresCap: number) {
  return {
    name, lat, lon, state: 'Active', hosts,
    cores_available: coresAvail, cores_capacity: coresCap,
    ram_available: coresAvail * 4, ram_capacity: coresCap * 4,
    disk_available: coresAvail * 40, disk_capacity: coresCap * 40,
  };
}

const tourSites = [
  site('TACC', 30.39, -97.73, 6, 192, 256),
  site('STAR', 41.88, -87.63, 4, 128, 192),
  site('MASS', 42.36, -71.06, 3, 96, 160),
  site('RENC', 35.78, -78.64, 4, 120, 200),
  site('UTAH', 40.77, -111.89, 5, 160, 256),
  site('UCSD', 32.88, -117.23, 3, 88, 160),
  site('SEAT', 47.61, -122.33, 2, 64, 128),
  site('DALL', 32.78, -96.80, 3, 72, 160),
  site('ATLA', 33.75, -84.39, 3, 104, 160),
  site('WASH', 38.90, -77.04, 4, 136, 192),
  site('NEWY', 40.71, -74.01, 3, 80, 160),
  site('KANS', 39.10, -94.58, 2, 56, 128),
  site('GATECH', 33.78, -84.40, 3, 90, 160),
  site('CLEM', 34.68, -82.84, 2, 60, 128),
];

const tourLinks = [
  ['SEAT', 'UTAH'], ['UTAH', 'UCSD'], ['UTAH', 'KANS'], ['KANS', 'STAR'], ['KANS', 'DALL'],
  ['DALL', 'TACC'], ['DALL', 'ATLA'], ['STAR', 'NEWY'], ['STAR', 'WASH'], ['WASH', 'RENC'],
  ['WASH', 'NEWY'], ['NEWY', 'MASS'], ['ATLA', 'RENC'], ['ATLA', 'GATECH'], ['ATLA', 'CLEM'],
].map(([site_a, site_b]) => ({ site_a, site_b }));

function remote(title: string, category: string, short: string, tags: string[], downloads: number, author: string) {
  return makeRemoteArtifact(title, {
    category,
    description_short: short,
    description_long: short,
    tags,
    artifact_downloads_active: downloads,
    authors: [{ name: author, affiliation: 'FABRIC' }],
  });
}

const tourRemoteArtifacts = [
  remote('Hello, FABRIC', 'weave', 'Single-node starter weave: provision a VM and run your first command.', ['tutorial', 'loomai:weave'], 128, 'Docs User'),
  remote('iPerf3 Bandwidth Test', 'weave', 'Two nodes across sites on an L2 network with an automated iperf3 sweep.', ['experiment', 'loomai:weave'], 64, 'Sample Author'),
  remote('GPU Training Pipeline', 'weave', 'Ingest, train and serve a model across two sites with RTX 6000 and T4 GPUs.', ['experiment', 'loomai:weave'], 41, 'Sample Author'),
  remote('P4 Switch Lab', 'weave', 'BMv2 P4 switch topology with host traffic generators.', ['education', 'loomai:weave'], 37, 'Course Staff'),
  remote('FABlib Basics Notebook', 'notebook', 'Interactive notebook covering slice creation, SSH and teardown with FABlib.', ['tutorial'], 92, 'Docs User'),
  remote('Telemetry Dashboard Notebook', 'notebook', 'Collect node_exporter metrics and plot them inline.', ['example'], 23, 'Sample Author'),
  remote('Docker Install', 'recipe', 'Install Docker Engine on Ubuntu, Rocky and Debian VMs.', ['loomai:recipe'], 75, 'Course Staff'),
  remote('CUDA Ubuntu 22 VM', 'vm-template', 'Ubuntu 22.04 VM with NVIDIA drivers and CUDA toolkit preinstalled.', ['loomai:vm'], 30, 'Sample Author'),
];

const weaveRun = {
  run_id: 'run-gpu-pipeline-1',
  weave_dir_name: 'GPU_Training_Pipeline',
  weave_name: 'GPU Training Pipeline',
  script: 'weave.sh',
  slice_name: 'gpu-pipeline',
  status: 'done',
  started_at: '2026-11-10T14:00:00Z',
  finished_at: '2026-11-10T14:22:00Z',
  exit_code: 0,
};

const weaveRunOutput = [
  '### PROGRESS: Creating slice gpu-pipeline (4 nodes, 2 sites)',
  'Resolved @train -> TACC, @serve -> STAR',
  'Submitting slice... state: Configuring',
  '### PROGRESS: Waiting for StableOK',
  'Slice gpu-pipeline is StableOK (4/4 nodes Active)',
  '### PROGRESS: Configuring networks',
  'trainer: 192.168.20.1/24 on wan-l2',
  'inference: 192.168.20.2/24 on wan-l2',
  'storage: 192.168.20.3/24 on wan-l2',
  '### PROGRESS: Installing CUDA and PyTorch on trainer, inference',
  'trainer: nvidia-smi OK (Quadro RTX 6000, 24576 MiB)',
  'inference: nvidia-smi OK (Tesla T4, 15360 MiB)',
  '### PROGRESS: Training model (epoch 3/10)',
  'epoch 1  loss 0.912  acc 0.71',
  'epoch 2  loss 0.604  acc 0.82',
  'epoch 3  loss 0.471  acc 0.87',
  '### PROGRESS: Serving model on inference',
  'inference: model server listening on 192.168.20.2:8080',
  '### PROGRESS: Experiment complete, results saved to results/run-1',
  '',
].join('\n');

function makeTourScenario() {
  const pipelineTemplate = {
    name: 'GPU Training Pipeline',
    description: 'Ingest, train and serve a model across two sites.',
    description_short: 'Ingest, train and serve a model across two sites.',
    category: 'weave',
    dir_name: 'GPU_Training_Pipeline',
    has_template: true,
    starred: true,
  };
  return makeDefaultApiScenario({
    configStatus: tourConfigStatus,
    // FABRIC-only: keeps the map to FABRIC sites and the title bar uncluttered.
    chameleonStatus: { enabled: false, configured: false, sites: {} },
    viewsStatus: { fabric_enabled: true, chameleon_enabled: false, federated_enabled: false },
    chameleonSlices: [],
    federatedSlices: [],
    sites: tourSites,
    links: tourLinks,
    slices: [gpuPipelineSlice],
    remoteArtifacts: tourRemoteArtifacts,
    artifacts: [
      makeArtifact('GPU Training Pipeline', { category: 'weave', dir_name: 'GPU_Training_Pipeline', description_short: 'Ingest, train and serve a model across two sites.' }),
      makeArtifact('Hello, FABRIC', { category: 'weave', dir_name: 'Hello_FABRIC', description_short: 'Single-node starter weave.' }),
    ],
    templates: [
      pipelineTemplate,
      { name: 'Hello, FABRIC', description: 'Single-node starter weave.', description_short: 'Single-node starter weave.', category: 'weave', dir_name: 'Hello_FABRIC', has_template: true, starred: false },
      { name: 'iPerf3 Bandwidth Test', description: 'Two nodes with an iperf3 sweep.', description_short: 'Two nodes with an iperf3 sweep.', category: 'weave', dir_name: 'iPerf3_Bandwidth_Test', has_template: true, starred: false },
    ],
    files: [
      makeFileEntry('my_artifacts', 'dir'),
      makeFileEntry('my_slices', 'dir'),
      makeFileEntry('notebooks', 'dir'),
      makeFileEntry('results', 'dir'),
      makeFileEntry('train.py'),
      makeFileEntry('requirements.txt'),
      makeFileEntry('README.md'),
    ],
    vmFiles: [
      makeFileEntry('model.pt'),
      makeFileEntry('train.log'),
      makeFileEntry('data', 'dir'),
      makeFileEntry('checkpoints', 'dir'),
    ],
  });
}

async function hideDevOverlays(page: Page) {
  await page.addStyleTag({
    content: [
      'button[aria-label="Open Next.js Dev Tools"]',
      'nextjs-portal',
      '[data-nextjs-devtools-button]',
      '[data-nextjs-toast]',
      '{ display: none !important; visibility: hidden !important; }',
    ].join(' '),
  });
  await page.locator('nextjs-portal, [data-nextjs-devtools-button], [data-nextjs-toast]')
    .evaluateAll(elements => elements.forEach(element => element.remove()))
    .catch(() => {});
}

type PanelState = { editor?: boolean; template?: boolean };
type Clip = { x: number; y: number; width: number; height: number };

async function preparePage(
  page: Page,
  options: {
    scenario?: Record<string, unknown>;
    /** Which side panels start open (all closed by default). */
    panels?: PanelState;
    /** Extra routes; registered after mockAllApis so they take precedence. */
    beforeGoto?: () => Promise<unknown>;
  } = {},
) {
  page.on('pageerror', error => console.log(`[pageerror] ${error.message}`));
  await page.addInitScript((panels: PanelState) => {
    window.localStorage.setItem('theme', 'light');
    window.localStorage.setItem('poll-interval', '0');
    window.localStorage.setItem('fabric-panel-layout', JSON.stringify({
      editor: { side: 'left', collapsed: !panels.editor, width: 280, order: 0 },
      template: { side: 'right', collapsed: !panels.template, width: 300, order: 0 },
      chat: { side: 'right', collapsed: true, width: 420, order: 1 },
      console: { side: 'right', collapsed: true, width: 380, order: 2 },
      details: { side: 'right', collapsed: true, width: 300, order: 3 },
    }));
  }, options.panels || {});
  const scenario = await mockAllApis(page, { ...makeTourScenario(), ...(options.scenario || {}) } as any);
  if (options.beforeGoto) await options.beforeGoto();
  await page.goto('/');
  await hideDevOverlays(page);
  await expect(page.locator('img[alt="LoomAI"]').first()).toBeVisible();
  return scenario;
}

async function openSliceTab(page: Page, tab: 'topology' | 'storage') {
  await openTitleView(page, /FABRIC/);
  await page.getByTestId('fabric-bar-slice-select').selectOption(gpuPipelineSlice.id);
  await page.locator(`[data-testid="fabric-bar-tab"][data-tab="${tab}"]`).click();
}

/** The force-directed layout reads best for this 4-node, 2-network slice. */
async function useColaLayout(page: Page) {
  await expect(page.getByTestId('topology-panel')).toBeVisible();
  await page.getByTestId('topology-layout-select').selectOption('cola', { force: true });
  await page.waitForTimeout(2500);
  await page.getByTestId('topology-fit').click();
  await page.waitForTimeout(800);
}

async function shoot(page: Page, name: string, clip: Clip) {
  await hideDevOverlays(page);
  await page.mouse.move(0, VIEWPORT.height - 1);
  // The map is photographic basemap imagery: as PNG it is ~1 MB, as JPEG ~120 KB.
  const jpeg = name.endsWith('.jpg');
  await page.screenshot({
    path: outPath(name),
    animations: 'disabled',
    scale: 'css',
    clip,
    ...(jpeg ? { type: 'jpeg' as const, quality: 82 } : {}),
  });
}

test.describe('Discover LoomAI tour screenshots', () => {
  test.skip(process.env.UPDATE_TOUR_SCREENSHOTS !== '1', 'Set UPDATE_TOUR_SCREENSHOTS=1 to regenerate the tour images.');
  test.use({ deviceScaleFactor: 1, viewport: VIEWPORT });

  test.beforeAll(async () => {
    await mkdir(outDir, { recursive: true });
  });

  test('topology editor', async ({ page }) => {
    await preparePage(page, { panels: { editor: true } });
    await openSliceTab(page, 'topology');
    await useColaLayout(page);
    await shoot(page, 'overview-topology.png', { x: 0, y: 48, width: 1256, height: 700 });
  });

  test('infrastructure map', async ({ page }) => {
    await preparePage(page);
    await openTitleView(page, /FABRIC/);
    await page.locator('[data-testid="fabric-bar-tab"][data-tab="map"]').click();
    await expect(page.locator('.leaflet-container').first()).toBeVisible();
    // Wait for the basemap tiles so the image never shows a half-loaded map.
    await page.waitForFunction(() => {
      const tiles = Array.from(document.querySelectorAll<HTMLImageElement>('.leaflet-tile'));
      return tiles.length > 0 && tiles.every(tile => tile.complete);
    }, undefined, { timeout: 20_000 });
    await page.waitForTimeout(800);
    await shoot(page, 'overview-map.jpg', { x: 25, y: 86, width: 1230, height: 662 });
  });

  test('assistant conversation', async ({ page }) => {
    const answer = [
      { tool_call: { name: 'query_sites', arguments: { component: 'GPU', min_count: 2 } } },
      { tool_result: { name: 'query_sites', result: '3 sites match', summary: '3 sites with 2+ free GPUs' } },
      { content: 'Three sites have at least **2 free GPUs** right now:\n\n' },
      { content: '- **TACC**: 4 free (RTX 6000)\n- **UTAH**: 3 free (Tesla T4)\n- **WASH**: 2 free (A30)\n\n' },
      { content: 'TACC has the most headroom. Want me to draft a 2-node slice there with one RTX 6000 per node?' },
    ];
    await preparePage(page, {
      beforeGoto: () => page.route('**/api/ai/chat/stream', (route: Route) => route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: answer.map(chunk => `data: ${JSON.stringify(chunk)}\n\n`).join('') + 'data: [DONE]\n\n',
      })),
    });
    await openSliceTab(page, 'topology');
    await page.getByTestId('titlebar-ask-loomai').click();
    const input = page.getByTestId('ai-chat-input');
    await expect(input).toBeVisible();
    await useColaLayout(page);
    await input.fill('Find a site with 2 free GPUs');
    await page.getByTestId('ai-chat-send').click();
    await expect(page.getByTestId('ai-chat-message').last()).toContainText('TACC has the most headroom');
    await page.waitForTimeout(800);
    await shoot(page, 'overview-ai-tools.png', { x: 380, y: 0, width: 900, height: 640 });
  });

  test('artifact marketplace', async ({ page }) => {
    await preparePage(page);
    await openTitleView(page, /Marketplace/);
    await expect(page.getByTestId('libraries-view')).toBeVisible();
    await page.getByRole('button', { name: /FABRIC Marketplace/ }).click();
    await expect(page.getByTestId('library-marketplace-card')).toHaveCount(tourRemoteArtifacts.length);
    await page.waitForTimeout(800);
    await shoot(page, 'overview-artifacts.png', { x: 0, y: 0, width: 1256, height: 690 });
  });

  test('weave run log', async ({ page }) => {
    await preparePage(page, {
      panels: { template: true },
      scenario: { backgroundRuns: [weaveRun] },
      beforeGoto: () => page.route('**/api/templates/*/weave-log**', (route: Route) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ output: weaveRunOutput, offset: weaveRunOutput.length }),
      })),
    });
    await openSliceTab(page, 'topology');
    // Selecting a slice from the dropdown does not validate it, which leaves a
    // red dot on the console's Validation tab; a refresh runs validation.
    await page.getByTestId('fabric-bar-refresh-slices').click();
    await useColaLayout(page);
    const card = page.locator('[data-help-id="templates.panel"] .template-card')
      .filter({ hasText: 'GPU Training Pipeline' });
    await expect(card).toBeVisible();
    await card.getByTitle('More actions').click();
    await card.getByRole('button', { name: 'View Log' }).click();
    await expect(page.getByText('Training model (epoch 3/10)')).toBeVisible();
    await page.waitForTimeout(800);
    await shoot(page, 'overview-weave-deploy.png', { x: 0, y: 48, width: 1280, height: 728 });
  });

  test('file manager', async ({ page }) => {
    await preparePage(page);
    await openSliceTab(page, 'storage');
    await expect(page.getByText('train.py')).toBeVisible();
    await expect(page.getByText('model.pt')).toBeVisible();
    await page.waitForTimeout(800);
    await shoot(page, 'overview-jupyter.png', { x: 25, y: 48, width: 1230, height: 440 });
  });
});
