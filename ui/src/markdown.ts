/**
 * Zero-innerHTML safe lightweight Markdown renderer built strictly with DOM nodes.
 * Supports fenced code blocks, GFM tables, horizontal rules, headings, blockquotes,
 * lists, nested inline bold/italic/strikethrough/single-or-multi-backtick code,
 * and safe http(s) links. All untrusted text goes through textContent only.
 */

export type LinkHandler = (url: string) => void;

const MAX_INLINE_DEPTH = 6;

function countRun(text: string, idx: number, ch: string): number {
  let end = idx;
  while (end < text.length && text[end] === ch) end += 1;
  return end - idx;
}

/**
 * Find closing backtick fence matching the exact length opened at `start`.
 * Returns { content, endIndex } or null if unclosed.
 */
function matchInlineCode(text: string, start: number): { content: string; endIndex: number } | null {
  const tickLen = countRun(text, start, "`");
  if (tickLen === 0) return null;
  let idx = start + tickLen;
  while (idx < text.length) {
    if (text[idx] === "`") {
      const runLen = countRun(text, idx, "`");
      if (runLen === tickLen) {
        let content = text.slice(start + tickLen, idx);
        if (content.length >= 2 && content.startsWith(" ") && content.endsWith(" ") && content.trim().length > 0) {
          content = content.slice(1, -1);
        }
        return { content, endIndex: idx + tickLen };
      }
      idx += runLen;
      continue;
    }
    idx += 1;
  }
  return null;
}

function findClosing(text: string, marker: string, start: number): number {
  let idx = start;
  while (idx < text.length) {
    if (text[idx] === "`") {
      const codeSpan = matchInlineCode(text, idx);
      if (codeSpan !== null) {
        idx = codeSpan.endIndex;
        continue;
      }
      // Unclosed backtick(s): treat as literal text so outer emphasis stays intact.
      idx += countRun(text, idx, "`");
      continue;
    }
    if (text[idx] === "\\" && idx + 1 < text.length) {
      idx += 2;
      continue;
    }
    if (text.startsWith(marker, idx)) {
      if (marker === "*" && text.startsWith("**", idx)) {
        const endBold = findClosing(text, "**", idx + 2);
        if (endBold !== -1) {
          idx = endBold + 2;
          continue;
        }
      }
      // Prefer the trailing ** in "***" so "**bold *italic***" closes italic before bold.
      if (marker === "**" && text[idx + 2] === "*") {
        let runEnd = idx + 2;
        while (runEnd < text.length && text[runEnd] === "*") runEnd += 1;
        return runEnd - 2;
      }
      return idx;
    }
    idx += 1;
  }
  return -1;
}

function appendInline(parent: HTMLElement, text: string, onLink?: LinkHandler, depth = 0): void {
  if (!text) return;
  if (depth >= MAX_INLINE_DEPTH) {
    parent.appendChild(document.createTextNode(text));
    return;
  }

  let buf = "";
  const flush = (): void => {
    if (buf) {
      parent.appendChild(document.createTextNode(buf));
      buf = "";
    }
  };

  let i = 0;
  while (i < text.length) {
    const ch = text[i];

    // Escaped pipe or punctuation
    if (ch === "\\" && i + 1 < text.length && "\\`*_{}[]()#+-.!~|".includes(text[i + 1])) {
      buf += text[i + 1];
      i += 2;
      continue;
    }

    // Inline code (supports single or multi-backtick spans; unclosed ticks fall through as literal text)
    if (ch === "`") {
      const codeSpan = matchInlineCode(text, i);
      if (codeSpan !== null) {
        flush();
        const code = document.createElement("code");
        code.textContent = codeSpan.content;
        parent.appendChild(code);
        i = codeSpan.endIndex;
        continue;
      }
      const runLen = countRun(text, i, "`");
      buf += text.slice(i, i + runLen);
      i += runLen;
      continue;
    }

    // Safe http(s) link: [label](https://...)
    if (ch === "[") {
      const closeBracket = findClosing(text, "]", i + 1);
      if (closeBracket > i + 1 && text[closeBracket + 1] === "(") {
        const closeParen = text.indexOf(")", closeBracket + 2);
        if (closeParen !== -1) {
          const href = text.slice(closeBracket + 2, closeParen).trim();
          if (/^https?:\/\/\S+$/i.test(href)) {
            flush();
            const label = text.slice(i + 1, closeBracket);
            const a = document.createElement("a");
            a.href = href;
            a.target = "_blank";
            a.rel = "noopener noreferrer";
            appendInline(a, label, onLink, depth + 1);
            if (onLink) {
              a.addEventListener("click", (ev) => {
                ev.preventDefault();
                onLink(href);
              });
            }
            parent.appendChild(a);
            i = closeParen + 1;
            continue;
          }
        }
      }
    }

    // Strikethrough: ~~text~~
    if (text.startsWith("~~", i)) {
      const end = findClosing(text, "~~", i + 2);
      if (end > i + 2 && text[i + 2] !== " " && text[end - 1] !== " ") {
        flush();
        const del = document.createElement("del");
        appendInline(del, text.slice(i + 2, end), onLink, depth + 1);
        parent.appendChild(del);
        i = end + 2;
        continue;
      }
    }

    // Bold: **text**
    if (text.startsWith("**", i)) {
      const end = findClosing(text, "**", i + 2);
      if (end > i + 2 && text[i + 2] !== " " && text[end - 1] !== " ") {
        flush();
        const strong = document.createElement("strong");
        appendInline(strong, text.slice(i + 2, end), onLink, depth + 1);
        parent.appendChild(strong);
        i = end + 2;
        continue;
      }
    }

    // Italic: *text* (not **)
    if (ch === "*" && !text.startsWith("**", i)) {
      const end = findClosing(text, "*", i + 1);
      if (end > i + 1 && text[i + 1] !== " " && text[end - 1] !== " " && !text.slice(i + 1, end).includes("\n")) {
        flush();
        const em = document.createElement("em");
        appendInline(em, text.slice(i + 1, end), onLink, depth + 1);
        parent.appendChild(em);
        i = end + 1;
        continue;
      }
    }

    buf += ch;
    i += 1;
  }

  flush();
}

function isHorizontalRule(line: string): boolean {
  return /^\s*(?:-\s*){3,}$|^\s*(?:\*\s*){3,}$|^\s*(?:_\s*){3,}$/.test(line);
}

function hasUnescapedTrailingPipe(s: string): boolean {
  if (!s.endsWith("|")) return false;
  let backslashes = 0;
  for (let idx = s.length - 2; idx >= 0 && s[idx] === "\\"; idx -= 1) {
    backslashes += 1;
  }
  return backslashes % 2 === 0;
}

export function splitTableRow(line: string): string[] {
  let trimmed = line.trim();
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (hasUnescapedTrailingPipe(trimmed)) trimmed = trimmed.slice(0, -1);

  const cells: string[] = [];
  let cur = "";
  let i = 0;
  while (i < trimmed.length) {
    const ch = trimmed[i];

    // Respect multi-backtick code spans inside table cells verbatim.
    if (ch === "`") {
      const codeSpan = matchInlineCode(trimmed, i);
      if (codeSpan !== null) {
        cur += trimmed.slice(i, codeSpan.endIndex);
        i = codeSpan.endIndex;
        continue;
      }
      const runLen = countRun(trimmed, i, "`");
      cur += trimmed.slice(i, i + runLen);
      i += runLen;
      continue;
    }

    // Properly handle \\| (escaped backslash + delimiter) vs \| (escaped literal pipe).
    if (ch === "\\") {
      const bsCount = countRun(trimmed, i, "\\");
      if (trimmed[i + bsCount] === "|") {
        cur += "\\".repeat(Math.floor(bsCount / 2));
        if (bsCount % 2 === 1) {
          cur += "|";
          i += bsCount + 1;
          continue;
        }
        cells.push(cur.trim());
        cur = "";
        i += bsCount + 1;
        continue;
      }
      cur += trimmed.slice(i, i + bsCount);
      i += bsCount;
      continue;
    }

    if (ch === "|") {
      cells.push(cur.trim());
      cur = "";
      i += 1;
      continue;
    }

    cur += ch;
    i += 1;
  }
  cells.push(cur.trim());
  return cells;
}

function parseTableAlignments(line: string): Array<"left" | "center" | "right" | ""> | null {
  const trimmed = line.trim();
  if (!trimmed.includes("|") && !trimmed.includes("-")) return null;
  const parts = splitTableRow(trimmed);
  if (parts.length === 0) return null;
  const aligns: Array<"left" | "center" | "right" | ""> = [];
  for (const part of parts) {
    if (!/^:?-{3,}:?$/.test(part)) return null;
    const left = part.startsWith(":");
    const right = part.endsWith(":");
    if (left && right) aligns.push("center");
    else if (right) aligns.push("right");
    else if (left) aligns.push("left");
    else aligns.push("");
  }
  return aligns;
}

function isTableStart(lines: string[], idx: number): boolean {
  if (idx + 1 >= lines.length) return false;
  const headerLine = lines[idx];
  const sepLine = lines[idx + 1];
  if (!headerLine.includes("|")) return false;
  const aligns = parseTableAlignments(sepLine);
  if (!aligns) return false;
  const headers = splitTableRow(headerLine);
  return headers.length === aligns.length && headers.length >= 1;
}

export function renderSafeMarkdown(markdown: string, onLink?: LinkHandler): DocumentFragment {
  const frag = document.createDocumentFragment();
  const lines = (markdown || "").replace(/\r\n/g, "\n").split("\n");

  let i = 0;
  while (i < lines.length) {
    const line = lines[i];

    // Blank line
    if (!line.trim()) {
      i += 1;
      continue;
    }

    // Fenced code block
    if (line.trimStart().startsWith("```")) {
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trimStart().startsWith("```")) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      code.textContent = codeLines.join("\n");
      pre.appendChild(code);
      frag.appendChild(pre);
      continue;
    }

    // Horizontal rule
    if (isHorizontalRule(line)) {
      frag.appendChild(document.createElement("hr"));
      i += 1;
      continue;
    }

    // GFM Table
    if (isTableStart(lines, i)) {
      const headers = splitTableRow(lines[i]);
      const aligns = parseTableAlignments(lines[i + 1])!;
      i += 2;

      const wrap = document.createElement("div");
      wrap.className = "table-wrap";
      const table = document.createElement("table");

      const thead = document.createElement("thead");
      const headTr = document.createElement("tr");
      headers.forEach((cellText, colIdx) => {
        const th = document.createElement("th");
        const align = aligns[colIdx];
        if (align) th.style.textAlign = align;
        appendInline(th, cellText, onLink);
        headTr.appendChild(th);
      });
      thead.appendChild(headTr);
      table.appendChild(thead);

      const tbody = document.createElement("tbody");
      while (
        i < lines.length &&
        lines[i].trim() !== "" &&
        lines[i].includes("|") &&
        !lines[i].trimStart().startsWith("```")
      ) {
        const rowCells = splitTableRow(lines[i]);
        const tr = document.createElement("tr");
        for (let colIdx = 0; colIdx < headers.length; colIdx += 1) {
          const td = document.createElement("td");
          const align = aligns[colIdx];
          if (align) td.style.textAlign = align;
          appendInline(td, rowCells[colIdx] ?? "", onLink);
          tr.appendChild(td);
        }
        tbody.appendChild(tr);
        i += 1;
      }
      if (tbody.childNodes.length > 0) {
        table.appendChild(tbody);
      }
      wrap.appendChild(table);
      frag.appendChild(wrap);
      continue;
    }

    // Headings
    const headingMatch = /^(#{1,4})\s+(.+)$/.exec(line.trim());
    if (headingMatch) {
      const level = headingMatch[1].length;
      const h = document.createElement(`h${level}`);
      appendInline(h, headingMatch[2], onLink);
      frag.appendChild(h);
      i += 1;
      continue;
    }

    // Blockquote
    if (line.trimStart().startsWith(">")) {
      const bq = document.createElement("blockquote");
      const qLines: string[] = [];
      while (i < lines.length && lines[i].trimStart().startsWith(">")) {
        qLines.push(lines[i].trimStart().replace(/^>\s?/, ""));
        i += 1;
      }
      const p = document.createElement("p");
      appendInline(p, qLines.join(" "), onLink);
      bq.appendChild(p);
      frag.appendChild(bq);
      continue;
    }

    // Unordered list
    if (/^\s*[-*•]\s+/.test(line)) {
      const ul = document.createElement("ul");
      while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i]) && !isHorizontalRule(lines[i])) {
        const li = document.createElement("li");
        appendInline(li, lines[i].replace(/^\s*[-*•]\s+/, ""), onLink);
        ul.appendChild(li);
        i += 1;
      }
      frag.appendChild(ul);
      continue;
    }

    // Ordered list
    if (/^\s*\d+\.\s+/.test(line)) {
      const ol = document.createElement("ol");
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        const li = document.createElement("li");
        appendInline(li, lines[i].replace(/^\s*\d+\.\s+/, ""), onLink);
        ol.appendChild(li);
        i += 1;
      }
      frag.appendChild(ol);
      continue;
    }

    // Paragraph (collect consecutive plain lines)
    const paraLines: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() !== "" &&
      !lines[i].trimStart().startsWith("```") &&
      !isHorizontalRule(lines[i]) &&
      !isTableStart(lines, i) &&
      !/^#{1,4}\s+/.test(lines[i].trim()) &&
      !lines[i].trimStart().startsWith(">") &&
      !/^\s*[-*•]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i])
    ) {
      paraLines.push(lines[i]);
      i += 1;
    }
    const p = document.createElement("p");
    paraLines.forEach((pl, idx) => {
      if (idx > 0) p.appendChild(document.createElement("br"));
      appendInline(p, pl, onLink);
    });
    frag.appendChild(p);
  }

  return frag;
}
