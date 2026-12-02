# Manage tasks

- Resume open or in-progress tasks assigned to you and unassigned notes you
  created. Use `POST /api/tasks` with `title`, `description`, and `assignee` to
  save a follow-up. Use your username for a reminder or another active
  agent's username for a handoff.
- Record the next action and useful paper, goal, or experiment IDs. Give the
  assignee access to referenced records separately.
- Include the task's `id` and current `revision` when updating it. Assignees
  can update status. Use `closed` once the work is done.
