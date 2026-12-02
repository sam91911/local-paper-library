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

test("Documents, comments, and AI review replies share safe Markdown formatting", () => {
  const documentSource = readFileSync(new URL("../paper_app/web/documents.js", import.meta.url), "utf8");
  const documentRender = documentSource.slice(documentSource.indexOf("function renderMarkdown("),
    documentSource.indexOf("async function ensureSelectedDocument"));
  const librarySource = readFileSync(new URL("../paper_app/web/library.js", import.meta.url), "utf8");
  const commentRender = librarySource.slice(librarySource.indexOf("function renderLibraryMarkdown("),
    librarySource.indexOf("function showArchive("));
  const reviewRender = librarySource.slice(librarySource.indexOf("function showAgentReview("),
    librarySource.indexOf("async function openAgent("));
  function node(tag, text) {
    return {
      tagName: tag.toUpperCase(),
      dataset: {},
      setAttribute() {},
      children: text === undefined ? [] : [text],
      get textContent() {
        return this.children.map(child => typeof child === "string" ? child : child.textContent).join("");
      },
      set textContent(text) { this.children = [text]; },
      replaceChildren() { this.children = []; },
      append(value) { this.children.push(value); },
    };
  }
  const preview = node("div");
  const pdfs = [];
  const context = vm.createContext({
    URL,
    documentPreview: preview,
    libraryData: {account: null},
    selectedPaper: () => ({id: 9}),
    formatTimestamp: () => "today",
    commentAudienceLabel: () => "Owner only",
    showSchedule() {},
    agentResult: node("div"),
    agentStatus: node("p"),
    agentWithdraw: node("button"),
    agentPending: false,
    agentReviewId: undefined,
    syncAgentChoice() {},
    pdfPattern: /^\/papers\/\d+\/source\.pdf(?:#page=\d+)?$/,
    inlinePdfLink(link, area, target, label) { pdfs.push({link, area, target, label}); },
    add(parent, tag, text) {
      const child = node(tag, text);
      parent.append(child);
      return child;
    },
  });
  vm.runInContext([source, commentRender, documentRender, reviewRender].join("\n"), context);

  context.renderMarkdown([
    "**Research direction.** Measure _energy_ with [**Document 106**](/documents?document=106).",
    "",
    "[Publisher](https://example.org/paper(v2)) · [PDF](/papers/9/source.pdf#page=3)",
    "",
    "\`[literal](/documents?document=1)\` · \\*literal asterisks\\* · layer_width_bits",
    "",
    "[Unsafe](javascript:alert(1)) [Protocol relative](//example.org) <img src=x>",
  ].join("\n"));

  const [report, links, literals, unsafe] = preview.children;
  assert.equal(report.textContent, "Research direction. Measure energy with Document 106.");
  assert.deepEqual(report.children.filter(child => child.tagName).map(child => child.tagName), ["STRONG", "EM", "A"]);
  assert.equal(report.children.find(child => child.tagName === "A").href, "/documents?document=106");
  assert.equal(links.children[0].href, "https://example.org/paper(v2)");
  assert.deepEqual(pdfs.map(({area, target, label}) => ({area, target, label})),
    [{area: "document", target: "/papers/9/source.pdf#page=3", label: "PDF"}]);
  assert.equal(literals.children[0].tagName, "CODE");
  assert.equal(literals.textContent, "[literal](/documents?document=1) · *literal asterisks* · layer_width_bits");
  assert.equal(unsafe.children.every(child => typeof child === "string"), true);
  assert.match(unsafe.textContent, /<img src=x>/);

  const comments = node("div");
  const summary = node("span");
  const body = ["**Review** from [Skliar et al.](https://arxiv.org/html/2412.00099)",
    "Keep the baseline fixed.", "", "- Report perplexity", "- Report transferred bytes"];
  const item = {id: 15, parent_id: null, doi_refs: [], body: body.join("\n")};
  for (const area of ["paper", "document"]) {
    const host = area === "paper" ? {paper_id: 9} : {document_id: 95};
    context.renderComments(comments, summary, [item], host, area);
    const rendered = comments.children[0].children[1];
    assert.equal(rendered.tagName, "DIV");
    const [paragraph, list] = rendered.children;
    assert.deepEqual(paragraph.children.filter(child => child.tagName).map(child => child.tagName),
      ["STRONG", "A", "BR"]);
    assert.equal(paragraph.children.find(child => child.tagName === "A").href, "https://arxiv.org/html/2412.00099");
    assert.equal(list.tagName, "UL");
    assert.deepEqual(list.children.map(child => child.textContent), ["Report perplexity", "Report transferred bytes"]);
  }

  context.showAgentReview({status: "complete", response: item.body, comment_id: 15}, 1);
  assert.equal(context.agentResult.hidden, false);
  assert.equal(context.agentResult.children[0].children[0].tagName, "STRONG");
});
