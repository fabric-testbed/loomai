# FABRIC Web GUI — Architecture

## Overview

**fabric-webgui** is a standalone web application that replicates the Jupyter-based **fabvis** GUI (from `fabrictestbed-extensions` fabvis branch) as a browser application. It provides a three-panel topology editor with Cytoscape.js graph visualization, a geographic Leaflet map view, tabular sliver views, file management, AI coding assistants, guided tours, an artifact marketplace, and a landing page for building FABRIC network experiments.

**Target users**: FABRIC testbed researchers who need a visual interface for creating, managing, and monitoring network experiment slices.

**What it replaces**: The fabvis Jupyter widget, providing the same visual language and interaction patterns in a deployable web app.

## System Architecture

```
┌─────────────────────────────────────────────────────────────┐
│  Browser (React 18 + TypeScript)                            │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌───────────────┐  │
│  │Cytoscape │ │ Leaflet  │ │ xterm.js │ │ CodeMirror 6  │  │
│  │  Graph   │ │   Map    │ │ Terminal │ │  File Editor  │  │
│  └──────────┘ └──────────┘ └──────────┘ └───────────────┘  │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ AI Tools │ (LoomAI, Antigravity, Codex, Aider, OpenCode, │
│  │          │  Crush, Deep Agents, Claude Code; Jupyter AI)  │
│  └──────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────┐   │
│  │          App.tsx (state orchestration)                │   │
│  └──────────────────────────────────────────────────────┘   │
└────────────────────────┬────────────────────────────────────┘
                         │ HTTP (fetch) + WebSocket (xterm, logs)
                         │ /api/* and /ws/*
┌────────────────────────┴────────────────────────────────────┐
│  nginx (port 3000)                                          │
│  Static files + reverse proxy to backend                    │
└────────────────────────┬────────────────────────────────────┘
                         │
┌────────────────────────┴────────────────────────────────────┐
│  FastAPI Backend (port 8000)                                │
│  ┌──────────────┐ ┌──────────────┐ ┌──────────────────┐    │
│  │ FABlib Mgr   │ │ Slice Serial │ │  Graph Builder   │    │
│  │ (singleton)  │ │  (no SSH)    │ │ (Cytoscape JSON) │    │
│  └──────────────┘ └──────────────┘ └──────────────────┘    │
│  ┌──────────────┐ ┌──────────────┐ ┌──────────────────┐    │
│  │Site Resolver │ │Slice Registry│ │Monitoring Manager│    │
│  │(group→site)  │ │(JSON persist)│ │(node_exporter)   │    │
│  └──────────────┘ └──────────────┘ └──────────────────┘    │
│  18 route modules (slices, resources, templates, ...)       │
└────────────────────────┬────────────────────────────────────┘
                         │ FABlib Python API + SSH
┌────────────────────────┴────────────────────────────────────┐
│  FABRIC Testbed (Orchestrator, Sites, VMs)                  │
└─────────────────────────────────────────────────────────────┘
```

## Backend Deep Dive

### Core Modules (`backend/app/`)

| Module | Purpose |
|--------|---------|
| `main.py` | FastAPI app entry point. Mounts all routers, CORS middleware, static files. Defines `GET /api/health` and `GET /metrics`. |
| `fablib_manager.py` | Thread-safe singleton `FablibManager`. Loads `fabric_rc` into `os.environ`, rewrites host paths for Docker, manages multi-key-set SSH system. `get_fablib()` / `reset_fablib()` / `is_configured()`. |
| `slice_serializer.py` | Converts FABlib objects (Slice, Node, Network, Component, Interface, FacilityPort) to JSON-serializable dicts. Reads FIM capacities directly — never triggers SSH calls. |
| `graph_builder.py` | Converts `slice_to_dict()` output to Cytoscape.js graph JSON (`{nodes, edges}`). Maps reservation states to fabvis-matching colors (teal=OK, orange=configuring, red=error, grey=nascent). Creates VM nodes, component badges, network nodes, facility port nodes, and interface edges. |
| `site_resolver.py` | Resolves `@group` co-location tags and `auto` specs to concrete FABRIC sites using live availability with host-level feasibility checks. Groups resolved heaviest-first, then auto nodes. |
| `slice_registry.py` | Thread-safe persistent JSON registry (`registry.json`). Maps slice names to UUIDs, states, project IDs, archived status. Atomic writes via `.tmp` + `os.replace()`. |
| `monitoring_manager.py` | Singleton that installs `node_exporter` via Docker on VMs, scrapes Prometheus metrics over SSH every 15s, stores 60-min rolling time-series. Computes CPU%, memory%, load averages, per-interface network byte rates. |
| `user_context.py` | Manages storage paths and token resolution. Single-user layout under `FABRIC_STORAGE_DIR`. |
| `failure_explainer.py` | Catalog of regex matchers over FABRIC failure text (orchestrator/broker notices, FABlib SSH errors, boot-config output, weave log tails) → `{category, cause, action, source, matched, raw}`. A cause is never returned without an action; source-specific fallbacks point to the assistant or the FABRIC forum. `slice_serializer` attaches it to each `error_messages[]` entry (`explanation`) and node (`error_explanation`). |
| `feedback_episodes.py` | "Did the assistant help?" episodes keyed by slice UUID: opened when the user asks the assistant about a failed slice, linked to chat turns by Langfuse trace id, one dismissable question after a quiet period (`LOOMAI_FEEDBACK_PROMPT_DELAY_SECONDS`, default 600; `LOOMAI_FEEDBACK_PROMPTS=0` hides prompts). Stored in `.loomai/feedback_episodes.jsonl`. |

### Route Modules — Endpoint Reference

#### Slices (`routes/slices.py` → `/api`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/slices` | List all slices (FABlib + registry merge, includes drafts) |
| POST | `/slices` | Create a new empty draft slice (`?name=`) |
| GET | `/slices/{name}` | Get full slice data with Cytoscape.js graph |
| POST | `/slices/{name}/submit` | Submit slice to FABRIC (create or modify) |
| POST | `/slices/{name}/refresh` | Refresh slice state from FABRIC |
| POST | `/slices/{name}/resolve-sites` | Re-resolve site group assignments |
| DELETE | `/slices/{name}` | Delete a slice (draft or submitted) |
| POST | `/slices/{name}/renew` | Renew slice lease |
| POST | `/slices/{name}/archive` | Archive (hide without deleting) |
| GET | `/slices/{name}/validate` | Validate topology, return errors/warnings |
| POST | `/slices/{name}/clone` | Clone as a new draft |
| GET | `/slices/{name}/export` | Export as `.fabric.json` download |
| POST | `/slices/{name}/save-to-storage` | Export and save to container storage |
| POST | `/slices/archive-terminal` | Archive all Dead/Closing/StableError slices |
| POST | `/slices/reconcile-projects` | Tag registry entries with project IDs |
| GET | `/slices/storage-files` | List `.fabric.json` files in storage |
| POST | `/slices/import` | Import a slice model JSON as draft |
| POST | `/slices/open-from-storage` | Open `.fabric.json` from storage |
| POST | `/slices/{name}/configure-networking` | Configure post-StableOK private L2 IPs, FABNetv4 routes, and ping verification |

**Node operations:**

| Method | Path | Description |
|--------|------|-------------|
| POST | `/slices/{name}/nodes` | Add a node |
| DELETE | `/slices/{name}/nodes/{node}` | Remove a node |
| PUT | `/slices/{name}/nodes/{node}` | Update node (site, host, cores, ram, disk, image) |
| PUT | `/slices/{name}/nodes/{node}/post-boot` | Set post-boot config script |

**Component operations:**

| Method | Path | Description |
|--------|------|-------------|
| POST | `/slices/{name}/nodes/{node}/components` | Add a component |
| DELETE | `/slices/{name}/nodes/{node}/components/{comp}` | Remove a component |

**Facility port operations:**

| Method | Path | Description |
|--------|------|-------------|
| POST | `/slices/{name}/facility-ports` | Add a facility port |
| DELETE | `/slices/{name}/facility-ports/{fp}` | Remove a facility port |

**Network operations:**

| Method | Path | Description |
|--------|------|-------------|
| POST | `/slices/{name}/networks` | Add L2 or L3 network |
| PUT | `/slices/{name}/networks/{net}` | Update subnet/gateway/IP mode |
| DELETE | `/slices/{name}/networks/{net}` | Remove a network |

#### Resources (`routes/resources.py` → `/api`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/sites` | All FABRIC sites with GPS coords and availability (5-min cache) |
| GET | `/sites/{name}` | Detailed site info with per-component allocation |
| GET | `/sites/{name}/hosts` | Per-host resource availability |
| GET | `/links` | Unique backbone links between sites |
| GET | `/links/paths` | Backbone paths between two sites (`source`, `dest`, optional `bandwidth` in Gbps and ordered `hops`): per-hop capacity and bottleneck from FABlib's link graph; unknown capacity is null. Shown in the network forms |
| GET | `/resources` | Cores/RAM/disk availability across all sites |
| GET | `/images` | Available VM OS images |
| GET | `/component-models` | Available hardware component models |

#### Templates (`routes/templates.py` → `/api/templates`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/` | List all weaves (includes `weave_config` from `weave.json`) |
| POST | `/` | Save current slice as template |
| GET | `/{name}` | Get full template with model JSON and tool files |
| POST | `/{name}/load` | Load template as new draft |
| PUT | `/{name}` | Update template metadata |
| DELETE | `/{name}` | Delete template |
| GET | `/{name}/tools/{file}` | Read tool file content |
| PUT | `/{name}/tools/{file}` | Create/update tool file |
| DELETE | `/{name}/tools/{file}` | Delete tool file |
| GET | `/{name}/weave-log` | Read weave log file (offset-based for incremental reads) |
| POST | `/{name}/run-script/{script}` | Stream script execution (SSE) |
| POST | `/{name}/start-run/{script}` | Start background run (returns run_id) |

**Background runs** (`run_manager.py`):

| Method | Path | Description |
|--------|------|-------------|
| GET | `/runs` | List all background runs (active + completed) |
| GET | `/runs/{run_id}` | Run metadata; adds `explanation` (from the log tail) when the run ended in `error`/`interrupted` |
| GET | `/runs/{run_id}/output` | Poll run output (byte-offset incremental); adds `explanation` on a failed run |
| POST | `/runs/{run_id}/stop` | Stop a running process |
| DELETE | `/runs/{run_id}` | Delete run data |

Each weave has a `weave.json` config: `{"run_script": "weave.sh", "log_file": "weave.log"}`.
The Run button executes `run_script` as a background process. Output goes to `log_file`,
viewable in the console via "View Log".

#### VM Templates (`routes/vm_templates.py` → `/api/vm-templates`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/` | List all VM templates |
| POST | `/` | Create VM template |
| GET | `/{name}` | Get full VM template with boot_config |
| PUT | `/{name}` | Update VM template |
| DELETE | `/{name}` | Delete VM template |
| GET | `/{name}/tools/{file}` | Read tool file |
| PUT | `/{name}/tools/{file}` | Create/update tool file |
| DELETE | `/{name}/tools/{file}` | Delete tool file |

#### Recipes (`routes/recipes.py` → `/api/recipes`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/` | List all VM recipes |
| GET | `/{name}` | Get recipe detail with steps |
| POST | `/{name}/execute/{slice}/{node}` | Upload scripts and execute on VM |

#### Config (`routes/config.py` → `/api/config`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/config` | FABRIC config status (token, keys, project_id) |
| POST | `/config/token` | Upload token JSON file |
| GET | `/config/login` | CM OAuth login URL (accepts `origin` query param for `redirect_uri`) |
| POST | `/config/token/paste` | Paste token JSON text |
| GET | `/config/callback` | OAuth callback (saves token, resets FABlib) |
| POST | `/config/auto-setup` | Post-login auto-setup: set project, generate bastion/slice keys, create LLM key |
| GET | `/config/projects` | Decode JWT, derive projects and bastion_login |
| POST | `/config/keys/bastion` | Upload bastion private key |
| GET | `/config/keys/slice/list` | List named slice key sets |
| POST | `/config/keys/slice` | Upload slice key pair |
| POST | `/config/keys/slice/generate` | Generate RSA slice key pair |
| PUT | `/config/keys/slice/default` | Set default key set |
| DELETE | `/config/keys/slice/{name}` | Delete key set |
| GET | `/config/slice-key/{slice}` | Get key set for a slice |
| PUT | `/config/slice-key/{slice}` | Assign key set to a slice |
| POST | `/config/save` | Write fabric_rc + ssh_config |
| POST | `/config/rebuild-storage` | Re-initialize storage layout |
| GET | `/projects` | List user projects from Core API |
| POST | `/projects/switch` | Switch active project |
| GET | `/projects/{uuid}/details` | Project details from UIS + local counts |

#### Files (`routes/files.py` → `/api/files`)

**Container storage:**

| Method | Path | Description |
|--------|------|-------------|
| GET | `/files` | List files/dirs (`?path=`) |
| POST | `/files/upload` | Upload files |
| POST | `/files/mkdir` | Create directory |
| GET | `/files/content` | Read text file |
| PUT | `/files/content` | Write text file |
| GET | `/files/download` | Download file |
| GET | `/files/download-folder` | Download directory as zip |
| DELETE | `/files` | Delete file or directory |

**VM SFTP:**

| Method | Path | Description |
|--------|------|-------------|
| GET | `/files/vm/{slice}/{node}` | List files via SFTP |
| POST | `/files/vm/{slice}/{node}/download` | Download VM file to container |
| POST | `/files/vm/{slice}/{node}/upload` | Upload container file to VM |
| POST | `/files/vm/{slice}/{node}/upload-direct` | Upload browser file to VM |
| GET | `/files/vm/{slice}/{node}/download-direct` | Download VM file to browser |
| GET | `/files/vm/{slice}/{node}/download-folder` | Download VM folder as zip |
| POST | `/files/vm/{slice}/{node}/read-content` | Read VM text file |
| POST | `/files/vm/{slice}/{node}/write-content` | Write VM text file |
| POST | `/files/vm/{slice}/{node}/mkdir` | Create VM directory |
| POST | `/files/vm/{slice}/{node}/delete` | Delete VM file/directory |
| POST | `/files/vm/{slice}/{node}/execute` | Execute command on VM |

**Provisioning & boot config:**

| Method | Path | Description |
|--------|------|-------------|
| POST | `/files/provisions` | Add file sync rule |
| GET | `/files/provisions/{slice}` | List provisioning rules |
| DELETE | `/files/provisions/{slice}/{rule_id}` | Delete rule |
| POST | `/files/provisions/{slice}/execute` | Execute provisioning |
| GET | `/files/boot-config/{slice}/{node}` | Get boot config |
| PUT | `/files/boot-config/{slice}/{node}` | Save boot config |
| POST | `/files/boot-config/{slice}/{node}/execute` | Execute boot config |
| POST | `/files/boot-config/{slice}/execute-all` | Execute all boot configs |

#### Monitoring (`routes/monitoring.py` → `/api/monitoring`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/{slice}/status` | Monitoring status (enabled/disabled) |
| POST | `/{slice}/enable` | Enable monitoring (install node_exporter) |
| POST | `/{slice}/disable` | Disable monitoring |
| POST | `/{slice}/nodes/{node}/enable` | Enable single node |
| POST | `/{slice}/nodes/{node}/disable` | Disable single node |
| GET | `/{slice}/metrics` | Latest metric values |
| GET | `/{slice}/metrics/history` | Time-series history (`?minutes=`) |
| GET | `/{slice}/infrastructure` | Public FABRIC Prometheus metrics |

#### Artifacts (`routes/artifacts.py` → `/api/artifacts`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/dir` | Get artifacts directory path |
| GET | `/list` | List all local artifacts with categories |
| POST | `/publish` | Publish artifact to FABRIC Artifact Manager |
| GET | `/marketplace` | Browse marketplace artifacts |
| POST | `/get` | Download artifact from marketplace |
| GET | `/authored` | List user's published artifacts |
| POST | `/validate` | Static read-only validation for local or inline artifacts |
| DELETE | `/{name}` | Delete local artifact |

#### AI Terminal (`routes/ai_terminal.py` → `/api/ai` + WebSocket)

**Tool management:**

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/ai/tools/status` | List available AI tools with install/run status |
| POST | `/api/ai/tools/{tool_id}/install` | Install an AI tool (synchronous) |
| POST | `/api/ai/tools/{tool_id}/install-stream` | Install an AI tool (SSE progress stream) |

**Web-based AI tools:**

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/ai/aider-web/status` | Aider web UI process status |
| POST | `/api/ai/aider-web/start` | Start Aider web UI |
| POST | `/api/ai/aider-web/stop` | Stop Aider web UI |
| GET | `/api/ai/opencode-web/status` | OpenCode web UI process status |
| POST | `/api/ai/opencode-web/start` | Start OpenCode web UI |
| POST | `/api/ai/opencode-web/stop` | Stop OpenCode web UI |

**Models & browsing:**

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/ai/models` | List available LLMs from FABRIC, NRP, custom providers (with health status) |
| GET | `/api/ai/models/default` | Get default healthy model (fast path from settings, slow path discovers) |
| GET | `/api/ai/browse-folders` | Browse workspace folders for AI tool context |

**Terminal WebSocket:**

| Protocol | Path | Description |
|----------|------|-------------|
| WS | `/ws/terminal/ai/{tool}` | AI tool terminal (`antigravity`, `codex`, `aider`, `opencode`, `crush`, `claude`, `deepagents`) |

#### AI Assistant (`routes/ai_chat.py` → `/api`)

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/api/ai/chat/stream` | Stream AI responses with tool calling (SSE) |
| POST | `/api/ai/chat/stop` | Stop active chat stream by request ID |
| POST | `/api/ai/chat/feedback` | Rate a reply: `{message_id, value: 1\|-1\|0, trace_id?, comment?, model?, agent?, conversation_id?}`. Upserted locally (`.loomai/chat_ratings.jsonl`), counted in OTel, forwarded to Langfuse when configured |
| POST | `/api/ai/chat/giveup` | Tag a stopped/failed turn: `{tag: wrong_direction\|too_slow\|error\|other, reason: stop\|error, request_id}` |
| GET | `/api/ai/chat/capture-status` | Whether Langfuse is configured and the user opted in |
| GET | `/api/ai/chat/agents` | List available AI agent personas |

#### Failure Explanations & Feedback Episodes (`routes/failures.py` → `/api`)

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/api/failures/explain` | `{text, source}` → plain-language `{category, cause, action, ...}` for failure text the browser holds (boot-config step output, weave logs). Slice/node errors already carry `explanation` in the serialized slice |
| POST | `/api/feedback/episodes` | Open (or reuse) the episode for a failed slice: `{slice_id (UUID), slice_name, slice_state, category, source}` |
| POST | `/api/feedback/episodes/{id}/asked` | Link an assistant turn (`trace_id`) to the episode; resets the prompt delay |
| GET | `/api/feedback/episodes/pending?session=` | At most one due question (`prompt` or `null`) after the fatigue budget: one per browser session, two dismissals snooze for 7 days (`snoozed_until`) |
| POST | `/api/feedback/episodes/{id}/answer` | `{answer: fixed\|partly\|no_help\|fixed_myself\|did_not_try\|dismissed, comment?}` (comment ≤ 4000). Once per episode; outcomes go to Langfuse as `ai-help-outcome` (see `docs/LANGFUSE.md`) |

#### MCP Servers (`routes/ai_mcp.py` → `/api/ai/mcp`)

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/ai/mcp/servers` | Registered MCP servers + live health (`?probe=false` to skip probing) |
| GET | `/api/ai/mcp/servers/{name}` | One server with its full tool list and input schemas |
| POST | `/api/ai/mcp/servers/{name}/probe` | Force a fresh connection and `tools/list` |
| POST | `/api/ai/mcp/servers/{name}/call` | Invoke one tool (try-it panel) |

Servers come from `app/mcp_registry.py` — three built-ins (`fabric-metrics`,
`fabric-reports`, `loomai-harness`) plus anything in the `ai.mcp_servers`
settings key. The registry also drives the generated harness configs, so a new
server reaches OpenCode and Claude Code without touching the generators.
`app/mcp_client.py` speaks streamable HTTP over `httpx` (no MCP SDK) with
per-server session caching and a 5-minute `tools/list` cache keyed by
`name:auth`.

Harness configs are **reconciled** on every sync, not merely merged:
`sync_mcp_wrapper_scripts()` generates one `npx mcp-remote` wrapper per remote
server — shared by OpenCode and Claude Code, so FABRIC-token resolution follows
`settings_manager.get_token_path()`'s order in one place — regenerating it when
a URL or auth mode changes and deleting wrappers for servers that are gone.
`prune_stale_mcp_entries()` removes registry-owned entries from `opencode.json`
and `.mcp.json` that are no longer registered, leaving user-added servers
alone.

#### Metrics (`routes/metrics.py` → `/api/metrics`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/site/{site}` | CPU load + dataplane traffic for a site |
| GET | `/link/{siteA}/{siteB}` | Traffic between two sites |

These two are LoomAI's own lightweight Prometheus proxy. The `fabric-metrics`
MCP server covers far more (per-node CPU/memory/disk/filesystem/network/
temperature, switch link status and port traffic) and is what the LoomAI
assistant reaches for via `query_infrastructure_metrics`.

#### Terminal (`routes/terminal.py` → WebSocket)

| Protocol | Path | Description |
|----------|------|-------------|
| WS | `/ws/terminal/{slice}/{node}` | SSH terminal via bastion |
| WS | `/ws/terminal/container` | Backend container shell |
| WS | `/ws/logs` | FABlib log file tail |

## Frontend Deep Dive

### Framework

Next.js 14 with static export (`NEXT_BUILD_MODE=export`). The app is entirely client-side — `src/app/page.tsx` uses `next/dynamic` with `ssr: false` to load `App.tsx`.

### Component Tree

```
App.tsx (root state orchestration)
├── TitleBar         — View nav, project switch, theme, help, settings
├── Toolbar          — Slice CRUD, submit, refresh, auto-refresh
├── [landing view]:  LandingView       — Welcome page with tour button, quick-start cards
├── [topology view]:
│   ├── Left/Right panels (drag-rearrangeable):
│   │   ├── EditorPanel     — Node/component/network editor, site mapping
│   │   │   ├── SliverComboBox   — Searchable sliver selector
│   │   │   ├── AddSliverMenu    — Add node/network/facility-port
│   │   │   └── ImageComboBox    — Image + VM template picker
│   │   ├── TemplatesPanel  — Artifact browser (weaves, VM, recipes, notebooks)
│   │   ├── AIChatPanel     — LoomAI assistant with tool calling
│   │   └── SideConsolePanel — Side console for build logs
│   └── CytoscapeGraph      — Main topology canvas
├── [table view]:    AllSliversView    — Expandable table with bulk ops
├── [map view]:      GeoView           — Leaflet map + DetailPanel
├── [files view]:    FileTransferView  — Dual FileBrowser + FileEditor
├── [artifacts view]: LibrariesView    — Full artifact manager (Local, Authored, Marketplace)
├── [ai view]:       AICompanionView   — AI tool launcher cards
│   ├── TerminalCompanionView — Split-pane terminal AI tools
│   ├── AiderWebView          — Aider web interface
│   └── OpenCodeWebView       — OpenCode web interface
├── [client view]:   ClientView        — Web app tunnels to slice VMs
├── [jupyter view]:  JupyterLabView    — Embedded JupyterLab environment
├── BottomPanel      — Console (always rendered)
│   ├── Errors tab
│   ├── Validation tab
│   ├── Log tab (LogView)
│   ├── Local terminal tab
│   ├── Build log tabs (per-slice deploy output)
│   ├── Run script tabs (autonomous experiment output)
│   └── Per-node SSH terminal tabs
├── ConfigureView    — Settings modal (token, keys, project)
├── HelpView         — Full-window searchable help with tour launcher
├── HelpContextMenu  — Global right-click context help
├── GuidedTour       — Interactive step-by-step tour with completion checks
├── ConsentPrompt    — "Help Improve LoomAI" question after the onboarding tour (useOnboarding: once per browser session while ui.show_tour_on_login; GET/PUT /api/settings/onboarding)
└── LandingView      — Welcome page with getting-started tour button (and the consent card until answered)
```

### State Management

All state lives in `App.tsx` as `useState` hooks. No external state library. Key state groups:

- **Slice state**: `selectedSliceId`, `sliceData`, `slices[]`, `loading`
- **Infrastructure**: `infraSites`, `infraLinks`, `images`, `componentModels`, `vmTemplates`
- **UI layout**: `currentView` (landing/topology/sliver/map/files/artifacts/client/ai/jupyter), `panelLayout`, `dark`, `consoleExpanded`, `consoleHeight`
- **Terminals**: `terminalTabs[]`, `terminalIdCounter`
- **Validation**: `validationIssues[]`, `validationValid`
- **Errors**: `errors[]`, `bootConfigErrors[]`
- **Project**: `projectName`, `projectId`, `projects[]`
- **Metrics**: `siteMetricsCache`, `linkMetricsCache`, `metricsRefreshRate`
- **AI Tools**: `selectedAiTool`, `enabledAiTools`
- **Tour**: `activeTourId`, `tourStep`, `tourContext` (reactive completion checks)
- **Config**: `configStatus` (polled from backend during interactive tour steps)

### Panel Layout System

Four panels (`editor`, `template`, `chat`, `console`) each have `side` (left/right), `collapsed`, `width`, and `order`. Panels are draggable between sides and reorderable within a side. All panels use a consistent ✕ close button. Layout persisted to `localStorage`.

### Polling / Auto-refresh

A 15-second interval refreshes the slice list while any slice is in a transitional state (`Configuring`, `Ticketed`, `Nascent`, `ModifyOK`, `ModifyError`). Stops when all slices reach stable/terminal states. Auto-executes boot configs once when a slice first reaches `StableOK`.

### Guided Tour System

14 interactive guided tours provide step-by-step walkthroughs of all features:

| Tour | Steps | Interactive Checks |
|------|-------|-------------------|
| Getting Started | 10 | Token, bastion key, slice key, configured, load slices, load slice, select node |
| Topology Editor | 9 | Create slice, add node, select node, add component, create network |
| AI Tools | 6 tour steps | Launch a tool |
| Artifacts & Weaves | 8 | Load a weave |
| Map & Resources | 4 | Refresh resources |
| Table View | 6 | Load slices |
| Web Apps | 4 | Load slices |
| JupyterLab | 3 | — |
| Console & Terminals | 6 | Load a slice |
| File Manager | 3 | Load slices |
| Hello FABRIC | — | Run the Hello FABRIC weave end-to-end |
| Build First Slice | — | Manual slice creation walkthrough |
| Discover LoomAI | — | Exploration overview of all features |
| CLI Terminal | — | Interactive `loomai` CLI shell with `/ask`, `/model` |

**Architecture**: `tourSteps.ts` defines `TourDef` and `TourStep` types. `GuidedTour.tsx` renders a spotlight overlay with tooltip card. Steps can have a `completionCheck` key that maps to a `tourContext` object computed in `App.tsx`. The context is reactive — it updates from app state (slice loaded, node selected, etc.) without polling. Config-based checks (`has_token`, `has_bastion_key`, etc.) poll `GET /api/config` every 2 seconds.

The `requiredView` field on each step triggers automatic view transitions, and `targetSelector` highlights the relevant UI element with a spotlight cutout.

### Landing View

The landing page (`LandingView.tsx`) is the default view on launch. It provides:
- Welcome message and "Take the Guided Tour" button
- Quick-start cards for common actions
- AI tool cards with availability badges (Free/Paid)
- Recent slices section

### AI Tools Integration

Nine launchable AI tools are integrated, with Jupyter AI available inside
JupyterLab:

| Tool | Type | Access | AI asset support |
|------|------|--------|------------------|
| LoomAI | Chat panel | FABRIC AI key | Native tool calling, selectable agents, RAG context |
| Antigravity | Terminal | Google account | Workspace `AGENTS.md` context |
| Codex | Terminal | OpenAI account or optional custom provider | Workspace `AGENTS.md` context; richer adapter not yet implemented |
| Aider | Web IDE | FABRIC AI key | Workspace `AGENTS.md` read-only context |
| OpenCode | Web/terminal | FABRIC AI key | Shared skills, agent prompts, MCP tools |
| Crush | Terminal | FABRIC AI key; optional NRP models | Shared skills and agents |
| Pi | Terminal | FABRIC AI key | Generated direct-provider config, shared skills, guarded shell surface |
| Deep Agents | Terminal | FABRIC AI key; optional NRP models | Shared skills and agents |
| Claude Code | Terminal | Anthropic subscription | Workspace `CLAUDE.md` and shared skills converted to slash commands |
| Jupyter AI | JupyterLab panel | FABRIC AI key | Patched notebook prompt plus copied reference skills/agents |

LoomAI (`AIChatPanel.tsx`) supports streaming responses, expandable tool call cards, and multiple agent personas (Network Architect, Troubleshooter, Experiment Designer, etc.).

Terminal-based tools run in split-pane views (`TerminalCompanionView.tsx`) with an embedded file browser. Web-based tools (`AiderWebView.tsx`, `OpenCodeWebView.tsx`) run in iframes when supported by the tool.

External harness defaults are generated by `app.harness_config` at image build
and backend startup. Settings > AI Tools > Harnesses lists OpenCode, Goose, Pi,
Aider, Crush, Codex, and Claude Code with configured/user-modified/stale status,
per-harness Configure/Sync, Reset, Uninstall, and markdown Docs actions. Reset
overwrites one harness's expected generated config files, while Uninstall uses
the managed tool uninstall path, refuses active terminal/web processes, removes
LoomAI-owned runtime state, and preserves config unless the user selects the
remove-configuration option. Backend endpoints:
`GET /api/ai/tools/harnesses`, `GET /api/ai/tools/harnesses/{name}/status`,
`POST /api/ai/tools/harnesses/{name}/sync`,
`POST /api/ai/tools/harnesses/{name}/reset`,
`POST /api/ai/tools/{name}/uninstall?remove_config=true`, and
`GET /api/ai/tools/harnesses/{name}/docs`. The all-harness path remains
`POST /api/ai/tools/sync` / `loomai tools sync`. Post-deploy harness lifecycle
parity is checked from inside the container with
`python3 /app/scripts/verify_harness_lifecycle.py --execute`, covering install,
reset, default uninstall, remove-config uninstall, and reinstall outcomes.
Command approval (`ai.harness_command_approval`, default `true`, Configure >
AI Tools > Harnesses > "Ask before coding agents run shell commands") is the
interim "ask before commands" control: the harnesses share the container with
the user's FABRIC token. While on, OpenCode's `permission.bash` allow-list
becomes `ask` (catch-all stays `deny`), Pi's pi-permission-system bash
catch-all is `ask`, `~/.claude/settings.json` gets `permissions.ask` rules for
every non-read-only Bash entry of the seeded allow-list, a LoomAI-managed
`~/.codex/config.toml` gets `approval_policy = "untrusted"`, and Goose
config.yaml gets `GOOSE_MODE: smart_approve` unless the user chose a mode.
Aider and Crush already confirm shell commands by default, so nothing changes
for them. Destructive `ask` rules and `loomai_harness_delete_*` are `ask` in
both modes; off renders exactly the previous defaults. Because
`_merge_json_file` lets existing values win, the toggled values are reconciled
explicitly: on rewrites any LoomAI-owned key holding either generated value
(fail safe); off reverts a key only if it still holds what LoomAI last wrote
(per-harness state in `.loomai/harness-defaults/command-approval.json`). Values
matching neither, reshaped blocks, and extra user rules are preserved.
`PUT /api/settings` re-syncs every harness when the value changes, and the
accessor `settings_manager.get_harness_command_approval()` fails safe to `true`.
OpenAPI MCP metatools are opt-in via `ai.harnesses.mcp_metatools`; when enabled,
`loomai-harness` adds read-only `list-endpoints` and `describe-endpoint`.
Weak-model evidence-closure hints (FC18-1): when
`ai.assistant.weak_model_context_management` is on and the harness model's
capability profile opts in (model key from `LOOMAI_MCP_MODEL`/`LOOMAI_MODEL`
env), `loomai-harness` appends a deterministic `next_step_hint` (≤200 chars)
to success results of `submit_slice`, `run_weave`, `execute_recipe`,
`configure_networking`, and succeeded `get_job_status` for those jobs. Strong
profiles / flag-off results stay byte-identical.

### Artifact Marketplace

The Artifacts view (`LibrariesView.tsx`) provides a full artifact management system:
- **Local tab**: Browse installed artifacts by category (weaves, VM templates, recipes, notebooks)
- **Authored tab**: Manage artifacts you've published
- **Marketplace tab**: Browse community-published artifacts with search, category filter, and tag filter

Artifacts are published to and fetched from the FABRIC Artifact Manager API. Category is determined by `[LoomAI ...]` markers in the description field.

### Help System

Three-tier help system:
1. **Tooltips**: `<Tooltip text="...">` wraps labeled elements for hover help
2. **Context help**: Right-click elements with `data-help-id` for detailed descriptions
3. **Help page**: Full searchable documentation with tour launcher cards

Help entries are defined in `helpData.ts` organized by section.

## Data Flow Diagrams

### Slice Lifecycle

```
Create Draft → Add Nodes/Networks/Components → Validate → Submit
    │                                                        │
    │                                                        ▼
    │                                              FABRIC Orchestrator
    │                                                        │
    │                                              Nascent → Configuring → StableOK
    │                                                                        │
    │                                                              Auto-run boot configs
    │                                                                        │
    ├── Modify (add/remove nodes) → Re-submit → ModifyOK → StableOK         │
    ├── Renew lease                                                          │
    ├── Clone → New draft                                                    │
    ├── Export → .fabric.json                                                │
    ├── Save as template                                                     │
    └── Delete → Closing → Dead (auto-archive)
```

### Graph Rendering Pipeline

```
FABlib Slice Object
    │
    ▼ slice_serializer.py
Plain dict {nodes, networks, facility_ports}
    │
    ▼ graph_builder.py
Cytoscape.js JSON {nodes: [...], edges: [...]}
    │ - VM nodes with state colors
    │ - Component badge nodes
    │ - Network nodes (L2/L3 ellipses)
    │ - Facility port nodes (diamonds)
    │ - Interface edges
    │
    ▼ CytoscapeGraph.tsx
Rendered graph with layout algorithm (dagre/cola/breadthfirst/grid/concentric/cose)
```

### Artifact Storage

```
FABRIC_STORAGE_DIR/
├── my_artifacts/{name}/        # Unified artifact storage (user-created)
│   ├── weave.json              # → weave (+ weave.sh → runnable weave)
│   ├── vm-template.json        # → VM template
│   ├── recipe.json             # → recipe
│   ├── weave.sh               # Optional run script
│   └── tools/                  # Optional scripts
```

All artifacts are user-created. Study the Hello FABRIC weave in my_artifacts/ for patterns.

### SSH Terminal Flow

```
Browser (xterm.js)
    │ WebSocket /ws/terminal/{slice}/{node}
    ▼
FastAPI WebSocket handler (terminal.py)
    │ paramiko SSHClient
    ▼
FABRIC Bastion Host
    │ ProxyCommand
    ▼
VM (management IP)
    │ PTY session
    ▼
Shell (bash)
```

## Artifact Format Reference

### Template Format (Topology)

```json
{
  "format": "fabric-slice-v1",
  "name": "Template Name",
  "nodes": [{
    "name": "node-a",
    "site": "@group-tag",       // co-location group, or "auto", or explicit site
    "cores": 2, "ram": 8, "disk": 10,
    "image": "default_ubuntu_22",
    "vm_template": "Docker Host", // optional, overrides image + merges boot_config
    "boot_config": { "uploads": [], "commands": [], "network": [] },
    "components": [{ "name": "nic1", "model": "NIC_Basic" }]
  }],
  "networks": [{
    "name": "lan",
    "type": "L2Bridge",         // L2Bridge | L2STS | FABNetv4 | FABNetv6
    "interfaces": ["node-a-nic1-p1", "node-b-nic1-p1"],
    "ip_mode": "auto",          // none | auto | config
    "subnet": "192.168.1.0/24"
  }]
}
```

### Recipe Format (`recipe.json`)

```json
{
  "name": "Install Docker",
  "image_patterns": {
    "ubuntu": "install_docker_ubuntu.sh",
    "rocky": "install_docker_rocky.sh"
  },
  "steps": [
    { "type": "upload_scripts" },
    { "type": "execute", "command": "sudo bash ~/.fabric/recipes/install_docker/{script}" }
  ]
}
```

## Storage Layout

```
FABRIC_STORAGE_DIR (/home/fabric/work)
├── fabric_config/               FABRIC credentials (fabric_rc, keys, tokens)
│   ├── fabric_rc
│   ├── ssh_config
│   ├── id_token.json
│   ├── fabric_bastion_key
│   └── slice_keys/
│       ├── keys.json            Key set registry
│       └── {name}/
│           ├── slice_key
│           └── slice_key.pub
├── my_artifacts/                Weaves, VM templates, recipes, notebooks (one dir each)
├── my_slices/                   Draft slices + registry
│   ├── registry.json            Slice name→UUID→state registry (slice_registry.py)
│   └── {name}/                  One new (never-submitted) draft, keyed by name
│       ├── topology.graphml     FABlib topology (deleted on submit/discard)
│       └── meta.json            Site groups, IP hints, L3 config, project, lease hours
├── notebooks/                   JupyterLab notebook workspaces
├── .loomai/                     Internal state — never reachable through the file manager
│   ├── settings.json            All settings (settings_manager.py)
│   ├── session_secret           Terminal-ticket / cookie signing secret (0600)
│   ├── password_hash            Standalone-auth password
│   ├── user_registry.json       Multi-user mode only
│   ├── feedback_episodes.jsonl  "Did the assistant help?" episodes (feedback_episodes.py)
│   ├── users/{uuid}/            Multi-user mode: that user's fabric_config/, my_artifacts/, my_slices/, .loomai/
│   └── migrations/              One-time migration markers
├── .artifact-originals/{uuid}/  Pristine copy of each marketplace artifact for diffing
├── .slice-keys/                 Per-slice key assignments
├── .boot-config/                Per-node boot config
├── .boot_info/                  Weave directory a draft was loaded from (boot scripts)
├── .provisions/{slice}.json     File-manager provisioning rules
├── .monitoring/{slice}.json     Monitoring state persistence
├── .ai-tools/                   Installed AI-tool binaries/venvs (lazy install)
├── archived_slice_folders/      Non-empty legacy per-slice folders moved here once on startup
│                                (the per-slice folder feature was removed; empty ones were deleted)
├── codex/ opencode/ pi/ ...     AI-tool workspaces seeded by ai_terminal.py
└── (user files)                 Container storage (visible in file browser)
```

The legacy `.drafts/`, `.artifacts/`, `.all_slices/` and `work/my_slices/` layouts are migrated to the above by `_startup_storage()` in `main.py` on first start.

## Build & Deploy

### Local Development

```bash
./run-dev.sh
# Backend: http://localhost:8000 (uvicorn --reload)
# Frontend: http://localhost:3000 (next dev, proxies /api/* to backend)
```

### Docker Compose (two-container, dev)

```bash
docker compose -f docker-compose.dev.yml up --build
# frontend container (nginx:3000) → backend container (uvicorn:8000)
```

### Combined Single Image (from Docker Hub)

```bash
docker compose up -d
# fabrictestbed/loomai:latest — nginx + uvicorn under supervisord
```

### Multi-Platform Build

```bash
./build/build-multiplatform.sh --push --tag v0.4.0
# Builds linux/amd64 + linux/arm64
# Runs build/audit-image.sh security check before push
```

### Tailscale Deployment

```bash
docker-compose -f docker-compose.tailscale.yml up
# Tailscale sidecar + app container with TS_SERVE_CONFIG
```

### LXC/Container Template

```bash
sudo ./build/build-lxc.sh --tag v0.4.0
# Builds a Proxmox-ready .tar.gz with systemd services
```

### Kubernetes (Multi-User)

```bash
helm install loomai ./helm/loomai -f my-values.yaml --namespace loomai
# Hub (CILogon auth) + CHP (dynamic proxy) + per-user pods
# See docs/KUBERNETES.md for full deployment guide
```

Key K8s components:
- **Hub** (`hub/`): CILogon OIDC auth, FABRIC role verification, pod spawning, idle culling
- **CHP**: Routes `/hub/*` to Hub, `/user/{uuid}/*` to user pods; terminates TLS when HTTPS enabled
- **User pods**: Single combined image (nginx + uvicorn) with per-user PVC
- **entrypoint.sh**: Dynamically generates nginx config with sub-path prefix, injects FABRIC tokens

HTTPS: CHP terminates TLS directly using a K8s TLS secret (`loomai-proxy-manual-tls`). When `proxy.https.enabled: true`, the LoadBalancer exposes only port 443. See `docs/KUBERNETES.md` for certificate setup.

Hub mode restrictions: installable AI tools (Antigravity, Codex, Aider, OpenCode, Crush, Pi, Deep Agents, Claude Code) are greyed out in hub mode since per-user PVC storage is limited. LoomAI (built-in) remains available. Detection: frontend checks `window.__LOOMAI_BASE_PATH` (set by hub spawner, absent in standalone Docker).

## CLI Tool (`loomai`)

A Click-based Python CLI providing full FABRIC, Chameleon, federated, file, artifact, monitoring, and AI-tool management from the terminal. Pre-installed in the Docker container at `/usr/local/bin/loomai`. Source: `backend/cli/loomai_cli/` — the single CLI tree. Both the combined `Dockerfile` (`COPY backend/cli/`) and `backend/Dockerfile` (`COPY cli/` with context `backend/`) install it, and CI runs `backend/cli/tests/`.

There used to be a second copy at the repo root (`cli/`) that had to be mirrored by hand; it drifted in both directions and shipped a stale CLI in the combined image, so it was removed.

### Command Groups

| Group | Subcommands | Description |
|-------|-------------|-------------|
| `slices` | list, show, create, delete, submit, modify, validate, renew, refresh, slivers, wait, clone, export, import, archive | Full slice lifecycle |
| `nodes` | add, update, remove | VM node management in drafts |
| `networks` | add, update, remove, add-fabnet, auto-configure, configure, ip-hints, l3-config | L2/L3 network management |
| `components` | add, remove | GPU, NIC, FPGA attachment |
| `facility-ports` | list, add, remove | External connectivity |
| `port-mirrors` | add, update, remove | Draft port-mirror intent |
| `sites` | list, show, hosts, find | Resource discovery |
| `ssh` | — | SSH into VMs |
| `exec` | — | Run commands on one/all nodes |
| `scp` | — | File transfer to/from VMs |
| `rsync` | — | Directory sync to VMs |
| `files` | list, read, write, mkdir, delete, upload, download, vm, chameleon, provisions, boot | Storage, VM, Chameleon, provisioning, and boot-log file operations |
| `weaves` | list, show, load, run, stop, logs, runs | Weave management |
| `boot-config` | show, set, run, log, running | Boot configuration |
| `artifacts` | list, search, show, get, publish, update, delete, tags, versions, push-version, delete-version | Artifact marketplace |
| `trovi` | list, search, show, tags, get | Chameleon Trovi marketplace |
| `recipes` | list, show, run | Software recipes |
| `vm-templates` | list, show | VM templates |
| `monitor` | enable, disable, status, metrics, history, infrastructure, nodes, chameleon-enable | Node and site monitoring |
| `schedule` | calendar, next-available, alternatives, reservations | Resource scheduling and future submissions |
| `config` | show, settings, paste-token, logout, auto-setup, check-update, rebuild-storage, views-status, AI tool toggles | Configuration |
| `settings` | get, set, test, test-all, test-provider | Settings inspection and validation |
| `projects` | list, switch | FABRIC projects |
| `keys` | list, generate | SSH keys |
| `ai` | chat, models, agents, skills, rag, tools, propagate-config | AI assistant, model, RAG, agent, skill, and tool lifecycle |
| `chameleon` | status, sites, images, leases, instances, networks, keypairs, boot-config, ips, security-groups, slices, drafts, OpenStack helpers | Chameleon Cloud resources |
| `federated` | list, show, create, delete, graph, submit, members, connections | Cross-testbed provider-slice membership and connection intent |
| `jupyter` / `notebooks` | start, stop, status; launch, reset, status, publish-fork | JupyterLab and notebook artifacts |
| `experiments` | list, create, show, update, delete, readme, scripts, load, save, template, load-experiment | Runnable and cross-testbed templates |
| `tunnels` | list, open, close | VM service tunnels |
| `users` | list, switch, delete, migrate-current | Multi-user profile storage |
| `completions` | bash, zsh, fish | Shell completion scripts |

### Output Contract

Most non-interactive commands support `--format table|json|yaml`, and the option
can be placed after subcommands, for example
`loomai slices list --format json`. The default `table` output is optimized for
humans on a terminal; `json` and `yaml` are structured for automation.

Operational commands that naturally stream or attach to a terminal preserve that
behavior by default: `ssh`, `exec`, `scp`, `rsync`, `weaves logs`,
`ai chat`, and raw download/upload operations. Those commands
should only add JSONL or final-summary JSON where it improves automation without
breaking the live terminal workflow.

### Interactive Shell

Running `loomai` with no arguments enters an interactive REPL with:

- **Tab completion** — readline-based completer for commands, subcommands, and API-backed arguments (slice names, site names, etc.)
- **Command history** — persisted to `~/.loomai/history`, navigable with up/down arrows
- **Context selection** — `use slice my-exp` sets defaults for subsequent commands; prompt shows context
- **AI assistant** — `/ask <question>` or `? <question>` streams responses from the LoomAI assistant backend
- **Model picker** — `/model` shows available models with health/context/tier badges
- **Shortcuts** — `ls` → `slices list`, `sites` → `sites list`, `slivers` → `slices slivers <current>`

### Dynamic Tab Completion (`completions.py`)

Custom `click.ParamType` subclasses with `shell_complete()` methods query the backend API for live data:

| Completer | API Endpoint | Cache |
|-----------|-------------|-------|
| `SliceNameComplete` | `GET /slices?max_age=30` | 5s |
| `NodeNameComplete` | `GET /slices/{name}` → nodes | per-call |
| `SiteNameComplete` | `GET /sites?max_age=300` | 5s |
| `WeaveNameComplete` | `GET /templates` | 5s |
| `RunIdComplete` | `GET /templates/runs` | per-call |
| `ArtifactComplete` | `GET /artifacts/local` | 5s |
| `RecipeNameComplete` | `GET /recipes` | 5s |

Inside the shell, a readline completer function (`_shell_completer`) maps the current input buffer to the appropriate completer class.

### Configuration

- `LOOMAI_URL` env var → backend URL (default: `http://localhost:8000`)
- `~/.loomai/config` → JSON with model preference
- `~/.loomai/history` → readline command history (1000 entries)
- Output: `--format table|json|yaml` on all commands

### Testing

- Unit tests: `backend/cli/tests/` — `click.testing.CliRunner` with mocked HTTP
- Integration tests: gated behind `--integration` flag, require running backend
- Run: `cd backend/cli && python -m pytest tests/ -v`

## AI Provider Abstraction Layer

The backend integrates with OpenAI-compatible LLM APIs for LoomAI, the FABRIC/NRP-backed in-container tools, and optional custom providers. No `openai` Python library is used — all calls go through `httpx.AsyncClient`.

### Providers

| Provider | URL | Purpose |
|----------|-----|---------|
| FABRIC AI Server | `ai.fabric-testbed.net` | Primary — LiteLLM proxy with free models |
| NRP/Nautilus | `ellm.nrp-nautilus.io` | Fallback — alternative model access |

### HTTP Clients (`http_pool.py`)

Three shared `httpx.AsyncClient` instances with connection pooling:

| Client | Timeout | Pool | Purpose |
|--------|---------|------|---------|
| `fabric_client` | 30s | 10 keepalive, 20 max | FABRIC API calls (artifacts, metrics, projects) |
| `ai_client` | 180s total, 10s connect | 5 keepalive, 10 max | AI/LLM API calls, web fetches |
| `metrics_client` | 15s | 5 keepalive, 10 max | Prometheus queries (verify=False for self-signed) |

### Model Proxy (`scripts/model_proxy.py`)

A lightweight reverse proxy that intercepts OpenAI-compatible API requests and rewrites unknown model names to a configured default. Required because some AI tools (e.g., OpenCode agents) use hardcoded model names not available on the FABRIC AI server.

- Listens on `localhost:{model_proxy_port}` (default 9199)
- Supports both regular and streaming (SSE) responses
- 300-second upstream timeout
- Configured via command-line args: `<port> <target_url> <default_model> <allowed_models>`

### Settings (`settings_manager.py`)

AI-related settings under the `ai` key:
- `ai.ai_server_url` — FABRIC AI server URL
- `ai.nrp_server_url` — NRP fallback URL
- `ai.fabric_api_key` / `ai.nrp_api_key` — API keys
- `ai.default_model` — Auto-discovered or user-set default LLM model ID
- `ai.default_model_source` — Source provider: "fabric", "nrp", "custom:<name>", or ""
- `ai.tools` — per-tool enable/disable toggles
- `fabric.slice_policy.max_lease_hours` — lease cap in hours for agent-initiated submits, renews and weave runs (people are not capped; see ADR-017); defaults to `6`, `0` disables it. Editable in Configure → AI Tools → Agent Lease Limit.
  Legacy missing/zero persisted values are seeded to this default once, then `0` is reserved
  as an intentional operator override to disable the cap.
- `services.model_proxy_port` — local model proxy port

### Tool Calling

LoomAI (`ai_chat.py`) uses OpenAI function-calling format: tools are defined as JSON schemas, the model returns `tool_calls` in its response, and the backend executes them and feeds results back in a loop.

## Chameleon Cloud Integration

### Architecture

Chameleon integration uses direct OpenStack API calls (Keystone v3, Nova, Neutron, Glance, Blazar) via `chameleon_manager.py`. Sessions are per-site with application credential authentication. API calls run in a dedicated thread pool (`chameleon_executor.py`).

### Core Modules

| Module | Role |
|--------|------|
| `app/chameleon_manager.py` | Per-site session management, Keystone auth, token refresh, service catalog |
| `app/chameleon_executor.py` | Thread pool for blocking OpenStack API calls |
| `app/routes/chameleon.py` | All Chameleon endpoints (60+): sites, instances, leases, networks, keypairs, FIPs, security groups, slices, boot config, recipes, bastion |

### Key Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/chameleon/sites` | List configured Chameleon sites |
| GET | `/api/chameleon/sites/{site}/images` | List OS images (paginated, all pages) |
| GET | `/api/chameleon/sites/{site}/availability` | Node type availability |
| POST | `/api/chameleon/sites/{site}/ensure-network` | Ensure routable network (prefers sharednet1) |
| POST | `/api/chameleon/instances` | Create Nova instance (supports dual-NIC via `network_ids`) |
| POST | `/api/chameleon/instances/{id}/associate-ip` | Allocate + associate floating IP via Neutron |
| POST | `/api/chameleon/instances/{id}/execute-recipe` | Execute recipe on instance via SSH |
| GET | `/api/chameleon/leases` | List Blazar leases |
| POST | `/api/chameleon/keypairs/ensure` | Ensure keypair + private key exist (auto-create if needed) |
| GET | `/api/chameleon/slices` | List all Chameleon slices |
| POST | `/api/chameleon/drafts` | Create new draft slice |
| POST | `/api/chameleon/drafts/{id}/deploy` | Deploy draft as Blazar lease |
| POST | `/api/chameleon/slices/{id}/auto-network-setup` | Security groups + floating IPs for all instances |
| POST | `/api/chameleon/slices/{id}/ensure-bastion` | Create bastion instance (dual-NIC, sharednet1 + experiment net) |
| POST | `/api/chameleon/slices/{id}/check-readiness` | Probe SSH port 22 on all instances |
| POST | `/api/chameleon/slices/{id}/import-reservation` | Import instances from a Blazar lease into a slice |
| GET | `/api/chameleon/boot-config/{slice}/{node}` | Load Chameleon boot config |
| PUT | `/api/chameleon/boot-config/{slice}/{node}` | Save Chameleon boot config |
| POST | `/api/chameleon/boot-config/{slice}/{node}/execute` | Execute boot config via SSH (commands + SFTP uploads) |
| WS | `/ws/terminal/chameleon/{instance_id}` | SSH terminal (direct or two-hop via bastion) |

### Storage

| Path | Contents |
|------|----------|
| `{STORAGE_DIR}/.loomai/chameleon_slices.json` | Persisted slice data (drafts + deployed) |
| `{STORAGE_DIR}/.boot-config/chameleon/{slice_id}/` | Per-node boot config JSON |
| `{CONFIG_DIR}/chameleon_key_{site}` | Per-site SSH private keys |

### SSH Access

- **Direct**: Instances with floating IPs — connect directly via paramiko
- **Bastion**: Instances without floating IPs — two-hop SSH through a bastion instance (bastion on sharednet1 + experiment network)
- **Key management**: `ensure_keypair` auto-creates `loomai-key` at each site, saves private key per-site
- **Username**: `cc` for all Chameleon images

---

## FABRIC API Integration

### FABlib Import Strategy

FABlib (`fabrictestbed_extensions`) is imported directly into the FastAPI process — not accessed via REST. This gives full access to FABlib's object model but requires careful thread management.

### Thread Pool (`fablib_executor.py`)

A dedicated `ThreadPoolExecutor` with 4 workers (thread prefix: `"fablib"`) runs all blocking FABlib calls. The `run_in_fablib_pool()` async wrapper submits callables to this pool, preventing FABlib's 2–15 second blocking calls from starving WebSocket terminals, SSE streams, and file operations.

### Authentication

- **FABRIC services**: Bearer token from `id_token.json` (auto-refreshed by FABlib)
- **SSH to VMs**: Two-hop bastion: Backend → `bastion.fabric-testbed.net` → VM management IP (via paramiko `ProxyJump`)

### Caching & Polling — Unified FabricCallManager

All FABlib read calls go through `FabricCallManager` (`backend/app/fabric_call_manager.py`) — a singleton with caller-specified `max_age`, request coalescing, stale-while-revalidate, mutation invalidation, and stale-on-error fallback.

**Cache keys:**

| Key | FABlib Call | Default `max_age` | Invalidated by |
|-----|-----------|-------------------|----------------|
| `slices:list` | `get_slices()` | 30s | submit, delete, create, archive, run_manager |
| `slice:{name}:slivers` | `get_slice()` → node states | 15s | submit, modify, refresh, delete |
| `sites` | site names + per-site detail | 300s | manual refresh, submit-time force-refresh |
| `links` | backbone topology parsing | 300s | — |
| `facility_ports` | `get_facility_ports()` | 300s | — |

**Adaptive frontend polling** (`App.tsx`):
- STEADY mode (all settled): `max_age=300` — cache hits, near-zero API cost
- ACTIVE mode (transitional slices or 3-min cooldown after mutation): `max_age=30` — real API calls
- External change detection: polling compares responses with previous state; new slices or state transitions auto-trigger ACTIVE mode
- Sliver state polling: `GET /slices/{id}/slivers?max_age=N` updates individual node colors during provisioning

**Run manager integration**: `run_manager.py` invalidates `slices:list` on weave start, process exit, and stale run recovery — ensures frontend detects weave-initiated slice changes within 15s.

**Other caches (not in call manager):**

| Data | TTL | Mechanism |
|------|-----|-----------|
| Serialization cache | State-keyed | `(name, state)` → serialized slice + graph JSON |
| Artifacts list | 300s | In-memory dict with timestamp |
| Update check | 3600s | In-memory timestamp |
| Template/recipe lists | 10s | In-memory TTL cache |
| SSH tunnel idle | 600s | Idle timeout, then close |

## Configuration

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `FABRIC_CONFIG_DIR` | `/home/fabric/work/fabric_config` | Path to fabric_rc, keys, tokens |
| `FABRIC_STORAGE_DIR` | `/home/fabric/work` | Persistent storage root |
| `FABRIC_PROJECT_ID` | (from fabric_rc) | Active FABRIC project UUID |
| `WEBGUI_BASE_URL` | `http://localhost:3000` | OAuth callback redirect base |
| `LOOMAI_SECRET_KEY` | (unset) | Master secret for encrypting `settings.json` secrets at rest (see below) |
| `LOOMAI_SECRET_KEY_FILE` | (unset) | Path to a file holding the master secret; used when `LOOMAI_SECRET_KEY` is unset |

### Secrets at rest in settings.json

`backend/app/secretbox.py` encrypts the secret fields of `settings.json` when a
master secret is configured. The field list is
`settings_manager.iter_secret_fields()`: `ai.fabric_api_key`, `ai.nrp_api_key`,
`ai.custom_providers[].api_key`, `ai.langfuse.secret_key`,
`chameleon.password_auth.password`, `chameleon.sites.*.app_credential_secret` /
`password`, `sphere.password`, `sphere.token`. The same list drives masking in
`GET/PUT /api/settings`, so the API never returns these values.

- **Where it happens**: only at the file boundary. `_read_settings_json()`
  decrypts and `_write_settings_json()` encrypts, so every in-memory settings
  dict, accessor (`get_fabric_api_key()`, `get_custom_providers()`, ...),
  `apply_env_vars()`, `generate_fabric_rc()` and harness config generation see
  plaintext, and derived files never contain `enc:v1:` blobs.
- **Format and migration**: encrypted values are `enc:v1:<Fernet token>`, keyed
  by HKDF-SHA256 of the master secret. Plaintext and encrypted values coexist;
  plaintext is encrypted on the next write of the file.
- **Fail-open**: with no master secret (local dev, docker compose) values stay
  plaintext and one warning is logged.
- **Wrong or missing key**: an encrypted value reads as `""`, an error is logged
  once, and startup continues. Saves keep the stored ciphertext for such fields
  unless the user enters a new value.
- **Scope**: protects against leaks of the volume (snapshots, backups, archives),
  not against code running in the user's container, which has the master secret
  in its environment. Other files on the volume (`fabric_rc`, `id_token.json`,
  SSH keys, some harness configs) still hold credentials in plaintext. Hub
  deployments inject the secret from a Kubernetes Secret via `secrets.atRest`
  (see `docs/KUBERNETES.md`).

### fabric_rc

Standard FABRIC configuration file with `export KEY=VALUE` lines. Parsed by `fablib_manager.py` and loaded into `os.environ`. Contains orchestrator hosts, bastion config, SSH command template, log settings, and credential paths.

## Brand & Styling

### FABRIC Colors (from fabvis)

| Name | Hex | Usage |
|------|-----|-------|
| Primary | `#5798bc` | Headers, borders, links |
| Dark | `#1f6a8c` | Dark mode accents |
| Teal | `#008e7a` | StableOK state, success |
| Orange | `#ff8542` | Configuring state, warnings |
| Coral | `#e25241` | Error state, destructive actions |

### CSS Architecture

25+ CSS files in `frontend/src/styles/`, one per component/view (including `guided-tour.css`, `landing-view.css`, `ai-companion.css`). Uses CSS custom properties defined in `global.css` with `[data-theme="dark"]` overrides. No CSS-in-JS or Tailwind — plain CSS with BEM-like naming.

### Dark/Light Mode

Toggle in TitleBar. Persisted to `localStorage`. Sets `data-theme` attribute on `<html>`. All components read from CSS custom properties. Graph colors defined as parallel light/dark palettes in `graph_builder.py`.

## Type System

### Key TypeScript Interfaces (`types/fabric.ts`)

| Interface | Backend Counterpart | Description |
|-----------|-------------------|-------------|
| `SliceData` | `slice_to_dict()` + `graph_builder()` | Full slice with graph |
| `SliceSummary` | `slice_summary()` | Lightweight list entry |
| `SliceNode` | `serialize_node()` | Node with components/interfaces |
| `SliceNetwork` | `serialize_network()` | Network with type/layer/subnet |
| `SliceComponent` | `serialize_component()` | Hardware component |
| `SliceInterface` | `serialize_interface()` | Network interface |
| `CyGraph` | `build_cytoscape_graph()` | Cytoscape.js node/edge arrays |
| `SiteInfo` | `GET /api/sites` response | Site with GPS + availability |
| `BootConfig` | `boot-config` endpoints | Uploads + commands + network |
| `MonitoringHistory` | `GET /monitoring/{}/metrics/history` | Time-series per node |
| `VMTemplateDetail` | `GET /api/vm-templates/{}` | VM template with boot_config |
| `RecipeSummary` | `GET /api/recipes` response | Recipe metadata |
| `ProjectDetails` | `GET /projects/{}/details` | Full project info |
| `ConfigStatus` | `GET /api/config` response | Token, key, project config status |
| `TourStep` | `tourSteps.ts` | Tour step with completion check |
| `TourDef` | `tourSteps.ts` | Tour definition with steps |

### Additional Interfaces in `api/client.ts`

| Interface | Description |
|-----------|-------------|
| `SliceModel` | Import/export format for `.fabric.json` files |
| `TemplateSummary` | Template list entry with metadata |

## Related Documentation

- [`CONVENTIONS.md`](CONVENTIONS.md) — Code conventions, naming, state management, CSS patterns
- [`DECISIONS.md`](DECISIONS.md) — Architectural decision records (ADRs)
- [`ROADMAP.md`](ROADMAP.md) — Project status, completed features, known gaps
- [`AGENTS.md`](AGENTS.md) — Claude Code slash commands and in-container AI tool agents/skills
- [`TESTING.md`](TESTING.md) — Test infrastructure, running tests, coverage gaps
- [`../CLAUDE.md`](../CLAUDE.md) — Project overview, key files, UUID policy, build commands
