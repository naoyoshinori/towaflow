/* eslint-disable */
// Auto-generated from docs/generated/openapi-v1.json by tools/generate_ts_types.py.
// Do not edit manually; run `python3 tools/generate_ts_types.py` to regenerate.

export interface AcpAgentConfig {
  command: string;
  configs?: AgentConfigEntry[];
  disable_towaflow_mcp?: boolean;
  options?: string;
  probe_result?: Record<string, unknown> | null;
}

export interface AcpAgentToolDefinition {
  config: AcpAgentConfig;
  display_name: string;
  name?: string | null;
  type: "acp";
}

export interface AcpAgentToolResponse {
  config: AcpAgentConfig;
  created_at: string;
  display_name: string;
  name: string;
  type: "acp";
  updated_at: string;
  version: number;
}

export interface AgentConfigEntry {
  name: string;
  session_settings?: Record<string, string | boolean | number>;
}

export type AgentEventEmpty = Record<string, unknown>;

export interface AgentEventKnowledgeCreated {
  knowledge_id: number;
  title: string;
  type: "task" | "instruction" | "preset" | "note";
}

export interface AgentEventKnowledgeUpdated {
  knowledge_id: number;
  title: string;
  type: "task" | "instruction" | "preset" | "note";
}

export interface AgentEventRequestAsked {
  kind: "permission" | "question";
  request_id: number;
  source: "acp";
}

export interface AgentEventRequestSettled {
  kind: "permission" | "question";
  request_id: number;
}

export type AgentEventStarted = Record<string, unknown>;

export interface AgentEventStatus {
  phase: "working" | "waiting_background";
}

export interface AgentEventStderrDelta {
  text: string;
}

export interface AgentEventTaskCreated {
  task_number: number;
  title: string;
}

export interface AgentEventTaskUpdated {
  task_number: number;
  title: string;
}

export interface AgentEventTerminal {
  message?: string | null;
}

export interface AgentEventTextDelta {
  part_id?: string | null;
  text: string;
}

export interface AgentEventTextSnapshot {
  part_id?: string | null;
  text: string;
}

export interface AgentEventTool {
  call_id: string;
  input?: string | null;
  status: string;
  title?: string | null;
  tool: string;
}

export interface AgentProbe {
  command: string;
  options?: string;
}

export interface AgentProbeResponse {
  message: string | null;
  ok: boolean;
  result: Record<string, unknown> | null;
}

export interface AgentRequestReply {
  answers?: string[][] | null;
  decision?: "allow_once" | "allow_always" | "deny" | null;
}

export interface AgentRequestResponse {
  created_at: string;
  id: number;
  kind: "permission" | "question";
  payload: Record<string, unknown>;
  resolved_at: string | null;
  response: Record<string, unknown> | null;
  source: "acp";
  state: "pending" | "delivering" | "delivery_failed" | "resolved" | "cancelled" | "interrupted";
}

export interface AgentToolSummaryResponse {
  config_names: string[];
  created_at: string;
  display_name: string;
  name: string;
  type: "command" | "acp";
  updated_at: string;
  version: number;
}

export interface AuditEntryResponse {
  client: string;
  created_at: string;
  detail: unknown;
  id: number;
  kind: string;
  who: string;
}

export interface CapabilitiesEnums {
  agent_runtime_phases: string[];
  agent_types: string[];
  chat_runtime_states: string[];
  execution_modes: string[];
  job_states: string[];
  knowledge_types: string[];
  message_kinds: string[];
  notification_kinds: string[];
  permission_rule_kinds: string[];
  queue_states: string[];
  task_statuses: string[];
  workflow_types: string[];
}

export interface CapabilitiesFeatures {
  docker_compose_available: boolean;
  etag: boolean;
  idempotency_key: boolean;
  sse_tickets: boolean;
  ui_enabled: boolean;
}

export interface CapabilitiesLimits {
  background_wait_timeout_sec: number;
  max_acp_prompt_bytes: number;
  max_client_preference_bytes: number;
  max_command_prompt_bytes: number;
  max_command_prompt_chars: number;
  max_concurrent_runs: number;
  max_page_size: number;
  max_request_bytes: number;
  max_text_chars: number;
  max_upload_file_bytes: number;
  sse_ticket_ttl_seconds: number;
}

export interface CapabilitiesResponse {
  api_version: "v1";
  enums: CapabilitiesEnums;
  features: CapabilitiesFeatures;
  limits: CapabilitiesLimits;
  schema_version: number;
  server_version: string;
}

export interface ChangeEventHello {
  revision: number;
}

export interface ChangeEventUpdate {
  areas: string[];
  revision: number;
  targets?: Record<string, (string | number)[]> | null;
  workspace: string | null;
}

export interface ChatCreate {
  agent_config_name?: string | null;
  agent_tool_name?: string | null;
  title?: string | null;
}

export interface ChatMessageCreate {
  content: string;
  instructions?: string[] | null;
  role: "user";
}

export interface ChatNotificationSource {
  chat_number: number;
  type: "chat";
  workspace_name: string;
}

export interface ChatResponse {
  agent_config_name: string | null;
  agent_session_id: string | null;
  agent_tool: ReferenceSummary | null;
  archived: boolean;
  created_at: string;
  number: number;
  pinned_at: string | null;
  runtime: ChatRuntimeResponse;
  title: string;
  updated_at: string;
  version: number;
  workspace_name: string;
}

export interface ChatRuntimeResponse {
  active_turn_id: string | null;
  has_background_activity?: boolean;
  open_request_count: number;
  phase?: "working" | "waiting_background" | null;
  state: "idle" | "running" | "waiting_input";
}

export interface ChatTaskCreate {
  content?: string | null;
  message_id?: number | null;
  status?: "todo" | "in_progress" | "done";
  title?: string | null;
}

export interface ChatUpdate {
  agent_config_name?: string | null;
  agent_tool_name?: string | null;
  archived?: boolean;
  pinned?: boolean;
  title?: string;
}

export interface ClientPreferencesResponse {
  namespace: string;
  updated_at: string | null;
  values: Record<string, unknown>;
}

export interface ClientPreferencesUpdate {
  values: Record<string, unknown>;
}

export interface CommandAgentConfig {
  command: string;
  options?: string;
}

export interface CommandAgentToolDefinition {
  config: CommandAgentConfig;
  display_name: string;
  name?: string | null;
  type: "command";
}

export interface CommandAgentToolResponse {
  config: CommandAgentConfig;
  created_at: string;
  display_name: string;
  name: string;
  type: "command";
  updated_at: string;
  version: number;
}

export interface CommandPreview {
  command: string;
  kind?: "command" | "acp" | "workflow";
  options?: string;
}

export interface CommandPreviewResponse {
  arguments: string[] | null;
  message: string | null;
  ok: boolean;
}

export interface ContainerProfileCreate {
  compose_yaml: string;
  display_name: string;
  name: string;
  probe_result?: Record<string, unknown> | null;
  service: string;
}

export interface ContainerProfileProbe {
  compose_yaml: string;
  service: string;
}

export interface ContainerProfileProbeResponse {
  message?: string | null;
  ok: boolean;
  result?: Record<string, unknown> | null;
  warnings: string[];
}

export interface ContainerProfileResponse {
  compose_yaml: string;
  created_at: string;
  display_name: string;
  name: string;
  probe_result?: Record<string, unknown> | null;
  service: string;
  updated_at: string;
  version: number;
}

export interface ContainerProfileSummaryResponse {
  created_at: string;
  display_name: string;
  name: string;
  service: string;
  updated_at: string;
  version: number;
}

export interface ContainerProfileUpdate {
  compose_yaml?: string;
  display_name?: string;
  probe_result?: Record<string, unknown> | null;
  service?: string;
}

export interface CursorPageInfo {
  has_more: boolean;
  next_cursor: string | null;
}

export interface CursorResponse_ChatResponse_ {
  items: ChatResponse[];
  page_info: CursorPageInfo;
}

export interface CursorResponse_KnowledgeSummaryResponse_ {
  items: KnowledgeSummaryResponse[];
  page_info: CursorPageInfo;
}

export interface ErrorDetail {
  code: string;
  details?: Record<string, unknown> | null;
  fields?: ErrorField[] | null;
  message: string;
}

export interface ErrorField {
  message: string;
  name: string;
}

export interface ErrorResponse {
  error: ErrorDetail;
}

export interface EventTicketCreate {
  stream?: "events" | "agent_events";
}

export interface EventTicketResponse {
  expires_at: string;
  ticket: string;
}

export interface JobCreate {
  preset_id?: number | null;
  queue_number: number;
  queue_position?: number | null;
  task_number: number;
  workflow_name?: string | null;
}

export interface JobNotificationSource {
  job_number: number;
  queue_number?: number | null;
  type: "job";
  workspace_name: string;
}

export interface JobResponse {
  agent_session_id: string | null;
  created_at: string;
  exec_result: string | null;
  finished_at: string | null;
  number: number;
  phase?: "working" | "waiting_background" | null;
  preset: PresetReferenceSummary | null;
  queue_number: number | null;
  queue_position: number | null;
  runtime: ChatRuntimeResponse;
  started_at: string | null;
  state: "queued" | "on_hold" | "running" | "verifying" | "user_input_required" | "completed" | "failed" | "cancelled";
  task_content: string | null;
  task_number: number | null;
  task_title: string | null;
  updated_at: string;
  version: number;
  workflow: ReferenceSummary | null;
  workflow_result: string | null;
  workspace_name: string;
}

export interface JobSummaryResponse {
  agent_session_id: string | null;
  created_at: string;
  exec_result: string | null;
  finished_at: string | null;
  number: number;
  phase?: "working" | "waiting_background" | null;
  preset: PresetReferenceSummary | null;
  queue_number: number | null;
  queue_position: number | null;
  runtime: ChatRuntimeResponse;
  started_at: string | null;
  state: "queued" | "on_hold" | "running" | "verifying" | "user_input_required" | "completed" | "failed" | "cancelled";
  task_number: number | null;
  task_title: string | null;
  updated_at: string;
  version: number;
  workflow: ReferenceSummary | null;
  workflow_result: string | null;
  workspace_name: string;
}

export interface JobUpdate {
  preset_id?: number | null;
  queue_number?: number;
  queue_position?: number;
  state?: "queued" | "on_hold";
  workflow_name?: string | null;
}

export interface KnowledgeCreate {
  content?: string;
  favorite?: boolean;
  pinned?: boolean;
  title: string;
  type: "task" | "instruction" | "preset" | "note";
}

export interface KnowledgePinOrderUpdate {
  ids: number[];
  type: "task" | "instruction" | "preset" | "note";
}

export interface KnowledgeResponse {
  archived: boolean;
  content: string;
  created_at: string;
  favorited_at: string | null;
  id: number;
  pin_order: number | null;
  pinned_at: string | null;
  title: string;
  type: "task" | "instruction" | "preset" | "note";
  updated_at: string;
  version: number;
}

export interface KnowledgeSummaryResponse {
  archived: boolean;
  created_at: string;
  excerpt: string;
  favorited_at: string | null;
  id: number;
  pin_order: number | null;
  pinned_at: string | null;
  title: string;
  type: "task" | "instruction" | "preset" | "note";
  updated_at: string;
  version: number;
}

export interface KnowledgeUpdate {
  archived?: boolean;
  content?: string;
  favorite?: boolean;
  pinned?: boolean;
  title?: string;
  type?: "task" | "instruction" | "preset" | "note";
}

export interface ListResponse_AgentRequestResponse_ {
  items: AgentRequestResponse[];
}

export interface ListResponse_JobSummaryResponse_ {
  items: JobSummaryResponse[];
}

export interface ListResponse_KnowledgeSummaryResponse_ {
  items: KnowledgeSummaryResponse[];
}

export interface ListResponse_PresetResponse_ {
  items: PresetResponse[];
}

export interface ListResponse_QueueResponse_ {
  items: QueueResponse[];
}

export interface LogChunkResponse {
  finished: boolean;
  next_offset: number;
  offset: number;
  source: "workflow" | "summary";
  text: string;
  total_bytes: number;
}

export interface LogoutResponse {
  result: "ok";
}

export interface MeResponse {
  name: string;
  role: "viewer" | "user" | "admin";
  workspaces: string[];
}

export interface MessageItem {
  content: string;
  created_at: string;
  id: number;
  kind: "text" | "tool_call" | "request_event" | "system_notice" | "instruction" | "auto_followup";
  payload: Record<string, unknown> | null;
  role: "user" | "assistant" | "system" | "tool";
  turn_id: string | null;
}

export interface NotificationItem {
  created_at: string;
  dismiss_policy: "user" | "system";
  id: number;
  kind: "job_failed" | "job_completed" | "job_cancelled" | "job_user_input_required" | "chat_user_input_required" | "configuration_issue";
  severity: "info" | "warning" | "action" | "error";
  source: ChatNotificationSource | JobNotificationSource | QueueNotificationSource | WorkspaceNotificationSource | SystemNotificationSource;
}

export interface NotificationListResponse {
  active_count: number;
  items: NotificationItem[];
}

export interface PagedResponse_AuditEntryResponse_ {
  items: AuditEntryResponse[];
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

export interface PagedResponse_JobSummaryResponse_ {
  items: JobSummaryResponse[];
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

export interface PagedResponse_PermissionRuleResponse_ {
  items: PermissionRuleResponse[];
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

export interface PagedResponse_TaskSummaryResponse_ {
  items: TaskSummaryResponse[];
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

export interface PagedResponse_TokenResponse_ {
  items: TokenResponse[];
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

export interface PagedResponse_Union_Annotated_Union_AcpAgentToolResponse__CommandAgentToolResponse___FieldInfo_annotation_NoneType__required_True__discriminator__type_____AgentToolSummaryResponse__ {
  items: (AcpAgentToolResponse | CommandAgentToolResponse | AgentToolSummaryResponse)[];
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

export interface PagedResponse_Union_ContainerProfileResponse__ContainerProfileSummaryResponse__ {
  items: (ContainerProfileResponse | ContainerProfileSummaryResponse)[];
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

export interface PagedResponse_Union_WorkflowResponse__WorkflowSummaryResponse__ {
  items: (WorkflowResponse | WorkflowSummaryResponse)[];
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

export interface PagedResponse_WorkspaceResponse_ {
  items: WorkspaceResponse[];
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

export interface PermissionRuleResponse {
  created_at: string;
  created_by: string;
  id: number;
  kind: string;
  label: string;
  match_target: string;
  tool_name: string;
}

export interface PresetCreate {
  agent_config_name?: string | null;
  agent_tool_name?: string | null;
  name: string;
  prompt_knowledge_ids?: number[];
}

export interface PresetOrderUpdate {
  ids: number[];
}

export interface PresetPromptLink {
  archived: boolean;
  content: string;
  id: number;
  title: string;
}

export interface PresetReferenceSummary {
  id: number | null;
  name: string;
  status: "ok" | "missing";
}

export interface PresetResponse {
  agent_config_name: string | null;
  agent_tool: ReferenceSummary | null;
  created_at: string;
  id: number;
  name: string;
  prompt_knowledges: PresetPromptLink[];
  sort_order: number;
  updated_at: string;
  version: number;
}

export interface PresetUpdate {
  agent_config_name?: string | null;
  agent_tool_name?: string | null;
  name?: string;
  prompt_knowledge_ids?: number[];
}

export interface QueueCreate {
  name: string;
  preset_id?: number | null;
  work_directory?: string | null;
  workflow_name?: string | null;
}

export interface QueueListOrderUpdate {
  numbers: number[];
}

export interface QueueNotificationSource {
  issue: string;
  queue_number: number;
  type: "queue";
  workspace_name: string;
}

export interface QueueOrderUpdate {
  job_numbers: number[];
}

export interface QueueResponse {
  created_at: string;
  name: string;
  number: number;
  preset: PresetReferenceSummary | null;
  sort_order: number;
  state: "running" | "stopped";
  updated_at: string;
  version: number;
  work_directory: string | null;
  workflow: ReferenceSummary | null;
  workspace_name: string;
}

export interface QueueUpdate {
  name?: string;
  preset_id?: number | null;
  work_directory?: string | null;
  workflow_name?: string | null;
}

export interface ReferenceSummary {
  display_name: string | null;
  name: string;
  status: "ok" | "missing";
}

export interface SessionResponse {
  name: string;
}

export interface StatusResponse {
  api_version: "v1";
  schema_version: number;
  status: "ok";
}

export interface StreamPageInfo {
  has_more: boolean;
  next_after_id: number | null;
}

export interface StreamResponse_MessageItem_ {
  items: MessageItem[];
  page_info: StreamPageInfo;
}

export interface SystemNotificationSource {
  issue: string;
  type: "system";
}

export interface SystemRetrySettingsPatch {
  clear_agent_on_retry?: boolean;
  clear_workflow_on_retry?: boolean;
}

export interface SystemRetrySettingsPut {
  clear_agent_on_retry: boolean;
  clear_workflow_on_retry: boolean;
}

export interface SystemRetrySettingsResponse {
  clear_agent_on_retry: boolean;
  clear_workflow_on_retry: boolean;
}

export interface SystemRuntimeSettingsPatch {
  background_wait_timeout_sec?: number;
  max_concurrent_runs?: number;
}

export interface SystemRuntimeSettingsPut {
  background_wait_timeout_sec: number;
  max_concurrent_runs: number;
}

export interface SystemRuntimeSettingsResponse {
  background_wait_timeout_sec: number;
  max_concurrent_runs: number;
}

export interface TaskCreate {
  chat_number?: number | null;
  content?: string;
  status?: "todo" | "in_progress" | "done";
  title: string;
}

export interface TaskLatestJob {
  number: number;
  queue_name: string | null;
  queue_number: number | null;
  queue_position: number | null;
  state: "queued" | "on_hold" | "running" | "verifying" | "user_input_required" | "completed" | "failed" | "cancelled";
}

export interface TaskResponse {
  archived: boolean;
  chat_number: number | null;
  content: string;
  created_at: string;
  latest_job: TaskLatestJob | null;
  number: number;
  pinned_at: string | null;
  status: "todo" | "in_progress" | "done";
  title: string;
  updated_at: string;
  version: number;
  workspace_name: string;
}

export interface TaskSummaryResponse {
  archived: boolean;
  chat_number: number | null;
  created_at: string;
  latest_job: TaskLatestJob | null;
  number: number;
  pinned_at: string | null;
  status: "todo" | "in_progress" | "done";
  title: string;
  updated_at: string;
  version: number;
  workspace_name: string;
}

export interface TaskUpdate {
  archived?: boolean;
  content?: string;
  pinned?: boolean;
  status?: "todo" | "in_progress" | "done";
  title?: string;
}

export interface TokenCreate {
  expires_at?: string | null;
  name: string;
  role: "viewer" | "user" | "admin";
  workspaces?: string[];
}

export interface TokenCreatedResponse {
  secret: string;
  token: TokenResponse;
}

export interface TokenResponse {
  created_at: string;
  expires_at: string | null;
  last_used: string | null;
  name: string;
  revoked_at: string | null;
  role: "viewer" | "user" | "admin";
  workspaces: string[];
}

export interface WorkflowConfig {
  command: string;
  options?: string;
  timeout_sec?: number;
}

export interface WorkflowDefinition {
  config: WorkflowConfig;
  display_name: string;
  name?: string | null;
  type: "command";
}

export interface WorkflowResponse {
  config: WorkflowConfig;
  created_at: string;
  display_name: string;
  name: string;
  type: "command";
  updated_at: string;
  version: number;
  workspace_name: string;
}

export interface WorkflowSummaryResponse {
  created_at: string;
  display_name: string;
  name: string;
  timeout_sec: number;
  type: "command";
  updated_at: string;
  version: number;
  workspace_name: string;
}

export interface WorkspaceAgentProbe {
  agent_tool_name: string;
  container_profile_name?: string | null;
  execution_mode?: "host" | "docker" | null;
  work_directory?: string | null;
}

export interface WorkspaceAgentsMdResponse {
  content: string;
  exists: boolean;
  path: string;
  sha256: string | null;
  size_bytes: number;
  updated_at: string | null;
}

export interface WorkspaceAgentsMdUpdate {
  content: string;
  expected_sha256?: string | null;
  force?: boolean;
}

export interface WorkspaceCreate {
  container_profile_name?: string | null;
  display_name: string;
  execution_mode?: "host" | "docker";
  name: string;
  work_directory?: string | null;
}

export interface WorkspaceFileListResponse {
  items: WorkspaceFileResponse[];
}

export interface WorkspaceFileResponse {
  created_at: string;
  filename: string;
  relative_path: string;
  size_bytes: number;
}

export interface WorkspaceNotificationSource {
  issue: string;
  type: "workspace";
  workspace_name: string;
}

export interface WorkspaceResponse {
  archived: boolean;
  container_active?: boolean;
  container_profile_name?: string | null;
  container_state?: "stopped" | "running" | null;
  created_at: string;
  display_name: string;
  execution_mode?: "host" | "docker";
  last_agent_config_name?: string | null;
  last_agent_tool?: ReferenceSummary | null;
  name: string;
  updated_at: string;
  version: number;
  work_directory: string | null;
}

export interface WorkspaceUpdate {
  archived?: boolean;
  container_profile_name?: string | null;
  display_name?: string;
  execution_mode?: "host" | "docker";
  work_directory?: string | null;
}

export interface ApiOperations {
  cancelChat: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/cancel";
    request: never;
    response: ChatResponse;
  };
  cancelJob: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/jobs/{job_number}/cancel";
    request: never;
    response: JobResponse;
  };
  cancelQueue: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/queues/{queue_number}/cancel";
    request: never;
    response: QueueResponse;
  };
  createAgentTool: {
    method: "POST";
    path: "/api/v1/agent-tools";
    request: AcpAgentToolDefinition | CommandAgentToolDefinition;
    response: AcpAgentToolResponse | CommandAgentToolResponse;
  };
  createAuthSession: {
    method: "POST";
    path: "/api/v1/auth/session";
    request: never;
    response: SessionResponse;
  };
  createChat: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/chats";
    request: ChatCreate;
    response: ChatResponse;
  };
  createChatMessage: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/messages";
    request: ChatMessageCreate;
    response: MessageItem;
  };
  createContainerProfile: {
    method: "POST";
    path: "/api/v1/container-profiles";
    request: ContainerProfileCreate;
    response: ContainerProfileResponse;
  };
  createEventTicket: {
    method: "POST";
    path: "/api/v1/events/ticket";
    request: EventTicketCreate | null;
    response: EventTicketResponse;
  };
  createJob: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/jobs";
    request: JobCreate;
    response: JobResponse;
  };
  createJobMessage: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/jobs/{job_number}/messages";
    request: ChatMessageCreate;
    response: MessageItem;
  };
  createKnowledge: {
    method: "POST";
    path: "/api/v1/knowledge";
    request: KnowledgeCreate;
    response: KnowledgeResponse;
  };
  createPreset: {
    method: "POST";
    path: "/api/v1/agent-presets";
    request: PresetCreate;
    response: PresetResponse;
  };
  createQueue: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/queues";
    request: QueueCreate;
    response: QueueResponse;
  };
  createTask: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/tasks";
    request: TaskCreate;
    response: TaskResponse;
  };
  createTaskFromChat: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/tasks";
    request: ChatTaskCreate;
    response: TaskResponse;
  };
  createToken: {
    method: "POST";
    path: "/api/v1/tokens";
    request: TokenCreate;
    response: TokenCreatedResponse;
  };
  createWorkflow: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/workflows";
    request: WorkflowDefinition;
    response: WorkflowResponse;
  };
  createWorkspace: {
    method: "POST";
    path: "/api/v1/workspaces";
    request: WorkspaceCreate;
    response: WorkspaceResponse;
  };
  deleteAgentTool: {
    method: "DELETE";
    path: "/api/v1/agent-tools/{agent_tool_name}";
    request: never;
    response: void;
  };
  deleteChat: {
    method: "DELETE";
    path: "/api/v1/workspaces/{workspace_name}/chats/{chat_number}";
    request: never;
    response: void;
  };
  deleteClientPreferenceKey: {
    method: "DELETE";
    path: "/api/v1/client-preferences/{namespace}/{key}";
    request: never;
    response: void;
  };
  deleteContainerProfile: {
    method: "DELETE";
    path: "/api/v1/container-profiles/{profile_name}";
    request: never;
    response: void;
  };
  deleteJob: {
    method: "DELETE";
    path: "/api/v1/workspaces/{workspace_name}/jobs/{job_number}";
    request: never;
    response: void;
  };
  deleteKnowledge: {
    method: "DELETE";
    path: "/api/v1/knowledge/{knowledge_id}";
    request: never;
    response: void;
  };
  deletePreset: {
    method: "DELETE";
    path: "/api/v1/agent-presets/{preset_id}";
    request: never;
    response: void;
  };
  deleteQueue: {
    method: "DELETE";
    path: "/api/v1/workspaces/{workspace_name}/queues/{queue_number}";
    request: never;
    response: void;
  };
  deleteTask: {
    method: "DELETE";
    path: "/api/v1/workspaces/{workspace_name}/tasks/{task_number}";
    request: never;
    response: void;
  };
  deleteToken: {
    method: "DELETE";
    path: "/api/v1/tokens/{name}";
    request: never;
    response: void;
  };
  deleteWorkflow: {
    method: "DELETE";
    path: "/api/v1/workspaces/{workspace_name}/workflows/{workflow_name}";
    request: never;
    response: void;
  };
  deleteWorkspaceAgentsMd: {
    method: "DELETE";
    path: "/api/v1/workspaces/{workspace_name}/agents-md";
    request: never;
    response: WorkspaceAgentsMdResponse;
  };
  deleteWorkspacePermission: {
    method: "DELETE";
    path: "/api/v1/workspaces/{workspace_name}/permissions/{rule_id}";
    request: never;
    response: void;
  };
  destroyWorkspaceContainer: {
    method: "DELETE";
    path: "/api/v1/workspaces/{workspace_name}/container";
    request: never;
    response: void;
  };
  dismissNotification: {
    method: "POST";
    path: "/api/v1/notifications/{notification_id}/dismiss";
    request: never;
    response: void;
  };
  duplicateKnowledge: {
    method: "POST";
    path: "/api/v1/knowledge/{knowledge_id}/duplicate";
    request: never;
    response: KnowledgeResponse;
  };
  getAgentTool: {
    method: "GET";
    path: "/api/v1/agent-tools/{agent_tool_name}";
    request: never;
    response: AcpAgentToolResponse | CommandAgentToolResponse | AgentToolSummaryResponse;
  };
  getAuditEntry: {
    method: "GET";
    path: "/api/v1/audit/{entry_id}";
    request: never;
    response: AuditEntryResponse;
  };
  getCapabilities: {
    method: "GET";
    path: "/api/v1/capabilities";
    request: never;
    response: CapabilitiesResponse;
  };
  getChat: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/chats/{chat_number}";
    request: never;
    response: ChatResponse;
  };
  getClientPreferences: {
    method: "GET";
    path: "/api/v1/client-preferences/{namespace}";
    request: never;
    response: ClientPreferencesResponse;
  };
  getContainerProfile: {
    method: "GET";
    path: "/api/v1/container-profiles/{profile_name}";
    request: never;
    response: ContainerProfileResponse | ContainerProfileSummaryResponse;
  };
  getCurrentPrincipal: {
    method: "GET";
    path: "/api/v1/me";
    request: never;
    response: MeResponse;
  };
  getJob: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/jobs/{job_number}";
    request: never;
    response: JobResponse;
  };
  getJobLogs: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/jobs/{job_number}/logs";
    request: never;
    response: LogChunkResponse;
  };
  getKnowledge: {
    method: "GET";
    path: "/api/v1/knowledge/{knowledge_id}";
    request: never;
    response: KnowledgeResponse;
  };
  getPreset: {
    method: "GET";
    path: "/api/v1/agent-presets/{preset_id}";
    request: never;
    response: PresetResponse;
  };
  getQueue: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/queues/{queue_number}";
    request: never;
    response: QueueResponse;
  };
  getStatus: {
    method: "GET";
    path: "/api/v1/status";
    request: never;
    response: StatusResponse;
  };
  getSystemRetrySettings: {
    method: "GET";
    path: "/api/v1/system/settings/retry";
    request: never;
    response: SystemRetrySettingsResponse;
  };
  getSystemRuntimeSettings: {
    method: "GET";
    path: "/api/v1/system/settings/runtime";
    request: never;
    response: SystemRuntimeSettingsResponse;
  };
  getTask: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/tasks/{task_number}";
    request: never;
    response: TaskResponse;
  };
  getWorkflow: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/workflows/{workflow_name}";
    request: never;
    response: WorkflowResponse | WorkflowSummaryResponse;
  };
  getWorkspace: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}";
    request: never;
    response: WorkspaceResponse;
  };
  getWorkspaceAgentsMd: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/agents-md";
    request: never;
    response: WorkspaceAgentsMdResponse;
  };
  listAgentTools: {
    method: "GET";
    path: "/api/v1/agent-tools";
    request: never;
    response: PagedResponse_Union_Annotated_Union_AcpAgentToolResponse__CommandAgentToolResponse___FieldInfo_annotation_NoneType__required_True__discriminator__type_____AgentToolSummaryResponse__;
  };
  listAuditEntries: {
    method: "GET";
    path: "/api/v1/audit";
    request: never;
    response: PagedResponse_AuditEntryResponse_;
  };
  listChatMessages: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/messages";
    request: never;
    response: StreamResponse_MessageItem_;
  };
  listChatRequests: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/chats/{number}/requests";
    request: never;
    response: ListResponse_AgentRequestResponse_;
  };
  listChats: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/chats";
    request: never;
    response: CursorResponse_ChatResponse_;
  };
  listContainerProfiles: {
    method: "GET";
    path: "/api/v1/container-profiles";
    request: never;
    response: PagedResponse_Union_ContainerProfileResponse__ContainerProfileSummaryResponse__;
  };
  listJobMessages: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/jobs/{job_number}/messages";
    request: never;
    response: StreamResponse_MessageItem_;
  };
  listJobRequests: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/jobs/{number}/requests";
    request: never;
    response: ListResponse_AgentRequestResponse_;
  };
  listJobs: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/jobs";
    request: never;
    response: PagedResponse_JobSummaryResponse_;
  };
  listKnowledge: {
    method: "GET";
    path: "/api/v1/knowledge";
    request: never;
    response: CursorResponse_KnowledgeSummaryResponse_;
  };
  listNotifications: {
    method: "GET";
    path: "/api/v1/notifications";
    request: never;
    response: NotificationListResponse;
  };
  listPresets: {
    method: "GET";
    path: "/api/v1/agent-presets";
    request: never;
    response: ListResponse_PresetResponse_;
  };
  listQueueJobs: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/queues/{queue_number}/jobs";
    request: never;
    response: ListResponse_JobSummaryResponse_;
  };
  listQueues: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/queues";
    request: never;
    response: ListResponse_QueueResponse_;
  };
  listTasks: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/tasks";
    request: never;
    response: PagedResponse_TaskSummaryResponse_;
  };
  listTokens: {
    method: "GET";
    path: "/api/v1/tokens";
    request: never;
    response: PagedResponse_TokenResponse_;
  };
  listWorkflows: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/workflows";
    request: never;
    response: PagedResponse_Union_WorkflowResponse__WorkflowSummaryResponse__;
  };
  listWorkspaceFiles: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/files";
    request: never;
    response: WorkspaceFileListResponse;
  };
  listWorkspacePermissions: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/permissions";
    request: never;
    response: PagedResponse_PermissionRuleResponse_;
  };
  listWorkspaces: {
    method: "GET";
    path: "/api/v1/workspaces";
    request: never;
    response: PagedResponse_WorkspaceResponse_;
  };
  logoutAuthSession: {
    method: "POST";
    path: "/api/v1/auth/logout";
    request: never;
    response: LogoutResponse;
  };
  patchClientPreferences: {
    method: "PATCH";
    path: "/api/v1/client-preferences/{namespace}";
    request: ClientPreferencesUpdate;
    response: ClientPreferencesResponse;
  };
  patchSystemRetrySettings: {
    method: "PATCH";
    path: "/api/v1/system/settings/retry";
    request: SystemRetrySettingsPatch;
    response: SystemRetrySettingsResponse;
  };
  patchSystemRuntimeSettings: {
    method: "PATCH";
    path: "/api/v1/system/settings/runtime";
    request: SystemRuntimeSettingsPatch;
    response: SystemRuntimeSettingsResponse;
  };
  previewAgentToolCommand: {
    method: "POST";
    path: "/api/v1/agent-tools/preview";
    request: CommandPreview;
    response: CommandPreviewResponse;
  };
  previewWorkflowCommand: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/workflows/preview";
    request: CommandPreview;
    response: CommandPreviewResponse;
  };
  probeAgentTool: {
    method: "POST";
    path: "/api/v1/agent-tools/probe";
    request: AgentProbe;
    response: AgentProbeResponse;
  };
  probeContainerProfile: {
    method: "POST";
    path: "/api/v1/container-profiles/probe";
    request: ContainerProfileProbe;
    response: ContainerProfileProbeResponse;
  };
  probeUnsavedWorkspaceAgent: {
    method: "POST";
    path: "/api/v1/workspaces/probe-agent";
    request: WorkspaceAgentProbe;
    response: AgentProbeResponse;
  };
  probeWorkspaceAgent: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/probe-agent";
    request: WorkspaceAgentProbe;
    response: AgentProbeResponse;
  };
  reorderPinnedKnowledge: {
    method: "PUT";
    path: "/api/v1/knowledge/pin-order";
    request: KnowledgePinOrderUpdate;
    response: ListResponse_KnowledgeSummaryResponse_;
  };
  reorderPresets: {
    method: "PUT";
    path: "/api/v1/agent-presets/order";
    request: PresetOrderUpdate;
    response: ListResponse_PresetResponse_;
  };
  reorderQueue: {
    method: "PUT";
    path: "/api/v1/workspaces/{workspace_name}/queues/{queue_number}/order";
    request: QueueOrderUpdate;
    response: ListResponse_JobSummaryResponse_;
  };
  reorderQueues: {
    method: "PUT";
    path: "/api/v1/workspaces/{workspace_name}/queues/order";
    request: QueueListOrderUpdate;
    response: ListResponse_QueueResponse_;
  };
  replaceClientPreferences: {
    method: "PUT";
    path: "/api/v1/client-preferences/{namespace}";
    request: ClientPreferencesUpdate;
    response: ClientPreferencesResponse;
  };
  replaceSystemRetrySettings: {
    method: "PUT";
    path: "/api/v1/system/settings/retry";
    request: SystemRetrySettingsPut;
    response: SystemRetrySettingsResponse;
  };
  replaceSystemRuntimeSettings: {
    method: "PUT";
    path: "/api/v1/system/settings/runtime";
    request: SystemRuntimeSettingsPut;
    response: SystemRuntimeSettingsResponse;
  };
  replaceWorkspaceAgentsMd: {
    method: "PUT";
    path: "/api/v1/workspaces/{workspace_name}/agents-md";
    request: WorkspaceAgentsMdUpdate;
    response: WorkspaceAgentsMdResponse;
  };
  replyChatRequest: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/chats/{number}/requests/{request_id}/reply";
    request: AgentRequestReply;
    response: AgentRequestResponse;
  };
  replyJobRequest: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/jobs/{number}/requests/{request_id}/reply";
    request: AgentRequestReply;
    response: AgentRequestResponse;
  };
  revokeToken: {
    method: "POST";
    path: "/api/v1/tokens/{name}/revoke";
    request: never;
    response: TokenResponse;
  };
  startQueue: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/queues/{queue_number}/start";
    request: never;
    response: QueueResponse;
  };
  streamChatAgentEvents: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/chats/{number}/agent-events";
    request: never;
    response: EventSource;
  };
  streamEvents: {
    method: "GET";
    path: "/api/v1/events";
    request: never;
    response: EventSource;
  };
  streamJobAgentEvents: {
    method: "GET";
    path: "/api/v1/workspaces/{workspace_name}/jobs/{number}/agent-events";
    request: never;
    response: EventSource;
  };
  updateAgentTool: {
    method: "PATCH";
    path: "/api/v1/agent-tools/{agent_tool_name}";
    request: AcpAgentToolDefinition | CommandAgentToolDefinition;
    response: AcpAgentToolResponse | CommandAgentToolResponse;
  };
  updateChat: {
    method: "PATCH";
    path: "/api/v1/workspaces/{workspace_name}/chats/{chat_number}";
    request: ChatUpdate;
    response: ChatResponse;
  };
  updateContainerProfile: {
    method: "PATCH";
    path: "/api/v1/container-profiles/{profile_name}";
    request: ContainerProfileUpdate;
    response: ContainerProfileResponse;
  };
  updateJob: {
    method: "PATCH";
    path: "/api/v1/workspaces/{workspace_name}/jobs/{job_number}";
    request: JobUpdate;
    response: JobResponse;
  };
  updateKnowledge: {
    method: "PATCH";
    path: "/api/v1/knowledge/{knowledge_id}";
    request: KnowledgeUpdate;
    response: KnowledgeResponse;
  };
  updatePreset: {
    method: "PATCH";
    path: "/api/v1/agent-presets/{preset_id}";
    request: PresetUpdate;
    response: PresetResponse;
  };
  updateQueue: {
    method: "PATCH";
    path: "/api/v1/workspaces/{workspace_name}/queues/{queue_number}";
    request: QueueUpdate;
    response: QueueResponse;
  };
  updateTask: {
    method: "PATCH";
    path: "/api/v1/workspaces/{workspace_name}/tasks/{task_number}";
    request: TaskUpdate;
    response: TaskResponse;
  };
  updateWorkflow: {
    method: "PATCH";
    path: "/api/v1/workspaces/{workspace_name}/workflows/{workflow_name}";
    request: WorkflowDefinition;
    response: WorkflowResponse;
  };
  updateWorkspace: {
    method: "PATCH";
    path: "/api/v1/workspaces/{workspace_name}";
    request: WorkspaceUpdate;
    response: WorkspaceResponse;
  };
  uploadWorkspaceFile: {
    method: "POST";
    path: "/api/v1/workspaces/{workspace_name}/files";
    request: never;
    response: WorkspaceFileResponse;
  };
}

export interface SseEventStreams {
  "/api/v1/events": {
    change: ChangeEventUpdate;
    hello: ChangeEventHello;
  };
  "/api/v1/workspaces/{workspace_name}/chats/{number}/agent-events": {
    "agent.cancelled": AgentEventTerminal;
    "agent.completed": AgentEventTerminal;
    "agent.failed": AgentEventTerminal;
    "agent.knowledge.created": AgentEventKnowledgeCreated;
    "agent.knowledge.updated": AgentEventKnowledgeUpdated;
    "agent.request.asked": AgentEventRequestAsked;
    "agent.request.settled": AgentEventRequestSettled;
    "agent.started": AgentEventStarted;
    "agent.status": AgentEventStatus;
    "agent.stderr.delta": AgentEventStderrDelta;
    "agent.task.created": AgentEventTaskCreated;
    "agent.task.updated": AgentEventTaskUpdated;
    "agent.text.delta": AgentEventTextDelta;
    "agent.text.snapshot": AgentEventTextSnapshot;
    "agent.tool.completed": AgentEventTool;
    "agent.tool.started": AgentEventTool;
    "agent.tool.updated": AgentEventTool;
    idle: AgentEventEmpty;
    reset: AgentEventEmpty;
  };
  "/api/v1/workspaces/{workspace_name}/jobs/{number}/agent-events": {
    "agent.cancelled": AgentEventTerminal;
    "agent.completed": AgentEventTerminal;
    "agent.failed": AgentEventTerminal;
    "agent.knowledge.created": AgentEventKnowledgeCreated;
    "agent.knowledge.updated": AgentEventKnowledgeUpdated;
    "agent.request.asked": AgentEventRequestAsked;
    "agent.request.settled": AgentEventRequestSettled;
    "agent.started": AgentEventStarted;
    "agent.status": AgentEventStatus;
    "agent.stderr.delta": AgentEventStderrDelta;
    "agent.task.created": AgentEventTaskCreated;
    "agent.task.updated": AgentEventTaskUpdated;
    "agent.text.delta": AgentEventTextDelta;
    "agent.text.snapshot": AgentEventTextSnapshot;
    "agent.tool.completed": AgentEventTool;
    "agent.tool.started": AgentEventTool;
    "agent.tool.updated": AgentEventTool;
    idle: AgentEventEmpty;
    reset: AgentEventEmpty;
  };
}
