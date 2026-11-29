"use strict";

function renderMarkdownBlocks(parent, markdown, appendInline) {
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
      else block.append(" ");
      appendInline(block, line);
    }
  }
}

function markdownTableCells(line) {
  return line.trim().replace(/^\||(?<!\\)\|$/g, "")
    .split(/(?<!\\)\|/).map(cell => cell.trim().replace(/\\\|/g, "|"));
}
