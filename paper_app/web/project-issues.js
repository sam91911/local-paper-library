"use strict";

const issueElement = id => document.getElementById(id);
const issueParams = new URLSearchParams(location.search);
const issueProject = issueParams.get("project_id");
const issueStatus = issueElement("issue-status");
const issueForm = issueElement("issue-form");
const issueComment = issueElement("issue-comment");

function issueUrl(path, fields = {}) {
  const params = new URLSearchParams({project_id: issueProject});
  for (const [name, value] of Object.entries(fields)) {
    if (value != null) params.set(name, value);
  }
  return `${path}?${params}`;
}

function issuePart(parent, tag, content) {
  const item = document.createElement(tag);
  item.textContent = content;
  parent.append(item);
  return item;
}

function issueLabel(issue) {
  return `${issue.status === "open" ? "Open" : "Closed"} · ${issue.author} · ${issue.assignee || "Unassigned"}`;
}

function wireIssueForm(form, payload) {
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button");
    if (button.disabled) return;
    button.disabled = true;
    issueStatus.textContent = "";
    try {
      const saved = await api("project-issues", {project_id: Number(issueProject), ...payload()});
      location.href = issueUrl("/project-issues", {id: saved.id});
    } catch (error) {
      issueStatus.textContent = error.message;
      button.disabled = false;
    }
  });
}

async function setupIssues() {
  const {account} = await api("account");
  issueElement("issue-sign-in").hidden = Boolean(account);
  if (!account) return;
  if (!issueProject) throw new Error("Choose a project from the Projects page.");
  const id = issueParams.get("id");
  const status = issueParams.get("status") || "open";
  const filter = issueElement("issue-filter");
  filter.value = status;
  filter.addEventListener("change", () => {
    location.href = issueUrl("/project-issues", {status: filter.value});
  });
  const {project_title, can_write, assignees, issue, issues, comments, next_before, commits, commits_truncated, commits_unavailable} = await api(
    issueUrl("project-issues", {id, status: status === "all" ? undefined : status, before: issueParams.get("before")}));
  issueElement("issue-page-title").textContent = `${project_title} issues`;
  issueElement("issue-project-link").href = `/projects?id=${encodeURIComponent(issueProject)}`;
  const back = issueElement("issue-list-link");
  back.href = issueUrl("/project-issues", {status: issue?.status || status});
  back.hidden = !id && !issueParams.has("before");
  issueElement("issue-filter-label").hidden = Boolean(issue);
  const list = issueElement("issue-list");
  if (issue) {
    issueElement("issue-detail").hidden = false;
    issueElement("issue-title").textContent = `#${issue.id} ${issue.title}`;
    issueElement("issue-meta").textContent = `${issueLabel(issue)} · ${formatTimestamp(issue.created)}`;
    issueElement("issue-body").textContent = issue.body;
    issueElement("issue-list-title").textContent = "Comments";
    const references = issueElement("issue-commits");
    for (const commit of commits || []) {
      const params = new URLSearchParams({id: issueProject, branch: commit.branch, commit: commit.id, view: "diff"});
      issuePart(issuePart(references, "li", ""), "a", `${commit.id.slice(0, 12)} · ${commit.subject}`).href = `/projects?${params}`;
    }
    if (commits_unavailable) {
      issuePart(references, "li", "Commit references are unavailable right now");
    } else if (!commits?.length) {
      issuePart(references, "li", "No references found in recent default-branch commits.");
    }
    issueElement("issue-commit-limit").hidden = !commits_truncated;
    const remove = issueElement("issue-delete");
    remove.hidden = !issue.can_delete;
    remove.addEventListener("click", async () => {
      if (remove.disabled || !window.confirm(`Delete issue “${issue.title}” and hide its comments?`)) return;
      remove.disabled = true;
      try {
        await api("project-issues", {action: "delete", project_id: Number(issueProject),
          id: issue.id, revision: issue.revision});
        location.href = back.href;
      } catch (error) {
        issueStatus.textContent = error.message;
        remove.disabled = false;
      }
    });
    for (const comment of comments) {
      const row = issuePart(list, "li", "");
      row.className = "task-card";
      issuePart(row, "p", `${comment.author} · ${formatTimestamp(comment.created)}`);
      issuePart(row, "p", comment.body).className = "task-description";
    }
    if (!comments.length) issuePart(list, "li", "No comments yet.");
  } else {
    for (const entry of issues) {
      const row = issuePart(list, "li", "");
      row.className = "task-card";
      issuePart(row, "a", `#${entry.id} ${entry.title}`).href = issueUrl("/project-issues", {id: entry.id});
      issuePart(row, "p", issueLabel(entry));
    }
    if (!issues.length) issuePart(list, "li", "No issues match this view.");
  }
  if (next_before) {
    const older = issueElement("issue-older");
    older.href = issueUrl("/project-issues", {id, status, before: next_before});
    older.textContent = issue ? "Older comments" : "Older issues";
    older.hidden = false;
  }
  if (can_write) {
    const fields = issueForm.elements;
    for (const name of assignees) issuePart(fields.assignee, "option", name).value = name;
    // An assignment can outlast project membership. Preserve it until explicitly changed.
    if (issue?.assignee && !assignees.includes(issue.assignee)) {
      issuePart(fields.assignee, "option", `${issue.assignee} (former collaborator)`).value = issue.assignee;
    }
    const edit = issueElement("issue-edit");
    edit.hidden = false;
    if (issue) {
      edit.textContent = "Edit issue";
      issueElement("issue-form-title").textContent = "Edit issue";
      issueElement("issue-edit-status").hidden = false;
      fields.title.value = issue.title;
      fields.body.value = issue.body;
      fields.status.value = issue.status;
      fields.assignee.value = issue.assignee || "";
      issueComment.hidden = false;
      wireIssueForm(issueComment, () => ({action: "comment", id: issue.id, body: issueComment.elements.body.value}));
    }
    edit.addEventListener("click", () => {
      issueForm.hidden = false;
      fields.title.focus();
    });
    issueElement("issue-cancel").addEventListener("click", () => { issueForm.hidden = true; });
    wireIssueForm(issueForm, () => ({
      action: issue ? "edit" : "create", id: issue?.id, revision: issue?.revision,
      title: fields.title.value, body: fields.body.value, status: fields.status.value,
      assignee: fields.assignee.value === issue?.assignee ? undefined : fields.assignee.value || null,
    }));
  }
  issueElement("issue-workspace").hidden = false;
}

setupIssues().catch(error => { issueStatus.textContent = error.message; });
