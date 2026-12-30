import { parseInline, parseMarkdown } from "../markdown";

// Renders the safe token tree from markdown.js as React nodes.
// No dangerouslySetInnerHTML anywhere: every model string is a
// React text node, so markup in model output is inert.
function Inline({ tokens }) {
  return tokens.map((token, i) => {
    switch (token.type) {
      case "bold": return <strong key={i}><Inline tokens={token.children} /></strong>;
      case "italic": return <em key={i}><Inline tokens={token.children} /></em>;
      case "code": return <code key={i}>{token.value}</code>;
      case "link":
        return (
          <a key={i} href={token.href} target="_blank" rel="noopener noreferrer">
            <Inline tokens={token.children} />
          </a>
        );
      default: return <span key={i}>{token.value}</span>;
    }
  });
}

export function MarkdownInline({ text }) {
  return <Inline tokens={parseInline(text)} />;
}

export default function MarkdownText({ text, className = "gen-text" }) {
  return parseMarkdown(text).map((block, i) => {
    if (block.type === "heading") {
      const Tag = `h${block.level}`;
      return <Tag key={i} className="gen-heading"><Inline tokens={block.children} /></Tag>;
    }
    if (block.type === "list") {
      const Tag = block.ordered ? "ol" : "ul";
      return (
        <Tag key={i} className="gen-list">
          {block.items.map((item, j) => <li key={j}><Inline tokens={item} /></li>)}
        </Tag>
      );
    }
    return <p key={i} className={className}><Inline tokens={block.children} /></p>;
  });
}
