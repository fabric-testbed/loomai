/** Types matching the backend API response shapes. */

export interface SliceSummary {
  name: string;
  id: string;
  state: string;
  lease_end?: string;
  archived?: boolean;
  has_errors?: boolean;
  /** False for another project member's slice (fabric.show_project_slices). */
  owned?: boolean;
  /** Another member's slice: view/SSH only, never modified from LoomAI. */
  read_only?: boolean;
  owner_email?: string;
}

export interface SliceInterface {
  name: string;
  node_name: string;
  network_name: string;
  vlan: string;
  mac: string;
  ip_addr: string;
  bandwidth: string;
  mode: string;
}

export interface SliceComponent {
  name: string;
  model: string;
  type: string;
  interfaces: SliceInterface[];
}

export interface SliceNode {
  name: string;
  site: string;
  site_group?: string;
  host: string;
  cores: number;
  ram: number;
  disk: number;
  image: string;
  image_type: string;
  management_ip: string;
  reservation_state: string;
  error_message: string;
  error_explanation?: FailureExplanation | null;
  username: string;
  components: SliceComponent[];
  interfaces: SliceInterface[];
}

export interface IpHint {
  last_octet?: number;
  last_octet_range?: string;
  ip?: string;
}

export interface L3Config {
  mode: 'auto' | 'manual' | 'user_octet';
  route_mode: 'default_fabnet' | 'custom';
  custom_routes: string[];
  default_fabnet_subnet: string;
}

export interface SliceNetwork {
  name: string;
  type: string;
  layer: string;
  subnet: string;
  gateway: string;
  bandwidth?: number | null;
  route_hops?: string[] | null;
  /** Public IPs FABRIC granted to a FABNetv4Ext/FABNetv6Ext network. */
  public_ips?: string[];
  interfaces: SliceInterface[];
  ip_hints?: Record<string, IpHint>;
  l3_config?: L3Config;
}

export interface SliceLayoutPosition {
  x: number;
  y: number;
}

/**
 * Node positions the user arranged in the topology graph, saved per slice.
 * Keys are logical ids ("node:web", "network:lan"), so a layout made on a
 * draft still applies after submit.
 */
export interface SliceTopologyLayout {
  version: string;
  slice_name?: string;
  generated_by?: string;
  updated_at?: string;
  positions: Record<string, SliceLayoutPosition>;
}

export interface CyNode {
  data: Record<string, string>;
  classes: string;
}

export interface CyEdge {
  data: Record<string, string>;
  classes: string;
}

export interface CyGraph {
  nodes: CyNode[];
  edges: CyEdge[];
}

export interface FederatedMember {
  provider: string;
  slice_id: string;
  name?: string;
  role?: string;
  state?: string;
  testbed?: string;
  resource_ids?: string[];
  site?: string;
  endpoint_type?: string;
  interface?: string;
  interface_id?: string;
  network?: string;
  network_id?: string;
  network_name?: string;
  metadata?: Record<string, unknown>;
}

export interface FederatedConnectionEndpoint {
  provider: string;
  slice_id?: string;
  resource_id?: string;
  node?: string;
  interface?: string;
  site?: string;
  network?: string;
  vlan?: string | number;
  facility_port?: string;
  physical_network?: string;
  cidr?: string;
  bandwidth?: string | number;
}

export interface FederatedConnection {
  id?: string;
  type: 'fabnetv4_l3' | 'facility_port_l2' | 'fabnetv4' | 'l2_stitch' | string;
  endpoint_a?: FederatedConnectionEndpoint;
  endpoint_b?: FederatedConnectionEndpoint;
  source?: FederatedConnectionEndpoint;
  target?: FederatedConnectionEndpoint;
  fabric_slice?: string;
  fabric_node?: string;
  chameleon_slice?: string;
  chameleon_node?: string;
  vlan?: string | number;
  facility_port?: string;
  fabric_site?: string;
  chameleon_site?: string;
  physical_network?: string;
  cidr?: string;
  bandwidth?: string | number;
  state?: string;
  metadata?: Record<string, unknown>;
}

export interface FederatedConnectionPlan {
  id?: string;
  type: 'fabnetv4_l3' | 'facility_port_l2' | string;
  status: string;
  fabric_slice?: string;
  fabric_node?: string;
  chameleon_slice?: string;
  chameleon_node?: string;
  vlan?: string | number;
  facility_port?: string;
  actions?: string[];
  message?: string;
}

export interface FederatedSlice {
  id: string;
  name: string;
  kind?: 'federated' | 'composite' | string;
  state: string;
  created?: string;
  updated?: string;
  fabric_slices: string[];
  chameleon_slices: string[];
  members: FederatedMember[];
  cross_connections: FederatedConnection[];
  fabric_member_summaries?: any[];
  chameleon_member_summaries?: any[];
  other_member_summaries?: any[];
}

export interface SliceFacilityPort {
  name: string;
  site: string;
  vlan: string;
  bandwidth: string;
  interfaces: SliceInterface[];
}

/** Plain-language explanation of a failure (backend app/failure_explainer.py). */
export interface FailureExplanation {
  /** Stable slug, e.g. "insufficient_resources"; "unknown" for the fallback. */
  category: string;
  /** What went wrong, in the user's terms. Never shown without `action`. */
  cause: string;
  /** What to do next (may point to FABRIC support when nothing is self-service). */
  action: string;
  source: 'slice' | 'boot_config' | 'weave_run' | 'generic';
  matched: boolean;
  /** Present only when the explanation is not already next to its raw text. */
  raw?: string;
  sliver?: string;
}

export interface SliceErrorMessage {
  sliver: string;
  message: string;
  explanation?: FailureExplanation;
}

export interface SlicePortMirror {
  name: string;
  mirror_interface_name: string;
  receive_interface_name: string;
  mirror_direction: string;
}

export interface SliceData {
  name: string;
  id: string;
  state: string;
  dirty: boolean;
  /** Set on another project member's slice; see SliceSummary. */
  read_only?: boolean;
  owned?: boolean;
  owner_email?: string;
  /** Saved topology graph positions, when the user arranged the graph. */
  layout?: SliceTopologyLayout | null;
  lease_start: string;
  lease_end: string;
  error_messages: SliceErrorMessage[];
  nodes: SliceNode[];
  networks: SliceNetwork[];
  facility_ports: SliceFacilityPort[];
  port_mirrors: SlicePortMirror[];
  chameleon_nodes?: ChameleonSliceNode[];
  graph: CyGraph;
  /** Set by renew when the lease already covered the request and was left as-is. */
  lease_unchanged?: boolean;
  /** Configured fabric.slice_policy.max_lease_hours; absent when the cap is disabled. */
  max_lease_hours?: number;
  warnings?: SliceWarning[];
}

export interface SliceWarning {
  code: string;
  message: string;
  [key: string]: unknown;
}

export interface ChameleonSliceNode {
  name: string;
  site: string;
  node_type: string;
  image_id?: string;
  connection_type?: 'fabnet_v4' | 'l2_stitch';
  lease_id?: string;
  instance_id?: string;
  status?: string;
}

export interface SiteInfo {
  name: string;
  lat: number;
  lon: number;
  state: string;
  hosts: number;
  cores_available: number;
  cores_capacity: number;
  ram_available: number;
  ram_capacity: number;
  disk_available: number;
  disk_capacity: number;
}

export interface ComponentModel {
  model: string;
  type: string;
  description: string;
}

export interface HostInfo {
  name: string;
  cores_available: number;
  cores_capacity: number;
  ram_available: number;
  ram_capacity: number;
  disk_available: number;
  disk_capacity: number;
  components: Record<string, { available: number; capacity: number }>;
}

/** One hop of a backbone path. Null numbers are unknown, never zero. */
export interface BackbonePathHop {
  from: string;
  to: string;
  /** Null when the two sites have no direct backbone link. */
  link: string | null;
  capacity: number | null;
  allocated: number | null;
  port_speed: number | null;
  /** Gbps a new reservation can use on this hop. */
  usable: number | null;
  /** A parallel link of unknown capacity might carry more than `usable`. */
  unknown_alternative: boolean;
}

export interface BackbonePath {
  /** Sites from source to destination. */
  path: string[];
  /** Intermediate sites, as used for L2PTP route hops. */
  route_hops: string[];
  hops: BackbonePathHop[];
  /** Narrowest hop in Gbps; null when any hop is unknown. */
  bottleneck: number | null;
}

export interface BackbonePathsResult {
  source: string;
  dest: string;
  bandwidth: number | null;
  /** Paths that carry `bandwidth` on known capacity (all known paths when no bandwidth was given). */
  paths: BackbonePath[];
  /** Paths that might carry it, because a hop's capacity is unknown. */
  unknown: BackbonePath[];
  /** The known path with the largest bottleneck, whether or not it is enough. */
  widest: BackbonePath | null;
  /** The route through the requested hops; null when no hops were asked about. */
  selected: BackbonePath | null;
}

export interface LinkInfo {
  site_a: string;
  site_b: string;
  bandwidth?: number | null;
  available_bandwidth?: number | null;
  allocated_bandwidth?: number | null;
  min_available_bandwidth?: number | null;
  /** Best single link's reservable bandwidth: what one L2PTP reservation can get. Null if unknown. */
  max_reservable_bandwidth?: number | null;
  /** True when a parallel link of unknown capacity might carry more than max_reservable_bandwidth. */
  unknown_alternative?: boolean;
  layer?: string;
  links?: Array<{
    name?: string | null;
    /** Slowest endpoint port speed from the advertised topology (Gbps), null if not advertised. */
    port_speed?: number | null;
    /** Null when unknown, including when a port is slower than the advertised capacity. */
    reservable_bandwidth?: number | null;
    bandwidth?: number | null;
    available_bandwidth?: number | null;
    allocated_bandwidth?: number | null;
    layer?: string;
    endpoints?: Array<{
      site?: string | null;
      port?: string | null;
    }>;
  }>;
}

export interface ComponentResource {
  available: number;
  allocated: number;
  capacity: number;
}

export interface SiteDetail extends SiteInfo {
  cores_allocated: number;
  ram_allocated: number;
  disk_allocated: number;
  components: Record<string, ComponentResource>;
}

export interface PrometheusResult {
  metric: Record<string, string>;
  value: [number, string];
}

export interface SiteMetrics {
  site: string;
  node_load1: PrometheusResult[];
  node_load5: PrometheusResult[];
  node_load15: PrometheusResult[];
  dataplaneInBits: PrometheusResult[];
  dataplaneOutBits: PrometheusResult[];
}

export interface LinkMetrics {
  site_a: string;
  site_b: string;
  a_to_b_in: PrometheusResult[];
  a_to_b_out: PrometheusResult[];
  b_to_a_in: PrometheusResult[];
  b_to_a_out: PrometheusResult[];
}

export interface ValidationIssue {
  severity: 'error' | 'warning';
  message: string;
  remedy: string;
}

export interface ValidationResult {
  valid: boolean;
  issues: ValidationIssue[];
}

export interface SliceKeySet {
  name: string;
  is_default: boolean;
  fingerprint: string;
  pub_key: string;
}

export interface ConfigStatus {
  configured: boolean;
  has_token: boolean;
  has_bastion_key: boolean;
  has_slice_key: boolean;
  token_info: {
    email?: string;
    name?: string;
    uuid?: string;
    exp?: number;
    projects?: ProjectInfo[];
    error?: string;
  } | null;
  project_id: string;
  bastion_username: string;
  bastion_pub_key?: string;
  bastion_key_fingerprint?: string;
  slice_pub_key?: string;
  slice_key_fingerprint?: string;
  default_slice_key?: string;
  slice_key_sets?: string[];
  ai_api_key_set?: boolean;
  ai_api_key_name?: string;
  ai_api_key_expires?: string;
  nrp_api_key_set?: boolean;
}

export interface ProjectInfo {
  uuid: string;
  name: string;
}

export interface ProjectsResponse {
  projects: ProjectInfo[];
  bastion_login: string;
  email: string;
  name: string;
}

export interface FileEntry {
  name: string;
  type: 'file' | 'dir';
  size: number;
  modified: string;
}

export interface ProvisionRule {
  id: string;
  source: string;
  slice_name: string;
  node_name: string;
  dest: string;
}

export interface BootUpload {
  id: string;
  source: string;   // path relative to container storage
  dest: string;      // absolute path on VM
}

export interface BootCommand {
  id: string;
  command: string;
  order: number;
}

export interface BootNetConfig {
  id: string;
  iface: string;
  mode: 'auto' | 'manual';
  ip?: string;
  subnet?: string;
  gateway?: string;
  order: number;
}

export interface BootConfig {
  uploads: BootUpload[];
  commands: BootCommand[];
  network: BootNetConfig[];
}

export interface ToolFile {
  filename: string;
  content?: string;
}

export interface VMTemplateVariant {
  label: string;
  dir: string;
}

export interface VMTemplateSummary {
  name: string;
  description: string;
  description_short?: string;
  image: string;
  created: string;
  dir_name: string;
  images: string[];
  variant_count: number;
  version: string;
}

export interface VMTemplateDetail extends VMTemplateSummary {
  boot_config?: BootConfig;
  variants?: Record<string, VMTemplateVariant>;
  setup_script?: string;
  remote_dir?: string;
  tools?: ToolFile[];
  cores?: number;
  ram?: number;
  disk?: number;
  site?: string;
  host?: string;
  image_type?: string;
  username?: string;
  instance_type?: string;
  components?: Array<{ name: string; model: string }>;
}

export interface VMTemplateVariantDetail {
  image: string;
  label: string;
  boot_config: BootConfig;
  template_name: string;
  variant_dir: string;
  remote_dir: string;
}

export interface BootExecResult {
  type: 'upload' | 'command' | 'network';
  id: string;
  status: 'ok' | 'error';
  detail?: string;
}

export interface BootConfigStreamEvent {
  event: 'node' | 'step' | 'output' | 'error' | 'done';
  node?: string;
  type?: string;
  id?: string;
  message: string;
  status?: string;
}

export interface ProjectPerson {
  name: string;
  email: string;
  uuid: string;
}

export interface ProjectFunding {
  agency: string;
  award_number: string;
  award_amount: number;
  directorate: string;
}

export interface ProjectDetails {
  uuid: string;
  name: string;
  description: string;
  project_type: string;
  active: boolean;
  created: string;
  communities: string[];
  tags: string[];
  project_lead: ProjectPerson | null;
  project_owners: ProjectPerson[];
  project_members: ProjectPerson[];
  project_creators: ProjectPerson[];
  project_funding: ProjectFunding[];
  slice_counts: {
    active: number;
    total: number;
  };
}

// -- Recipe types -----------------------------------------------------------

export interface RecipeSummary {
  name: string;
  description: string;
  description_short?: string;
  image_patterns: Record<string, string>;
  dir_name: string;
  starred: boolean;
}

export interface RecipeExecResult {
  recipe: string;
  node: string;
  results: Array<{ type: string; status: 'ok' | 'error'; detail?: string }>;
  status: 'ok' | 'partial' | 'error';
}

export interface UpdateInfo {
  current_version: string;
  latest_version: string;
  update_available: boolean;
  docker_hub_url: string;
  published_at: string | null;
}

export interface FacilityPortInterface {
  name: string;
  vlan_range: string[];
  local_name: string;
  device_name: string;
  allocated_vlans: string[];
  region: string;
}

export interface FacilityPortInfo {
  name: string;
  site: string;
  interfaces: FacilityPortInterface[];
}

// -- LoomAI Settings --------------------------------------------------------

export interface LoomAISettings {
  schema_version: number;
  paths: {
    storage_dir: string;
    config_dir: string;
    artifacts_dir: string;
    slices_dir: string;
    notebooks_dir: string;
    ai_tools_dir: string;
    token_file: string;
    bastion_key_file: string;
    slice_keys_dir: string;
    ssh_config_file: string;
    log_file: string;
  };
  fabric: {
    project_id: string;
    bastion_username: string;
    hosts: {
      credmgr: string;
      orchestrator: string;
      core_api: string;
      bastion: string;
      artifact_manager: string;
    };
    logging: { level: string };
    avoid_sites: string[];
    ssh_command_line: string;
    /** Lease cap for agent-initiated actions; 0 disables it. */
    slice_policy?: { max_lease_hours: number };
    /** List other project members' slices (read-only). */
    show_project_slices?: boolean;
  };
  ai: {
    fabric_api_key: string;
    fabric_api_key_name?: string;
    fabric_api_key_expires?: string;
    nrp_api_key: string;
    ai_server_url: string;
    nrp_server_url: string;
    custom_providers?: Array<{
      name: string;
      base_url: string;
      api_key: string;
      codex_provider?: boolean;
      endpoint_style?: 'auto' | 'chat' | 'responses' | 'non-chat';
    }>;
    tools: Record<string, boolean>;
    /** Coding harnesses ask before every shell command. Default true; only an explicit false disables it. */
    harness_command_approval?: boolean;
    /** Conversation capture for improving the assistant (Langfuse); off unless opted in. */
    improvement?: {
      capture_conversations?: boolean;
      /** Set once the onboarding consent prompt was answered either way. */
      capture_conversations_answered?: boolean;
      capture_conversations_decided_at?: string;
    };
    /** Self-hosted Langfuse; the hub may inject it via environment instead. secret_key is masked. */
    langfuse?: {
      host?: string;
      public_key?: string;
      secret_key?: string;
    };
    assistant?: {
      strict_fabric_query_contract?: boolean;
      final_answer_retry?: boolean;
      final_answer_retry_scope?: 'all' | 'useful_tier';
      compact_fabric_resource_tools?: boolean;
      resource_query_generation_defaults?: boolean;
      resource_query_generation?: {
        default?: {
          temperature?: number;
          top_p?: number;
          max_output_tokens?: number;
        };
        models?: Record<string, {
          temperature?: number;
          top_p?: number;
          max_output_tokens?: number;
        }>;
      };
      capability_profiles_enabled?: boolean;
      capability_profile_path?: string;
    };
  };
  chameleon?: {
    enabled: boolean;
    default_site?: string;
    ssh_key_file?: string;
    password_auth?: {
      username?: string;
      password?: string;
    };
    sites: Record<string, {
      auth_type?: 'application_credential' | 'password';
      auth_url?: string;
      default_key_name?: string;
      app_credential_id?: string;
      app_credential_secret?: string;
      project_id?: string;
      project_name?: string;
      project_domain_name?: string;
      identity_provider?: string;
      protocol?: string;
      discovery_endpoint?: string;
      client_id?: string;
      client_secret?: string;
      access_token_type?: string;
      openid_scope?: string;
    }>;
  };
  sphere?: {
    enabled: boolean;
    grpc_endpoint?: string;
    grpc_port?: number;
    api_endpoint?: string;
    username?: string;
    password?: string;
    token?: string;
    default_project?: string;
  };
  services: {
    jupyter_port: number;
    model_proxy_port: number;
  };
  tool_configs: Record<string, object>;
  views?: {
    federated_enabled?: boolean;
    composite_enabled?: boolean;
  };
  ui?: {
    /** Start the onboarding tour once per browser session (default true). */
    show_tour_on_login?: boolean;
  };
}

export interface ToolConfigStatus {
  tool: string;
  has_config: boolean;
  files: string[];
}

export type HarnessConfigStatus = 'configured' | 'user_modified' | 'stale';

export interface HarnessConfigFileStatus {
  root: 'workspace' | 'home';
  path: string;
  state: 'configured' | 'missing' | 'stale' | 'user_modified';
  state_label: string;
  reason: string;
}

export interface HarnessConfigStatusEntry {
  name: string;
  label: string;
  description: string;
  status: HarnessConfigStatus;
  status_label: string;
  configured: boolean;
  needs_sync: boolean;
  expected_files: number;
  configured_files: number;
  stale_files: number;
  user_modified_files: number;
  docs_url: string;
  files: HarnessConfigFileStatus[];
}

export interface HarnessConfigStatusResponse {
  status: string;
  workspace: string;
  home: string;
  harnesses: HarnessConfigStatusEntry[];
}

export interface HarnessConfigSyncResponse {
  status: string;
  workspace: string;
  home: string;
  harness: HarnessConfigStatusEntry;
}

export interface HarnessConfigResetResponse extends HarnessConfigSyncResponse {
  reset_files: number;
}

export interface UserInfo {
  uuid: string;
  name: string;
  email: string;
  is_active: boolean;
  added_at: string;
}

export interface UsersResponse {
  active_user: string | null;
  users: UserInfo[];
}

// -- Resource Calendar types ------------------------------------------------
// Matches the response from fablib.get_manager().resources_calendar()

export interface CalendarSiteSlot {
  name: string;
  cores_available: number;
  cores_capacity: number;
  ram_available: number;
  ram_capacity: number;
  disk_available: number;
  disk_capacity: number;
  components: Record<string, { available: number; capacity: number }>;
}

export interface CalendarHostSlot {
  name: string;
  cores_available: number;
  cores_capacity: number;
  ram_available: number;
  ram_capacity: number;
  disk_available: number;
  disk_capacity: number;
  components: Record<string, { available: number; capacity: number }>;
}

export interface CalendarTimeSlot {
  start: string;
  end: string;
  sites?: CalendarSiteSlot[];
  hosts?: CalendarHostSlot[];
}

export interface CalendarData {
  data: CalendarTimeSlot[];
  interval: string;
  query_start: string;
  query_end: string;
  total: number;
}

export interface NextAvailableResult {
  available_now: Array<{ site: string; cores_available: number; ram_available: number }>;
  available_soon: Array<{
    site: string;
    earliest_time: string;
    freeing_slices: Array<{ name: string; lease_end: string }>;
    projected_cores: number;
    projected_ram: number;
  }>;
  not_available: Array<{ site: string; reason: string }>;
}

export interface AlternativeResult {
  requested: { cores?: number; ram?: number; disk?: number; gpu?: string };
  preferred_site: string;
  preferred_available: boolean;
  alternatives: Array<{
    type: 'different_site' | 'reduced_config' | 'wait';
    site: string;
    available_now?: boolean;
    cores_available?: number;
    ram_available?: number;
    has_requested_gpu?: boolean;
    suggestion?: string;
    earliest_time?: string;
    freeing_slices?: string[];
  }>;
}

// -- Experiment types -------------------------------------------------------

export interface ExperimentVariable {
  name: string;
  label: string;
  type: 'string' | 'number' | 'site' | 'chameleon_site';
  default: string | number;
  required: boolean;
}

// -- Reservation types ------------------------------------------------------

export interface Reservation {
  id: string;
  slice_name: string;
  scheduled_time: string;
  duration_hours: number;
  auto_submit: boolean;
  status: 'pending' | 'active' | 'completed' | 'failed';
  created_at: string;
  error?: string | null;
}
