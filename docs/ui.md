# Web UI primitives

The web pages share a small set of components defined in
`paper_app/web/style.css` (section "UI primitives") and helpers in
`paper_app/web/api.js`. Build new screens from these before adding
page-specific CSS. Home (`home.html`) and Tasks (`tasks.html`) are the
reference pages.

## Rules

- One page header per page, with at most one primary action.
- Use a `<dialog class="modal">` to create or import something. Do not show a
  create form inline above the list.
- Use tabs to split the sections of one record (a paper's details, metrics and
  comments). Use toolbar filters, not tabs, to filter a list.
- Never nest `<details>` inside `<details>`. If a page needs more than one level
  of disclosure, use tabs or a separate page.
- Every list has an empty state that says what goes there and offers the next
  step.
- Colors come from the `:root` tokens, so light and dark mode work without
  extra rules.

## Page header

```html
<header class="page-header page-header-split">
  <div class="page-header-text">
    <h1>Tasks</h1>
    <p class="page-description">One sentence about the page.</p>
  </div>
  <div class="page-actions"><button id="new-task" type="button">New task</button></div>
</header>
```

Links that look like buttons use `<a class="button">` (add `secondary` for a
quiet one).

## Toolbar

Search and filters on one row. The search field grows; the others keep their
width. It wraps on narrow screens.

```html
<div class="toolbar">
  <label class="toolbar-search">Search <input type="search"></label>
  <label>Status <select>…</select></label>
</div>
```

## List and list rows

```html
<ul class="list">
  <li class="list-row" id="task-7">
    <div class="list-row-head">
      <h2 class="list-row-title"><a href="…">#7 Check sources</a></h2>
      <button class="secondary">Edit</button>
    </div>
    <p class="list-meta"><span class="chip" data-tone="accent">Open</span><span>Created by DSam</span></p>
    <p class="list-body">Optional description.</p>
  </li>
</ul>
```

`list compact` drops the card borders and separates rows with lines; use it
inside a dashboard card. A row that matches the URL hash (`:target`) is
outlined.

## Status chips

`addChip(parent, label, status = label)` adds a `.chip` and picks the tone
from the status: `accent` (open, assigned, unseen), `warning` (in progress,
pending), `success` (closed, completed, approved, merged) and `danger`
(blocked, canceled, failed, rejected). Other labels, such as tags, stay
neutral. In markup, set `data-tone` yourself.

Chip text mixes 25% `--ink` into the tone color, which keeps 12px labels
at 5:1 or better on the 12% tinted fill over every surface in both themes.
Chips wrap long labels (`overflow-wrap: anywhere`, `max-width: 100%`), so a
long tag never widens a row past a 375px viewport.

## Paged lists

`collectPages(fetchPage, keep, limit)` follows a cursor (`next_before`,
`next_offset`) until `limit` items pass `keep` or the pages run out. Use it
when a card filters a server list on the client, so filtered-out history on
the first page cannot hide a match on a later one. It stops after 20 pages
and returns `complete: false`; a card that found nothing in an incomplete scan
must not claim the list is empty. Prefer a server-side filter when one exists:
Home's agent goals card reads `GET /api/agent-goals?work=active`, which skips
completed and canceled goals before pagination.

`goalTitle(goal)` gives a one-line goal title. Requesters receive goals whose
sources are unavailable without `objective`, so it falls back to
"Goal #N · Source unavailable" and the other rows keep rendering.

## Tabs

```html
<div class="tabs">
  <div role="tablist" aria-label="Paper sections">
    <button role="tab" aria-controls="paper-details" aria-selected="true">Details</button>
    <button role="tab" aria-controls="paper-metrics">Metrics</button>
  </div>
  <div id="paper-details" role="tabpanel">…</div>
  <div id="paper-metrics" role="tabpanel" hidden>…</div>
</div>
```

Call `setupTabs(root, onSelect)`. It sets `aria-selected`, roving `tabindex`
and the `hidden` panels, supports Left/Right/Home/End, and writes the selected
panel id to the URL hash so a reload or a shared link opens the same tab. Each
tab controls its own panel.

## Empty state

`addEmptyState(parent, text, action)` adds a dashed box with one sentence and
an optional primary action: `{label, href}` for a link or `{label, onClick}`
for a button. Inside a `<ul>` it adds an `<li>`.

## Dialog

```html
<dialog class="modal" id="add-paper-dialog">
  <form method="dialog">
    <h2>Add paper</h2>
    …fields…
    <div class="modal-actions">
      <button class="secondary" value="cancel">Cancel</button>
      <button value="save">Add paper</button>
    </div>
  </form>
</dialog>
```

Open it with `showModal()` so focus is trapped and Escape closes it.

## Dashboard cards

`.dashboard` is a one-column grid that becomes two columns from 64rem. Each
card is a `<section>` with a `.card-head` (title and a "see all" link). Add
`dashboard-wide` to a card that should span both columns.
