/**
 * The extension's presentation logic, tested without an extension host.
 *
 * The webview renderer gets the most attention here because it is the one place
 * in the extension where text from a model becomes markup, and that model may
 * have just read a file someone else wrote.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { describeTool, summarize } from "../src/format.ts";
import { chatHtml, RENDERER } from "../src/webview.ts";

// Execute exactly the source that ships in the panel.
const { render, escapeHtml } = new Function(
  `${RENDERER}; return { render, escapeHtml };`,
)() as { render(s: string): string; escapeHtml(s: string): string };

describe("tool descriptions", () => {
  test("say what is happening, not which function is being called", () => {
    assert.equal(describeTool("read_file", { path: "src/app.ts" }), "read src/app.ts");
    assert.equal(describeTool("edit_file", { path: "a.ts" }), "edit a.ts");
    assert.equal(describeTool("run_command", { command: "npm test" }), "npm test");
    assert.equal(describeTool("list_dir", {}), "list .");
  });

  test("an unrecognized tool falls back to its name rather than blank", () => {
    assert.equal(describeTool("something_new", {}), "something_new");
  });
});

describe("tool results", () => {
  test("success, failure and refusal are told apart", () => {
    assert.equal(summarize({ output: "exit 0\nfine" }).glyph, "✓");
    assert.equal(summarize({ output: "exit 1\nboom" }).glyph, "✗");
    assert.equal(summarize({ output: "Error: file not found." }).glyph, "✗");
    // A decline is the gate working, not a failure.
    assert.equal(summarize({ error: "the user declined this." }).glyph, "–");
  });

  test("a refusal keeps its explanation", () => {
    assert.match(summarize({ error: "refused — fork bomb" }).detail, /fork bomb/);
  });
});

describe("the panel's renderer", () => {
  test("markup in a reply arrives as characters, not markup", () => {
    // The reply may be quoting a file the model just read. If that file
    // contains a script tag, the panel must show it, not run it.
    const rendered = render('<script>alert("xss")</script>');
    assert.ok(!rendered.includes("<script>"), rendered);
    assert.match(rendered, /&lt;script&gt;/);
  });

  test("an attribute break-out is escaped too", () => {
    const rendered = render(`<img src=x onerror="alert(1)">`);
    assert.ok(!rendered.includes("<img"), rendered);
    assert.match(rendered, /&quot;|&#39;/);
  });

  test("a code fence becomes a block, with its contents still inert", () => {
    const rendered = render("```js\n<b>not bold</b>\n```");
    assert.match(rendered, /<pre><code>/);
    assert.match(rendered, /&lt;b&gt;not bold/);
  });

  test("an unterminated fence still renders while streaming", () => {
    // Half a code block arrives on nearly every turn.
    assert.match(render("```py\nprint(1)"), /<pre><code>print\(1\)/);
  });

  test("inline code and bold work on ordinary prose", () => {
    assert.match(render("run `npm test` and **stop**"), /<code>npm test<\/code>/);
    assert.match(render("run `npm test` and **stop**"), /<strong>stop<\/strong>/);
  });

  test("newlines become line breaks", () => {
    assert.match(render("one\ntwo"), /one<br>two/);
  });

  test("escaping covers every character that can break out", () => {
    assert.equal(escapeHtml(`<>&"'`), "&lt;&gt;&amp;&quot;&#39;");
  });
});

describe("the panel's content security policy", () => {
  const html = chatHtml("TESTNONCE", "vscode-resource://test");

  test("only the nonced script may run", () => {
    assert.match(html, /script-src 'nonce-TESTNONCE'/);
    assert.match(html, /<script nonce="TESTNONCE">/);
  });

  test("nothing may be loaded from anywhere by default", () => {
    // No remote scripts, no beacons, no images phoning home from a reply.
    assert.match(html, /default-src 'none'/);
  });

  test("no inline event handlers, which the CSP could not stop", () => {
    assert.ok(!/\son\w+=/.test(html.replace(/addEventListener/g, "")), "found an inline handler");
  });
});
