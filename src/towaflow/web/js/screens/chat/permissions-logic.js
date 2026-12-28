// Pure formatting and state-partitioning helpers for Agent permission/question cards (no DOM dependencies).

export const OPEN_STATES = ["pending", "delivering", "delivery_failed"];
export const COMMAND_KEYS = ["command", "CommandLine", "cmd"];
export const MAX_VALUE = 200;
export const MAX_MAIN = 2000;
export const SKIPPED_ANSWER = "Skipped";

export function shortValue(value) {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > MAX_VALUE ? text.slice(0, MAX_VALUE) + "…" : text;
}

const nonEmptyText = (value) => (typeof value === "string" && value.trim() ? value : null);
const capMain = (value) => (value.length > MAX_MAIN ? value.slice(0, MAX_MAIN) + "…" : value);

export function mainOf(p) {
  const input = p.metadata?.input;
  if (input && typeof input === "object") {
    for (const key of COMMAND_KEYS) {
      if (nonEmptyText(input[key])) return { text: capMain(input[key]), fromPatterns: false };
    }
  }
  if (p.patterns?.length) return { text: capMain(p.patterns.join("\n")), fromPatterns: true };
  return { text: capMain(nonEmptyText(p.metadata?.title) || p.permission), fromPatterns: false };
}

export function noteLinesOf(p, main = mainOf(p)) {
  const lines = [];
  const said = nonEmptyText(p.metadata?.details);
  if (said) lines.push(shortValue(said));
  if (!main.fromPatterns && p.patterns?.length) {
    const targets = p.patterns.map(shortValue).join(", ");
    if (targets !== main.text && targets !== p.metadata?.title) lines.push(`Targets: ${targets}`);
  }
  return lines;
}

export function splitRequests(requests, cutoff = null) {
  const open = requests.filter((r) => OPEN_STATES.includes(r.state)).sort((a, b) => a.id - b.id);
  const done = requests.filter((r) => r.kind === "question" && !OPEN_STATES.includes(r.state) && cutoff !== null && r.created_at > cutoff);
  return { open, done };
}
