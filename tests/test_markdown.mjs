import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../paper_app/web/markdown.js", import.meta.url), "utf8");

test("Markdown renders tables and ordered lists while preserving literal code", () => {
  function node(tag) {
    return {
      tagName: tag.toUpperCase(),
      children: [],
      replaceChildren() { this.children = []; },
      append(value) { this.children.push(value); },
    };
  }
  const context = vm.createContext({
    add(parent, tag) {
      const child = node(tag);
      parent.append(child);
      return child;
    },
  });
  vm.runInContext(source, context);
  const preview = node("div");
  context.renderMarkdownBlocks(preview, [
    "# Results", "", "Name | Value", "--- | ---:", "a\\|b | 2", "", "3. Third", "4) Fourth",
    "", "```md", "1. Literal", "```", "", "<em>literal HTML</em>",
  ].join("\r\n"), (parent, text) => parent.append(text));

  const [heading, wrapper, list, fence, paragraph] = preview.children;
  assert.equal(heading.tagName, "H3");
  assert.equal(wrapper.className, "markdown-table");
  const [head, body] = wrapper.children[0].children;
  assert.equal(head.children[0].children[0].scope, "col");
  assert.deepEqual(body.children[0].children.map(cell => cell.children[0]), ["a|b", "2"]);
  assert.equal(list.tagName, "OL");
  assert.equal(list.start, 3);
  assert.deepEqual(list.children.map(item => item.children[0]), ["Third", "Fourth"]);
  assert.deepEqual(fence.children[0].children, ["1. Literal\n"]);
  assert.deepEqual(paragraph.children, ["<em>literal HTML</em>"]);
});
