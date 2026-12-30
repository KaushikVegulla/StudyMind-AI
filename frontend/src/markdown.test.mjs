import test from "node:test";
import assert from "node:assert/strict";
import { parseInline, parseMarkdown } from "./markdown.js";

test("bold headings lists code parse to tokens", () => {
  const blocks = parseMarkdown("## **1. Intro**\n\nML is **deep** and `code`.\n\n- one\n- two\n\n1. first\n2. second");
  assert.equal(blocks[0].type, "heading");
  assert.equal(blocks[0].children[0].type, "bold");
  assert.equal(blocks[1].children.find(t=>t.type==="code").value, "code");
  assert.deepEqual(blocks[2].items.length, 2);
  assert.equal(blocks[3].ordered, true);
});
test("raw HTML stays inert text tokens", () => {
  const tokens = parseInline('<script>alert(1)</script><img src=x onerror=alert(1)>');
  assert.ok(tokens.every(t=>t.type==="text"));
  assert.match(tokens.map(t=>t.value).join(""), /<script>/);
});
test("javascript links inert, https links survive", () => {
  assert.ok(parseInline("[x](javascript:alert(1))").every(t=>t.type!=="link"));
  const [link] = parseInline("[ok](https://example.com/a)");
  assert.equal(link.type, "link"); assert.equal(link.href, "https://example.com/a");
});
