// Pure formatting helpers for tool call Request / Response display (no DOM dependencies).

function tryParseJsonObject(text) {
  if (typeof text !== "string") return null;
  const trimmed = text.trim();
  if (!trimmed.startsWith("{") || !trimmed.endsWith("}")) return null;
  try {
    const parsed = JSON.parse(trimmed);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
  } catch (_) {
    return null;
  }
}

export function formatToolRequest(text) {
  const obj = tryParseJsonObject(text);
  if (!obj) return text;
  for (const key of ["command", "cmd"]) {
    if (typeof obj[key] === "string" && obj[key].trim()) return obj[key];
  }
  const entries = Object.entries(obj).filter(([, v]) => v !== undefined && v !== null && v !== "");
  if (entries.length === 1 && typeof entries[0][1] === "string") return entries[0][1];
  if (entries.length > 0 && entries.length <= 6 && entries.every(([, v]) => typeof v !== "object")) {
    return entries.map(([k, v]) => `${k}: ${v}`).join("\n");
  }
  return text;
}

export function formatToolResponse(text) {
  const obj = tryParseJsonObject(text);
  if (!obj) return text;
  const parts = [];
  let primary = "";
  for (const key of ["stdout", "output", "text", "content", "result", "message"]) {
    if (typeof obj[key] === "string" && obj[key]) {
      primary = obj[key];
      parts.push(primary);
      break;
    }
  }
  for (const key of ["stderr", "error"]) {
    if (typeof obj[key] === "string" && obj[key] && obj[key] !== primary) {
      parts.push(parts.length ? `[${key}]\n${obj[key]}` : obj[key]);
    }
  }
  const exitCode = typeof obj.exitCode === "number" ? obj.exitCode : typeof obj.exit_code === "number" ? obj.exit_code : null;
  if (exitCode !== null && exitCode !== 0 && parts.length) {
    parts.push(`exit code: ${exitCode}`);
  }
  return parts.length ? parts.join("\n\n") : text;
}
