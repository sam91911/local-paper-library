"use strict";

(() => {
  const dialog = document.getElementById("workspace-search");
  const opener = document.getElementById("workspace-search-open");
  if (!dialog || typeof dialog.showModal !== "function") return;

  const input = document.getElementById("workspace-search-query");
  const status = document.getElementById("workspace-search-status");
  const results = document.getElementById("workspace-search-results");
  const groups = {paper: "Papers", document: "Documents", task: "Tasks", log: "Logs", goal: "Agent goals",
                  issue: "Project issues"};
  const commands = Array.from(document.querySelectorAll("#workspace-navigation a"), link => ({
    title: `Go to ${link.textContent}`, url: link.getAttribute("href"),
  }));
  let timer;
  let request;
  let returnFocus;

  function appendGroup(label, entries) {
    if (!entries.length) return;
    const section = document.createElement("section");
    const title = document.createElement("h3");
    title.textContent = label;
    section.append(title);
    for (const entry of entries) {
      const link = document.createElement("a");
      link.href = entry.url;
      link.textContent = entry.title;
      if (entry.snippet) {
        const snippet = document.createElement("small");
        snippet.textContent = entry.snippet;
        link.append(snippet);
      }
      section.append(link);
    }
    results.append(section);
  }

  function render(query, items = []) {
    results.replaceChildren();
    for (const [kind, label] of Object.entries(groups)) {
      appendGroup(label, items.filter(item => item.kind === kind));
    }
    appendGroup("Pages", commands.filter(command => command.title.toLowerCase().includes(query.toLowerCase())));
  }

  async function lookup(query, signal) {
    try {
      const response = await fetch(`/api/search?${new URLSearchParams({q: query})}`, {signal});
      if (!response.ok) throw new Error("Search unavailable");
      const data = await response.json();
      if (signal.aborted) return;
      render(query, data.results);
      status.textContent = data.results.length ? `${data.results.length} results` : "No matching records";
    } catch {
      if (!signal.aborted) status.textContent = "Search is temporarily unavailable";
    }
  }

  function cancelSearch() {
    clearTimeout(timer);
    request?.abort();
  }

  function update() {
    cancelSearch();
    const query = input.value.trim();
    render(query);
    status.textContent = query ? "Searching…" : "";
    if (query) {
      request = new AbortController();
      const {signal} = request;
      timer = setTimeout(() => lookup(query, signal), 150);
    }
  }

  function open() {
    if (dialog.open) {
      input.focus();
      return;
    }
    returnFocus = document.activeElement;
    input.value = "";
    update();
    dialog.showModal();
    input.focus();
  }

  opener.hidden = false;
  opener.addEventListener("click", open);
  document.getElementById("workspace-search-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    cancelSearch();
    returnFocus?.focus();
  });
  input.addEventListener("input", update);
  document.addEventListener("keydown", event => {
    if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === "k") {
      event.preventDefault();
      open();
    }
  });
  dialog.addEventListener("keydown", event => {
    const links = Array.from(results.querySelectorAll("a"));
    if (!links.length) return;
    if (event.key === "Enter" && event.target === input) {
      event.preventDefault();
      links[0].click();
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const stops = [input, ...links];
      const position = stops.indexOf(event.target);
      if (position < 0) return;
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      stops[(position + step + stops.length) % stops.length].focus();
    }
  });
})();
