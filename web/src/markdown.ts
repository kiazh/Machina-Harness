// Small, DOM-safe markdown renderer for assistant messages.
// Builds real nodes (textContent only for user/model text), supports fenced
// code with copy buttons, headings, lists, blockquotes, and inline emphasis /
// links (http/https only). Raw HTML is always shown as literal text.

const INLINE =
  /`(?<code>[^`\n]+)`|\*\*(?<bold>[^*\n]+)\*\*|__(?<bold2>[^_\n]+)__|(?<![\w])\*(?<em>[^*\n]+)\*(?![\w])|(?<![\w])_(?<em2>[^_\n]+)_(?![\w])|\[(?<label>[^\]\n]+)\]\((?<href>https?:\/\/[^\s)]+)\)/g;

function copyText(button: HTMLButtonElement, text: string): void {
  const finish = (ok: boolean) => {
    button.textContent = ok ? "Copied" : "Copy failed";
    button.dataset.copied = ok ? "true" : "false";
    window.setTimeout(() => {
      button.textContent = "Copy";
      delete button.dataset.copied;
    }, 1600);
  };
  const clipboard = typeof navigator !== "undefined" ? navigator.clipboard : undefined;
  if (clipboard && typeof clipboard.writeText === "function") {
    clipboard.writeText(text).then(() => finish(true)).catch(() => finish(false));
  } else {
    finish(false);
  }
}

export function appendInline(parent: Node, text: string): void {
  const doc = parent.ownerDocument ?? document;
  let index = 0;
  INLINE.lastIndex = 0;
  let match = INLINE.exec(text);
  while (match) {
    if (match.index > index) {
      parent.appendChild(doc.createTextNode(text.slice(index, match.index)));
    }
    const groups = match.groups ?? {};
    if (groups.code !== undefined) {
      const code = doc.createElement("code");
      code.className = "inline-code";
      code.textContent = groups.code;
      parent.appendChild(code);
    } else if (groups.bold !== undefined || groups.bold2 !== undefined) {
      const strong = doc.createElement("strong");
      strong.textContent = groups.bold ?? groups.bold2 ?? "";
      parent.appendChild(strong);
    } else if (groups.em !== undefined || groups.em2 !== undefined) {
      const em = doc.createElement("em");
      em.textContent = groups.em ?? groups.em2 ?? "";
      parent.appendChild(em);
    } else if (groups.href !== undefined) {
      const link = doc.createElement("a");
      link.href = groups.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = groups.label ?? groups.href;
      parent.appendChild(link);
    }
    index = INLINE.lastIndex;
    match = INLINE.exec(text);
  }
  if (index < text.length) {
    parent.appendChild(doc.createTextNode(text.slice(index)));
  }
}

function makeInline(doc: Document, tag: string, text: string, className?: string): HTMLElement {
  const el = doc.createElement(tag);
  if (className) el.className = className;
  appendInline(el, text);
  return el;
}

function codeBlock(doc: Document, language: string, code: string): HTMLElement {
  const wrap = doc.createElement("div");
  wrap.className = "code-block";
  const head = doc.createElement("div");
  head.className = "code-head";
  const label = doc.createElement("span");
  label.className = "code-lang";
  label.textContent = language || "code";
  const button = doc.createElement("button");
  button.type = "button";
  button.className = "copy-btn";
  button.textContent = "Copy";
  button.setAttribute("aria-label", "Copy code block");
  button.addEventListener("click", () => copyText(button, code));
  head.append(label, button);
  const pre = doc.createElement("pre");
  pre.tabIndex = 0;
  const codeEl = doc.createElement("code");
  codeEl.textContent = code;
  pre.appendChild(codeEl);
  wrap.append(head, pre);
  return wrap;
}

function isBlockStart(line: string): boolean {
  return (
    /^#{1,4}\s+/.test(line)
    || /^```/.test(line.trimStart())
    || /^>\s?/.test(line)
    || /^([-*])\s+/.test(line)
    || /^\d+[.)]\s+/.test(line)
    || /^(-{3,}|\*{3,})\s*$/.test(line)
  );
}

export function renderMarkdown(source: string): DocumentFragment {
  const doc = document;
  const fragment = doc.createDocumentFragment();
  const lines = String(source ?? "").replace(/\r\n?/g, "\n").split("\n");
  let index = 0;
  let paragraph: string[] = [];

  const flushParagraph = () => {
    if (!paragraph.length) return;
    const text = paragraph.join("\n").trim();
    paragraph = [];
    if (!text) return;
    const p = doc.createElement("p");
    appendInline(p, text);
    fragment.appendChild(p);
  };

  while (index < lines.length) {
    const line = lines[index];
    const trimmedStart = line.trimStart();
    if (trimmedStart.startsWith("```")) {
      flushParagraph();
      const language = trimmedStart.slice(3).trim().split(/\s+/)[0] ?? "";
      const buffer: string[] = [];
      index += 1;
      while (index < lines.length && !lines[index].trimStart().startsWith("```")) {
        buffer.push(lines[index]);
        index += 1;
      }
      if (index < lines.length) index += 1; // consume closing fence
      fragment.appendChild(codeBlock(doc, language, buffer.join("\n")));
      continue;
    }
    if (line.trim() === "") {
      flushParagraph();
      index += 1;
      continue;
    }
    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    if (heading) {
      flushParagraph();
      const level = Math.min(6, heading[1].length + 2);
      fragment.appendChild(makeInline(doc, `h${level}`, heading[2].trim(), "md-heading"));
      index += 1;
      continue;
    }
    if (/^(-{3,}|\*{3,})\s*$/.test(line.trim())) {
      flushParagraph();
      fragment.appendChild(doc.createElement("hr"));
      index += 1;
      continue;
    }
    if (/^>\s?/.test(line)) {
      flushParagraph();
      const quote = doc.createElement("blockquote");
      const quoteLines: string[] = [];
      while (index < lines.length && /^>\s?/.test(lines[index])) {
        quoteLines.push(lines[index].replace(/^>\s?/, ""));
        index += 1;
      }
      const p = doc.createElement("p");
      appendInline(p, quoteLines.join("\n"));
      quote.appendChild(p);
      fragment.appendChild(quote);
      continue;
    }
    if (/^([-*])\s+/.test(line) || /^\d+[.)]\s+/.test(line)) {
      flushParagraph();
      const ordered = /^\d+[.)]\s+/.test(line);
      const list = doc.createElement(ordered ? "ol" : "ul");
      const pattern = ordered ? /^\d+[.)]\s+(.*)$/ : /^[-*]\s+(.*)$/;
      while (index < lines.length) {
        const candidate = lines[index];
        if (candidate.trim() === "") break;
        const item = pattern.exec(candidate);
        if (!item) {
          if (/^\s{2,}\S/.test(candidate) && list.lastElementChild) {
            list.lastElementChild.appendChild(doc.createTextNode(`\n${candidate.trim()}`));
            index += 1;
            continue;
          }
          break;
        }
        const li = doc.createElement("li");
        appendInline(li, item[1]);
        list.appendChild(li);
        index += 1;
      }
      fragment.appendChild(list);
      continue;
    }
    if (paragraph.length && isBlockStart(line)) {
      flushParagraph();
    }
    paragraph.push(line);
    index += 1;
  }
  flushParagraph();
  return fragment;
}

export function renderPlainText(text: string): DocumentFragment {
  const fragment = document.createDocumentFragment();
  fragment.appendChild(document.createTextNode(String(text ?? "")));
  return fragment;
}
