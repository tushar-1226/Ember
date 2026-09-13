/**
 * The chat panel's markup.
 *
 * Built as a string rather than a framework because it's one list and one
 * textarea, and a bundled UI framework would be larger than the entire rest of
 * the extension.
 *
 * Colour comes entirely from VS Code's theme variables, so the panel matches
 * whatever theme the user has — including high contrast — without knowing
 * anything about it. The single exception is the amber used for live state,
 * which is Ember's and is the only colour the panel chooses for itself.
 */

/**
 * The panel's Markdown renderer, kept as source so a test can execute exactly
 * what ships. It runs in the webview, which has no module system, so it can't
 * simply be imported there.
 *
 * Everything is escaped before any markup is added. That order is the whole
 * safety property: this renders text from a model that may have just read a
 * hostile file, and a reply containing a script tag must arrive as characters.
 */
export const RENDERER = String.raw`
  function escapeHtml(text) {
    return text.replace(/[&<>"']/g, (c) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
    ));
  }

  function render(markdown) {
    const escaped = escapeHtml(markdown);
    const withBlocks = escaped.replace(/\`\`\`(\w*)\n?([\s\S]*?)(\`\`\`|$)/g,
      (_, lang, body) => "<pre><code>" + body.replace(/\n$/, "") + "</code></pre>");
    return withBlocks
      .replace(/\`([^\`\n]+)\`/g, "<code>$1</code>")
      .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\n/g, "<br>");
  }
`;

export function chatHtml(nonce: string, cspSource: string): string {
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src ${cspSource} 'unsafe-inline'; script-src 'nonce-${nonce}';">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<style>
  :root { --amber: #d9a066; }

  body {
    margin: 0;
    padding: 0;
    font-family: var(--vscode-font-family);
    font-size: var(--vscode-font-size);
    color: var(--vscode-foreground);
    background: var(--vscode-sideBar-background);
    display: flex;
    flex-direction: column;
    height: 100vh;
  }

  #log { flex: 1; overflow-y: auto; padding: 12px; }

  .turn { margin-bottom: 16px; }
  .turn.user { color: var(--vscode-descriptionForeground); }
  .turn.user::before { content: "› "; }

  .notice {
    color: var(--vscode-descriptionForeground);
    font-size: 0.92em;
    margin-bottom: 10px;
  }
  .notice.warn { color: var(--vscode-editorWarning-foreground); }

  .tool {
    font-family: var(--vscode-editor-font-family);
    font-size: 0.9em;
    color: var(--vscode-descriptionForeground);
    margin: 2px 0;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .tool .detail { opacity: 0.7; }

  .memory {
    border-left: 2px solid var(--vscode-panel-border);
    padding-left: 8px;
    margin: 8px 0;
    font-size: 0.9em;
    color: var(--vscode-descriptionForeground);
  }

  pre {
    background: var(--vscode-textCodeBlock-background);
    padding: 8px 10px;
    border-radius: 4px;
    overflow-x: auto;
    font-family: var(--vscode-editor-font-family);
    font-size: 0.92em;
  }
  code {
    background: var(--vscode-textCodeBlock-background);
    padding: 1px 4px;
    border-radius: 3px;
    font-family: var(--vscode-editor-font-family);
  }
  pre code { background: none; padding: 0; }

  #foot { border-top: 1px solid var(--vscode-panel-border); padding: 8px; }

  #status {
    font-size: 0.85em;
    color: var(--vscode-descriptionForeground);
    margin-bottom: 6px;
    display: flex;
    align-items: center;
    gap: 6px;
  }
  #dot { color: var(--vscode-descriptionForeground); }
  #dot.live { color: var(--amber); }

  textarea {
    width: 100%;
    box-sizing: border-box;
    resize: none;
    min-height: 54px;
    font-family: inherit;
    font-size: inherit;
    color: var(--vscode-input-foreground);
    background: var(--vscode-input-background);
    border: 1px solid var(--vscode-input-border, transparent);
    border-radius: 4px;
    padding: 6px 8px;
  }
  textarea:focus { outline: 1px solid var(--vscode-focusBorder); }

  #hint { font-size: 0.8em; color: var(--vscode-descriptionForeground); margin-top: 4px; }
</style>
</head>
<body>
  <div id="log" role="log" aria-live="polite"></div>
  <div id="foot">
    <div id="status"><span id="dot">·</span><span id="statusText">connecting…</span></div>
    <textarea id="input" rows="2" placeholder="Ask Ember…" aria-label="Message Ember"></textarea>
    <div id="hint">enter to send · shift-enter for a new line · esc to interrupt</div>
  </div>
<script nonce="${nonce}">
(function () {
  const vscode = acquireVsCodeApi();
  const log = document.getElementById("log");
  const input = document.getElementById("input");
  const dot = document.getElementById("dot");
  const statusText = document.getElementById("statusText");

  let streaming = null;
  let busy = false;

  const atBottom = () => log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  const scroll = (wasAtBottom) => { if (wasAtBottom) log.scrollTop = log.scrollHeight; };

  ${RENDERER}

  function add(className, html) {
    const wasAtBottom = atBottom();
    const element = document.createElement("div");
    element.className = className;
    element.innerHTML = html;
    log.appendChild(element);
    scroll(wasAtBottom);
    return element;
  }

  window.addEventListener("message", (event) => {
    const message = event.data;

    switch (message.type) {
      case "user":
        add("turn user", escapeHtml(message.text));
        break;

      case "stream": {
        const wasAtBottom = atBottom();
        if (!streaming) streaming = add("turn assistant", "");
        streaming.dataset.raw = (streaming.dataset.raw || "") + message.text;
        streaming.innerHTML = render(streaming.dataset.raw);
        scroll(wasAtBottom);
        break;
      }

      case "endTurn":
        streaming = null;
        break;

      case "tool":
        add("tool", escapeHtml(message.glyph + " " + message.label) +
          (message.detail ? " <span class='detail'>" + escapeHtml(message.detail) + "</span>" : ""));
        break;

      case "memory":
        add("memory", "drew on " + message.items.length + " memor" +
          (message.items.length === 1 ? "y" : "ies") + ":<br>" +
          message.items.map((m) => "· " + escapeHtml(m)).join("<br>"));
        break;

      case "notice":
        add("notice" + (message.tone === "warn" ? " warn" : ""), escapeHtml(message.text));
        break;

      case "status":
        busy = message.busy;
        dot.textContent = busy ? "●" : "·";
        dot.className = busy ? "live" : "";
        statusText.textContent = message.text;
        input.disabled = busy;
        break;

      case "clear":
        log.innerHTML = "";
        streaming = null;
        break;
    }
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      const text = input.value.trim();
      if (!text || busy) return;
      input.value = "";
      vscode.postMessage({ type: "send", text });
    } else if (event.key === "Escape") {
      vscode.postMessage({ type: "cancel" });
    }
  });

  vscode.postMessage({ type: "ready" });
}());
</script>
</body>
</html>`;
}
