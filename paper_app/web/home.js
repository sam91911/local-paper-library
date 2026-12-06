"use strict";

(() => {
  const filters = document.getElementById("inbox-filters");
  const status = document.getElementById("inbox-status");
  const items = document.getElementById("inbox-items");
  const more = document.getElementById("inbox-more");
  const directionSection = element("home-directions");
  const directions = element("home-direction-items");
  const directionStatus = element("home-direction-status");
  const focusDirection = new URLSearchParams(location.search).get("direction");
  let parameters;
  let offset;
  let sequence = 0;

  function rowFor(item) {
    const row = document.createElement("li");
    const link = document.createElement("a");
    link.href = item.url;
    link.textContent = item.title;
    const details = document.createElement("small");
    details.textContent = [
      item.type === "mention" ? "Mention" : "Notice",
      item.seen ? "Seen" : "Unseen",
      item.author,
      item.updated && formatTimestamp(typeof item.updated === "number" ? item.updated * 1000 : item.updated),
    ].filter(Boolean).join(" · ");
    const excerpt = document.createElement("p");
    excerpt.textContent = item.excerpt;
    const mark = document.createElement("button");
    mark.type = "button";
    mark.className = "secondary";
    mark.textContent = item.seen ? "Mark unseen" : "Mark seen";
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
    row.append(link, details);
    if (item.excerpt) row.append(excerpt);
    row.append(mark);
    return row;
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
      status.textContent = items.childElementCount ? "" : "No matching mentions or notices.";
      offset = data.next_offset;
      more.hidden = offset === null;
    } catch (error) {
      if (request !== sequence) return;
      status.textContent = error.message;
      if (error.status === 401) {
        filters.hidden = true;
        const link = document.createElement("a");
        link.href = "/account";
        link.textContent = "Sign in to see your inbox";
        status.replaceChildren(link);
      }
    }
  }
  function directionRow(request) {
    const row = document.createElement("li");
    row.id = `direction-${request.id}`;
    row.tabIndex = -1;
    add(row, "h3", `@${request.author}`, "direction-author");
    add(row, "p", request.question, "comment-body");
    const source = add(row, "a", `Open ${request.source_kind} #${request.source_id}`);
    source.href = request.source_url;
    if (request.status === "answered") {
      add(row, "p", [request.selected_option, request.answer].filter(Boolean).join("\n\n"), "comment-body");
    }
    if (request.status !== "open" || !request.for_you) return row;

    const form = add(row, "form", undefined, "direction-form");
    const fields = add(form, "fieldset");
    const options = request.options.length ? add(fields, "fieldset", undefined, "direction-options") : null;
    if (options) {
      add(options, "legend", "Choose an option or write a reply");
      for (const option of request.options) {
        const label = add(options, "label");
        const input = add(label, "input");
        input.type = "radio";
        input.name = "option";
        input.value = option;
        label.append(document.createTextNode(option));
      }
      const label = add(options, "label");
      const input = add(label, "input");
      input.type = "radio";
      input.name = "option";
      input.value = "";
      input.checked = true;
      label.append(document.createTextNode("Write a reply"));
    }
    const label = add(fields, "label", "Reply");
    const reply = add(label, "textarea");
    reply.name = "answer";
    reply.maxLength = 4000;
    reply.rows = 3;
    reply.required = true;
    fields.addEventListener("change", () => {
      reply.required = !form.elements.option?.value;
    });
    const submit = add(fields, "button", "Send answer");
    submit.type = "submit";
    const message = add(form, "p");
    message.setAttribute("role", "status");
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const values = new FormData(form);
      if (!values.get("option") && !reply.value.trim()) {
        message.textContent = "Enter a reply or choose an option.";
        reply.focus();
        return;
      }
      fields.disabled = true;
      try {
        await api("direction-requests", {action: "answer", id: request.id, revision: request.revision,
          option: values.get("option") || null, answer: reply.value});
        row.remove();
        directionSection.hidden = !directions.childElementCount;
        directionStatus.textContent = "Answer sent.";
        directionStatus.hidden = false;
        directionStatus.tabIndex = -1;
        directionStatus.focus();
        await load();
      } catch (error) {
        message.textContent = error.message;
        fields.disabled = false;
      }
    });
    return row;
  }

  async function loadDirections() {
    try {
      const {requests} = await api("direction-requests?status=open");
      directions.append(...requests.filter(request => request.for_you).map(directionRow));
      directionSection.hidden = !directions.childElementCount;
      if (!focusDirection || !/^[1-9][0-9]*$/.test(focusDirection)) return;
      let focused = element(`direction-${focusDirection}`);
      if (!focused) {
        const {requests: match} = await api(`direction-requests?id=${focusDirection}`);
        const history = document.createElement("ul");
        history.className = "experiment-records";
        history.setAttribute("aria-label", "Direction request");
        focused = directionRow(match[0]);
        history.append(focused);
        directionSection.after(history);
      }
      focused.focus();
    } catch (error) {
      if (error.status === 401) return;
      directionStatus.textContent = error.message;
      directionStatus.hidden = false;
    }
  }
  filters.addEventListener("submit", event => {
    event.preventDefault();
    load();
  });
  for (const select of filters.querySelectorAll("select")) select.addEventListener("change", () => load());
  more.addEventListener("click", () => load(true));
  load();
  loadDirections();
})();
