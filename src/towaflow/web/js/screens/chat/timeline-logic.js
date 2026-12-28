// Pure message classification, ordering, and tool-call extraction helpers for conversation timelines.

// A tool message's call: { call_id, tool, title, status, input?, output? }. Anything unreadable is a call without details.
export function toolOf(message) {
  if (message.payload && typeof message.payload === "object") return { tool: "tool", status: "ended", ...message.payload };
  try { return { tool: "tool", status: "ended", ...JSON.parse(message.content || message.text || "{}") }; } catch (_) { return { tool: "tool", status: "ended" }; }
}

export const isTool = (message) => message.kind === "tool_call" || message.role === "tool";
export const isRequestEvent = (message) => message.kind === "request_event";
export const isInstruction = (message) => message.kind === "instruction";
export const isAutoFollowup = (message) => message.kind === "auto_followup";
export const isUserText = (message) => message.role === "user" && !isInstruction(message) && !isAutoFollowup(message) && !isTool(message) && !isRequestEvent(message);
export const isAgentText = (message) => (message.role === "assistant" || message.role === "agent") && !isTool(message);

// The last message somebody said (the person or the Agent), not a tool call or request settlement notice.
export const lastSaid = (messages) => [...messages].reverse().find((m) => !isTool(m) && !isRequestEvent(m));

export const rankOf = (m) => (
  m.kind === "instruction" ? -1
    : m.kind === "auto_followup" ? 2
      : m.role === "user" ? 0
        : m.role === "tool" ? 1
          : 2
);

export const compareItems = (a, b) => (
  a.at < b.at ? -1
    : a.at > b.at ? 1
      : a.rank - b.rank || (a.id ?? 0) - (b.id ?? 0)
);

export const callSignature = (call) => `${call.status || ""}|${call.tool || ""}|${call.title || ""}|${call.input || ""}|${call.output || ""}`;
