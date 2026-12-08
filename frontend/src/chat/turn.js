import { ApiError, getToken } from "../api.js";

// One assistant turn. The server answers with one JSON event per line (docs/chat.md); each event is
// passed to onEvent as it arrives, so the text can stream in.
export async function sendTurn(message, branchId, onEvent) {
  const token = getToken();
  const response = await fetch("/assistant/turn", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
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
    if (line.trim()) onEvent(JSON.parse(line));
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
