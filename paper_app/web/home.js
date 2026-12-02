"use strict";

(() => {
  const filters = document.getElementById("inbox-filters");
  const status = document.getElementById("inbox-status");
  const items = document.getElementById("inbox-items");
  const more = document.getElementById("inbox-more");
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
  filters.addEventListener("submit", event => {
    event.preventDefault();
    load();
  });
  for (const select of filters.querySelectorAll("select")) select.addEventListener("change", () => load());
  more.addEventListener("click", () => load(true));
  load();
})();
