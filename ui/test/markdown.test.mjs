import assert from "node:assert/strict";
import { build } from "esbuild";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const entry = resolve(here, "..", "src", "markdown.ts");

const res = await build({
  entryPoints: [entry],
  bundle: true,
  format: "esm",
  write: false,
});

class FakeNode {
  constructor(tag, text = "") {
    this.tag = tag;
    this.text = text;
    this.children = [];
    this.style = {};
    this.className = "";
    this.href = "";
  }
  appendChild(child) {
    this.children.push(child);
    return child;
  }
  set textContent(v) {
    this.text = String(v);
    this.children = [];
  }
  get textContent() {
    return this.text + this.children.map((c) => c.textContent).join("");
  }
  get childNodes() {
    return this.children;
  }
  addEventListener() {}
  toHTML() {
    if (this.tag === "#text") return this.text;
    if (this.tag === "#frag") return this.children.map((c) => c.toHTML()).join("");
    const cls = this.className ? ` class="${this.className}"` : "";
    const align = this.style.textAlign ? ` align="${this.style.textAlign}"` : "";
    const href = this.href ? ` href="${this.href}"` : "";
    return `<${this.tag}${cls}${align}${href}>${this.text}${this.children.map((c) => c.toHTML()).join("")}</${this.tag}>`;
  }
}

globalThis.document = {
  createDocumentFragment: () => new FakeNode("#frag"),
  createElement: (t) => new FakeNode(t),
  createTextNode: (t) => new FakeNode("#text", t),
};

const mod = await import("data:text/javascript;base64," + Buffer.from(res.outputFiles[0].text).toString("base64"));

// 1. Nested inline formatting, strikethrough, hr, GFM table, escaped pipe, XSS protection
const md1 = [
  "**bold with `code` and *italic***",
  "~~old `val`~~",
  "---",
  "| Scheme | Score | Note |",
  "| :--- | :---: | ---: |",
  "| `WAL` | **9** | a \\| b |",
  "[**doc**](https://example.com) [evil](javascript:alert(1)) <script>x</script>",
  "**bold** and `x * y` and *em*",
].join("\n");

const out1 = mod.renderSafeMarkdown(md1).toHTML();
assert.ok(out1.includes("<strong>bold with <code>code</code> and <em>italic</em></strong>"), out1);
assert.ok(out1.includes("<del>old <code>val</code></del>"), out1);
assert.ok(out1.includes("<hr></hr>"), out1);
assert.ok(out1.includes('<th align="left">Scheme</th><th align="center">Score</th><th align="right">Note</th>'), out1);
assert.ok(out1.includes('<td align="right">a | b</td>'), out1);
assert.ok(out1.includes('<a href="https://example.com"><strong>doc</strong></a>'), out1);
assert.ok(!out1.includes('<a href="javascript:'), out1);
assert.ok(out1.includes("<code>x * y</code>") && out1.includes("<em>em</em>"), out1);

// 2. V1.4 edge cases: unclosed single backtick inside bold, double-backtick inline code, and \\| in tables
const out2 = mod.renderSafeMarkdown("**keep `bold** intact").toHTML();
assert.ok(out2.includes("<strong>keep `bold</strong> intact"), out2);

const out3 = mod.renderSafeMarkdown("``a ` b``").toHTML();
assert.ok(out3.includes("<code>a ` b</code>"), out3);

const rowEscaped = mod.splitTableRow("| a\\\\|b | ``x|y`` |");
assert.deepEqual(rowEscaped, ["a\\", "b", "``x|y``"]);

console.log("markdown.test.mjs: all assertions passed");
