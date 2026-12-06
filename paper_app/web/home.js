"use strict";

(() => {
  const filters = document.getElementById("inbox-filters");
  const status = document.getElementById("inbox-status");
  const items = document.getElementById("inbox-items");
  const more = document.getElementById("inbox-more");
  const homeStatus = document.getElementById("home-status");
  const statusLabels = {open: "Open", in_progress: "In progress", closed: "Closed", assigned: "Assigned",
    blocked: "Blocked", paused: "Paused", completed: "Completed", canceled: "Canceled"};
  let parameters;
  let offset;
  let sequence = 0;

  const when = value => value && formatTimestamp(typeof value === "number" ? value * 1000 : value);

  function row(list, title, href) {
    const item = add(list, "li", undefined, "list-row");
    const head = add(item, "div", undefined, "list-row-head");
    const heading = add(head, "h3", undefined, "list-row-title");
    const link = add(heading, "a", title);
    link.href = href;
    return {item, head, meta: add(item, "p", undefined, "list-meta")};
  }

  function rowFor(item) {
    const fragment = document.createDocumentFragment();
    const {item: line, head, meta} = row(fragment, item.title, item.url);
    addChip(meta, item.type === "mention" ? "Mention" : "Notice");
    if (!item.seen) addChip(meta, "Unseen");
    for (const part of [item.author, when(item.updated)].filter(Boolean)) add(meta, "span", part);
    if (item.excerpt) add(line, "p", item.excerpt, "list-body");
    const mark = add(head, "button", item.seen ? "Mark unseen" : "Mark seen", "secondary");
    mark.type = "button";
    mark.addEventListener("click", async () => {
      mark.disabled = true;
      try {
        const {kind, id, version, seen} = item;
        await api("inbox", {kind, id, version, seen: !seen});
        await load();
      } catch (error) {
        status.textContent = error.message;
        mark.disabled = false;
      }
    });
    return line;
  }

  async function load(append = false) {
    const request = ++sequence;
    if (!append) {
      parameters = new URLSearchParams(new FormData(filters));
      items.replaceChildren();
    }
    const query = new URLSearchParams(parameters);
    if (append) query.set("offset", offset);
    more.hidden = true;
    status.textContent = "Loading inbox…";
    try {
      const data = await api(`inbox?${query}`);
      if (request !== sequence) return;
      items.append(...data.items.map(rowFor));
      status.textContent = "";
      if (!items.childElementCount) {
        addEmptyState(items, parameters.get("state") === "unseen"
          ? "You are all caught up. New mentions and notices appear here."
          : "No mentions or notices match these filters.");
      }
      offset = data.next_offset;
      more.hidden = offset === null;
    } catch (error) {
      if (request !== sequence) return;
      status.textContent = error.message;
    }
  }

  async function section(id, loader) {
    const list = document.getElementById(id);
    try {
      await loader(list);
    } catch (error) {
      list.replaceChildren();
      add(list, "li", error.message, "list-row");
    }
  }

  function loadTasks(list, me) {
    return api("tasks").then(({tasks}) => {
      const mine = tasks.filter(task => task.status !== "closed" &&
        (task.assignee === me || (!task.assignee && task.creator === me)));
      for (const task of mine.slice(0, 8)) {
        const {meta} = row(list, `#${task.id} ${task.title}`, `/tasks?task=${task.id}`);
        addChip(meta, statusLabels[task.status] || task.status, task.status);
        add(meta, "span", `From ${task.creator}`);
        if (task.due_on) add(meta, "span", `Due ${task.due_on}`);
      }
      if (mine.length > 8) add(add(list, "li", undefined, "list-row"), "a", `${mine.length - 8} more`).href = "/tasks";
      if (!mine.length) addEmptyState(list, "No open tasks are assigned to you.", {label: "New task", href: "/tasks#new"});
    });
  }

  async function loadGoals(list, me) {
    // work=active filters completed and canceled goals on the server, so terminal history cannot fill the pages.
    const {items: shown, complete} = await collectPages(
      async before => {
        const {goals, next_before} = await api(`agent-goals?work=active${before ? `&before=${before}` : ""}`);
        return {items: goals, next: next_before};
      },
      goal => goal.requester === me || goal.agent === me || goal.agents?.includes(me),
      5);
    const details = await Promise.all(shown.map(goal => goal.source_unavailable ? null :
      api(`agent-goals?id=${goal.id}&events_limit=0`).catch(() => null)));
    shown.forEach((goal, index) => {
      const {item, meta} = row(list, goalTitle(goal), `/agent-goals?id=${goal.id}`);
      addChip(meta, statusLabels[goal.status] || goal.status, goal.status);
      add(meta, "span", goal.agent || goal.agents?.join(", ") || "No agent yet");
      if (goal.attention) addChip(meta, "Needs attention", "pending");
      const last = details[index]?.handoff?.last_submission;
      if (last?.note) add(item, "p", `Last round: ${last.note}`, "list-body");
    });
    if (!shown.length) {
      // A capped scan that found nothing has not proven there are no active goals.
      addEmptyState(list, complete ? "No active agent goals." : "Active goals could not all be checked here.",
        {label: "Open agent goals", href: "/agent-goals"});
    }
  }

  async function loadRecent() {
    await Promise.all([
      section("recent-documents", async list => {
        const {documents} = await api("documents?content=summary&comments=none");
        const recent = [...documents].sort((a, b) => String(b.updated).localeCompare(String(a.updated))).slice(0, 6);
        for (const item of recent) {
          const {meta} = row(list, item.title, `/documents?document=${item.id}`);
          for (const part of [item.owner_name, when(item.updated)].filter(Boolean)) add(meta, "span", part);
        }
        if (!recent.length) addEmptyState(list, "No documents yet.", {label: "Write a document", href: "/documents"});
      }),
      section("recent-logs", async list => {
        // GET /api/logs without project_id is personal scope: only the viewer's own non-project Logs.
        const {logs} = await api("logs");
        for (const log of logs.slice(0, 6)) {
          const {meta} = row(list, log.title, `/logs?id=${log.id}`);
          for (const part of [log.author, when(log.created)].filter(Boolean)) add(meta, "span", part);
        }
        if (!logs.length) addEmptyState(list, "No personal Logs yet. Project Logs are on each project page.", {label: "Open Logs", href: "/logs"});
      }),
    ]);
  }

  async function setup() {
    const {account} = await api("account");
    if (!account) {
      document.getElementById("home-greeting").textContent = "Sign in to see your inbox, tasks and agent work.";
      document.getElementById("home-welcome").hidden = false;
      return;
    }
    const me = account.username;
    document.getElementById("home-greeting").textContent = `Signed in as ${account.display_name || me}.`;
    document.getElementById("home-actions").hidden = false;
    document.getElementById("home-dashboard").hidden = false;
    setupTabs(document.querySelector(".tabs"));
    await Promise.all([
      load(),
      section("home-tasks", list => loadTasks(list, me)),
      section("home-goals", list => loadGoals(list, me)),
      loadRecent(),
    ]);
  }

  filters.addEventListener("submit", event => {
    event.preventDefault();
    load();
  });
  for (const select of filters.querySelectorAll("select")) select.addEventListener("change", () => load());
  more.addEventListener("click", () => load(true));
  setup().catch(error => { homeStatus.textContent = error.message; });
})();
