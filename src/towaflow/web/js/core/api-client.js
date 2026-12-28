import { api, apiItems } from "./api.js";
import { inWorkspace, listPath, taskPath } from "./state-logic.js";

/**
 * Typed domain API helpers backed by OpenAPI-generated definitions (`docs/generated/api-v1.d.ts`).
 * Keeps zero-build Vanilla ES Modules while enabling `tsc -p jsconfig.json --noEmit` to catch
 * request/response schema drift at compile time.
 *
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").TaskCreate} TaskCreate
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").TaskUpdate} TaskUpdate
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").TaskResponse} TaskResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").TaskSummaryResponse} TaskSummaryResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").ChatCreate} ChatCreate
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").ChatUpdate} ChatUpdate
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").ChatResponse} ChatResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").ChatMessageCreate} ChatMessageCreate
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").MessageItem} MessageItem
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").QueueResponse} QueueResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").JobResponse} JobResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").KnowledgeCreate} KnowledgeCreate
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").KnowledgeUpdate} KnowledgeUpdate
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").KnowledgeResponse} KnowledgeResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").PresetResponse} PresetResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").AgentToolSummaryResponse} AgentToolSummaryResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").ContainerProfileResponse} ContainerProfileResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").ContainerProfileSummaryResponse} ContainerProfileSummaryResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").WorkflowSummaryResponse} WorkflowSummaryResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").WorkflowResponse} WorkflowResponse
 */

// ---------------------------------------------------------------- Tasks

/**
 * @param {string} workspace
 * @param {number | string} number
 * @returns {Promise<TaskResponse>}
 */
export const getTask = (workspace, number) => api("GET", inWorkspace(workspace, "tasks", number));

/**
 * @param {{ workspace_name: string, number: number | string }} task
 * @returns {Promise<TaskResponse>}
 */
export const getTaskByRef = (task) => api("GET", taskPath(task));

/**
 * @param {string} workspace
 * @param {TaskCreate} body
 * @returns {Promise<TaskResponse>}
 */
export const createTask = (workspace, body) => api("POST", listPath(workspace, "tasks"), body);

/**
 * @param {{ workspace_name: string, number: number | string }} task
 * @param {TaskUpdate} body
 * @returns {Promise<TaskResponse>}
 */
export const updateTask = (task, body) => api("PATCH", taskPath(task), body);

// ---------------------------------------------------------------- Chats

/**
 * @param {string} workspace
 * @param {number | string} number
 * @returns {Promise<ChatResponse>}
 */
export const getChat = (workspace, number) => api("GET", inWorkspace(workspace, "chats", number));

/**
 * @param {string} workspace
 * @param {ChatCreate} body
 * @returns {Promise<ChatResponse>}
 */
export const createChat = (workspace, body) => api("POST", listPath(workspace, "chats"), body);

/**
 * @param {string} workspace
 * @param {number | string} number
 * @param {ChatUpdate} body
 * @returns {Promise<ChatResponse>}
 */
export const updateChat = (workspace, number, body) => api("PATCH", inWorkspace(workspace, "chats", number), body);

/**
 * @param {string} workspace
 * @param {number | string} number
 * @returns {Promise<void>}
 */
export const deleteChat = (workspace, number) => api("DELETE", inWorkspace(workspace, "chats", number));

/**
 * @param {string} workspace
 * @param {number | string} number
 * @param {ChatMessageCreate} body
 * @returns {Promise<MessageItem>}
 */
export const postChatMessage = (workspace, number, body) =>
  api("POST", inWorkspace(workspace, "chats", number, "/messages"), body);

/**
 * @param {string} workspace
 * @param {number | string} number
 * @returns {Promise<ChatResponse>}
 */
export const cancelChat = (workspace, number) =>
  api("POST", inWorkspace(workspace, "chats", number, "/cancel"));

// ---------------------------------------------------------------- Queues & Jobs

/**
 * @param {string} workspace
 * @param {number | string} number
 * @returns {Promise<QueueResponse>}
 */
export const getQueue = (workspace, number) => api("GET", inWorkspace(workspace, "queues", number));

/**
 * @param {string} workspace
 * @param {number | string} number
 * @returns {Promise<JobResponse>}
 */
export const getJob = (workspace, number) => api("GET", inWorkspace(workspace, "jobs", number));

/**
 * @param {string} workspace
 * @param {number | string} number
 * @param {ChatMessageCreate} body
 * @returns {Promise<MessageItem>}
 */
export const postJobMessage = (workspace, number, body) =>
  api("POST", inWorkspace(workspace, "jobs", number, "/messages"), body);

/**
 * @param {string} workspace
 * @param {number | string} number
 * @returns {Promise<JobResponse>}
 */
export const cancelJob = (workspace, number) =>
  api("POST", inWorkspace(workspace, "jobs", number, "/cancel"));

// ---------------------------------------------------------------- Knowledge

/**
 * @param {number | string} id
 * @returns {Promise<KnowledgeResponse>}
 */
export const getKnowledge = (id) => api("GET", `/knowledge/${id}`);

/**
 * @param {KnowledgeCreate} body
 * @returns {Promise<KnowledgeResponse>}
 */
export const createKnowledge = (body) => api("POST", "/knowledge", body);

/**
 * @param {number | string} id
 * @param {KnowledgeUpdate} body
 * @returns {Promise<KnowledgeResponse>}
 */
export const updateKnowledge = (id, body) => api("PATCH", `/knowledge/${id}`, body);

/**
 * @param {number | string} id
 * @returns {Promise<KnowledgeResponse>}
 */
export const duplicateKnowledge = (id) => api("POST", `/knowledge/${id}/duplicate`);

/**
 * @param {number | string} id
 * @returns {Promise<void>}
 */
export const deleteKnowledge = (id) => api("DELETE", `/knowledge/${id}`);

// ---------------------------------------------------------------- Definitions

/**
 * @returns {Promise<PresetResponse[]>}
 */
export async function listPresets() {
  const res = await api("GET", "/agent-presets");
  return res?.items || [];
}

/**
 * @returns {Promise<AgentToolSummaryResponse[]>}
 */
export const listAgentTools = () => apiItems("/agent-tools");

/**
 * @returns {Promise<Array<ContainerProfileResponse | ContainerProfileSummaryResponse>>}
 */
export const listContainerProfiles = () => apiItems("/container-profiles");

/**
 * @param {string} workspace
 * @returns {Promise<Array<WorkflowResponse | WorkflowSummaryResponse>>}
 */
export const listWorkflows = (workspace) => apiItems(listPath(workspace, "workflows"));
