"use strict";

function renderMarkdownBlocks(parent, markdown, appendInline, {preserveLineBreaks = false} = {}) {
  parent.replaceChildren();
  const lines = markdown.split(/\r?\n/);
  let block;
  let code;
  let fence;
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index];
    const marker = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (code) {
      if (marker && marker[1].startsWith(fence) && !marker[2].trim()) {
        code = null;
      } else {
        code.append(line + "\n");
      }
      continue;
    }
    if (marker) {
      fence = marker[1];
      code = add(add(parent, "pre"), "code");
      block = null;
      continue;
    }
    if (!line.trim()) {
      block = null;
      continue;
    }

    if (line.includes("|") && lines[index + 1]?.trim()) {
      const headings = markdownTableCells(line);
      const separators = markdownTableCells(lines[index + 1]);
      if (headings.length === separators.length && separators.every(cell => /^:?-+:?$/.test(cell))) {
        const wrapper = add(parent, "div");
        wrapper.className = "markdown-table";
        const table = add(wrapper, "table");
        const header = add(add(table, "thead"), "tr");
        const alignments = separators.map(cell => cell.endsWith(":")
          ? (cell.startsWith(":") ? "center" : "right") : "left");
        for (const [column, heading] of headings.entries()) {
          const cell = add(header, "th");
          cell.scope = "col";
          cell.className = "markdown-align-" + alignments[column];
          appendInline(cell, heading);
        }
        const body = add(table, "tbody");
        index++;
        while (lines[index + 1]?.includes("|") && lines[index + 1].trim()) {
          const cells = markdownTableCells(lines[index + 1]);
          if (cells.length !== headings.length) break;
          index++;
          const row = add(body, "tr");
          for (const [column, text] of cells.entries()) {
            const cell = add(row, "td");
            cell.className = "markdown-align-" + alignments[column];
            appendInline(cell, text);
          }
        }
        block = null;
        continue;
      }
    }

    const heading = /^ {0,3}(#{1,6})\s+(.+)$/.exec(line);
    const list = /^ {0,3}(?:([-*+])|(\d{1,9})[.)])\s+(.+)$/.exec(line);
    if (heading) {
      const level = Math.min(6, heading[1].length + 2);
      appendInline(add(parent, `h${level}`), heading[2]);
      block = null;
    } else if (list) {
      const tag = list[2] ? "ol" : "ul";
      if (block?.tagName !== tag.toUpperCase()) {
        block = add(parent, tag);
        if (list[2]) block.start = Number(list[2]);
      }
      appendInline(add(block, "li"), list[3]);
    } else {
      if (block?.tagName !== "P") block = add(parent, "p");
      else if (preserveLineBreaks) add(block, "br");
      else block.append(" ");
      appendInline(block, line);
    }
  }
}

function markdownTableCells(line) {
  return line.trim().replace(/^\||(?<!\\)\|$/g, "")
    .split(/(?<!\\)\|/).map(cell => cell.trim().replace(/\\\|/g, "|"));
}

const markdownInlineToken = new RegExp([
  String.raw`\\(?<escape>[\x21-\x2f\x3a-\x40\x5b-\x60\x7b-\x7e])`,
  String.raw`(?<!\x60)(?<ticks>\x60+)(?!\x60)(?<code>.+?)(?<!\x60)\k<ticks>(?!\x60)`,
  String.raw`(?<image>!)?\[(?<label>(?:\\.|[^\[\]\\])+)\]\((?<href><[^<>\s]+>|(?:[^\s()\\<>]|\\[()\\]|\([^()\s]*\))+)\)`,
  String.raw`\*\*(?<bold>[^*\s](?:[^*]*?[^*\s])?)\*\*`,
  String.raw`(?<![\p{L}\p{N}_])__(?<boldUnderscore>[^_\s](?:[^_]*?[^_\s])?)__(?![\p{L}\p{N}_])`,
  String.raw`(?<!\*)\*(?<italic>[^*\s](?:[^*]*?[^*\s])?)\*(?!\*)`,
  String.raw`(?<![\p{L}\p{N}_])_(?<italicUnderscore>[^_\s](?:[^_]*?[^_\s])?)_(?![\p{L}\p{N}_])`,
].join("|"), "gu");

function markdownHref(raw) {
  const href = raw.replace(/^<|>$/g, "").replace(/\\([()])/g, "$1");
  if (/[\x00-\x20\x7f\\]/.test(href)) return null;
  if (/^\/(?!\/)|^#/.test(href)) return href;
  if (!/^https?:\/\//i.test(href)) return null;
  try {
    const url = new URL(href);
    return url.username || url.password ? null : href;
  } catch {
    return null;
  }
}

function appendMarkdownInline(parent, line, onLink, allowLinks = true, repositoryTarget) {
  let offset = 0;
  for (const match of line.matchAll(markdownInlineToken)) {
    if (match.index > offset) parent.append(line.slice(offset, match.index));
    const {escape, code, image, label, href, bold, boldUnderscore, italic, italicUnderscore} = match.groups;
    if (escape !== undefined) {
      parent.append(escape);
    } else if (code !== undefined) {
      const content = code.startsWith(" ") && code.endsWith(" ") && code.trim() ? code.slice(1, -1) : code;
      add(parent, "code", content);
    } else if (href !== undefined) {
      const repositoryUrl = allowLinks ? repositoryTarget?.(href, Boolean(image)) : null;
      const target = allowLinks && !image ? repositoryUrl || markdownHref(href) : null;
      if (target) {
        const link = add(parent, "a");
        appendMarkdownInline(link, label, onLink, false);
        link.href = target;
        onLink?.(link, target);
      } else if (image && repositoryUrl) {
        const picture = add(parent, "img");
        picture.alt = label;
        picture.loading = "lazy";
        picture.src = repositoryUrl;
      } else {
        parent.append(match[0]);
      }
    } else {
      const strongText = bold ?? boldUnderscore;
      appendMarkdownInline(add(parent, strongText === undefined ? "em" : "strong"),
        strongText ?? italic ?? italicUnderscore, onLink, allowLinks, repositoryTarget);
    }
    offset = match.index + match[0].length;
  }
  if (offset < line.length) parent.append(line.slice(offset));
}
