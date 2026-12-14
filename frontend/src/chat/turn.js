import { ApiError, getToken } from "../api.js";

// One assistant turn. The server answers with one JSON event per line (docs/chat.md); each event is
// passed to onEvent as it arrives, so the text can stream in.
// An anonymous visitor's server-issued session id (an `anon_session` event) is kept for the tab
// and sent back, so the server can count their messages (docs/chat.md, plan D41).
const ANON_KEY = "clinic.anonymous_session";

export async function sendTurn(message, branchId, onEvent) {
  const token = getToken();
  const anon = token ? null : sessionStorage.getItem(ANON_KEY);
  const response = await fetch("/assistant/turn", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(anon ? { "X-Anonymous-Session": anon } : {}),
    },
    body: JSON.stringify({ message, branch_id: branchId }),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new ApiError(response.status, data.detail);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  const flush = (line) => {
    if (!line.trim()) return;
    const event = JSON.parse(line);
    if (event.type === "anon_session") sessionStorage.setItem(ANON_KEY, event.token);
    else onEvent(event);
  };
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop();
    lines.forEach(flush);
  }
  flush(buffer + decoder.decode());
}
