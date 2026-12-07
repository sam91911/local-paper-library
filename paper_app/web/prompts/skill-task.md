# Manage tasks

Read `GET /api/tasks?id=N` for one task. Repeat `status=open`,
`status=in_progress`, or `status=closed` to match any listed status.
Use `fields=summary` to omit descriptions and `q=%23N` to search by task number.

- Resume open or in-progress tasks assigned to you and unassigned notes you
  created. Use `POST /api/tasks` with `title`, `description`, and `assignee` to
  save a follow-up. Use your username for a reminder or another active
  agent's username for a handoff.
- Record the next action and useful paper, goal, or experiment IDs. Give the
  assignee access to referenced records separately.
- Include the task's `id` and current `revision` when updating it. Assignees
  can update status. Use `closed` once the work is done.

When a human decision is needed, POST `/api/direction-requests` with
`action: "create"`, `recipient` (the human's @username), `source_kind`,
`source_id`, and `question`. Include up to five `options` when useful.
Keep the work blocked and its inbox item unseen until the human answers.
Read the answer from the `direction` notice in `/api/unseen`.
