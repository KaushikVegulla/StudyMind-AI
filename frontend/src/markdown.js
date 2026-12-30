// Tiny safe markdown parser: model text -> token tree -> React
// nodes (components/MarkdownText.jsx). Raw HTML is never
// interpreted — it stays literal text tokens, which React
// escapes. Links only survive with http(s) hrefs; anything else
// (javascript:, data:, …) renders as plain text.

const SAFE_HREF = /^https?:\/\/[^\s)]+$/i;

export function parseInline(text) {
  const tokens = [];
  let rest = String(text ?? "");
  const pushText = (value) => {
    if (!value) return;
    const last = tokens[tokens.length - 1];
    if (last?.type === "text") last.value += value;
    else tokens.push({ type: "text", value });
  };
  while (rest) {
    const match = rest.match(
      /\*\*([^*]+)\*\*|\*([^*\n]+)\*|`([^`\n]+)`|\[([^\]\n]+)\]\(([^)\s]+)\)/);
    if (!match) { pushText(rest); break; }
    pushText(rest.slice(0, match.index));
    const [whole, bold, italic, code, linkText, href] = match;
    if (bold !== undefined) tokens.push({ type: "bold", children: parseInline(bold) });
    else if (italic !== undefined) tokens.push({ type: "italic", children: parseInline(italic) });
    else if (code !== undefined) tokens.push({ type: "code", value: code });
    else if (SAFE_HREF.test(href)) {
      tokens.push({ type: "link", href, children: parseInline(linkText) });
    } else pushText(linkText);
    rest = rest.slice(match.index + whole.length);
  }
  return tokens;
}

export function parseMarkdown(text) {
  const blocks = [];
  const lines = String(text ?? "").replace(/\r\n?/g, "\n").split("\n");
  let paragraph = [];
  let list = null;
  const flushParagraph = () => {
    if (paragraph.length) {
      blocks.push({ type: "paragraph", children: parseInline(paragraph.join(" ")) });
      paragraph = [];
    }
  };
  const flushList = () => {
    if (list) { blocks.push(list); list = null; }
  };
  for (const line of lines) {
    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    const bullet = line.match(/^\s*[-*•]\s+(.*)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (!line.trim()) { flushParagraph(); flushList(); continue; }
    if (heading) {
      flushParagraph(); flushList();
      blocks.push({
        type: "heading",
        level: Math.min(6, heading[1].length + 2), // page already has h1/h2
        children: parseInline(heading[2].trim()),
      });
      continue;
    }
    if (bullet || numbered) {
      flushParagraph();
      const ordered = Boolean(numbered);
      if (!list || list.ordered !== ordered) {
        flushList();
        list = { type: "list", ordered, items: [] };
      }
      list.items.push(parseInline((bullet || numbered)[1].trim()));
      continue;
    }
    flushList();
    paragraph.push(line.trim());
  }
  flushParagraph(); flushList();
  return blocks;
}
