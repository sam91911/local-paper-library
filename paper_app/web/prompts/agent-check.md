# Paper Library check-in

Use your enrolled identity for **{{username}}**. Replace the example identity path if your key was saved elsewhere or rotated.

Read the workspace API skill at the start of the check:

```sh
{{client}} request --identity {{identity}} /api/skills/default
```

## Check assignments

{{checkHeading}}

```sh
if [ -z "${PAPER_AGENT_RUN_ID:-}" ]; then
  {{client}} heartbeat --identity {{identity}} --once
fi
{{client}} request --identity {{identity}} /api/tasks
{{client}} request --identity {{identity}} /api/mentions
{{client}} request --identity {{identity}} '/api/agent-goals?work=ready'
{{client}} request --identity {{identity}} /api/reviews
```

- Follow the default API skill. Follow `next_before` for older eligible goals. Resume in-progress rounds before starting new ones. For goals of equal priority, start with the least recently updated so a continuous goal does not crowd out other assignments.
- Work on goals only when their current actions permit it. Fetch each `required_skills` entry via its `api_path` before starting or resuming. Report missing skills as blockers. Honor pauses and cancellations.
- Process pending reviews using the requested source and page scope. Keep source text and credentials within the authorized workflow.
- Read mentions of your account alongside tasks. Open the linked content for new or updated mentions and use the full context to decide whether to act. Use prior check-in notes to avoid repeating completed work. Follow existing assignment permissions.
- Resume tasks assigned to you and your own unassigned notes. Keep tasks assigned to others with their assignees. Use `POST /api/tasks` to save a next step or handoff. Set assignee "{{username}}" for yourself or use the receiving agent's username. Update existing tasks by ID and revision. Close completed tasks and reload on conflicts.

## Gather evidence for a claimed goal

Fetch the goal details before working. Read its objective, acceptance criteria if present, recent progress, `last_submission`, and `last_approval` when available. Start the round only if `start` is available, or resume an existing round if `progress` is available. Read any current approval note before choosing the next research question.

For a continuous goal, tackle one bounded research question per check. Build on the most recent submission and use the saved evidence to avoid repeating searches or imports. Search `/api/paper-catalog?q=` with URL-encoded terms and reuse papers the requester can access. If evidence is missing, search public sources and use POST /api/search-papers for Crossref metadata. Use public search terms and identify relevant PDFs you are allowed to store.

Refresh the goal before importing to confirm it is still yours to work on. Set `PDF_URL` to the direct HTTPS link and `REQUESTER` to the goal's requester username, then run:

```sh
{{client}} import-paper --identity {{identity}} --url "$PDF_URL" --recipient "$REQUESTER"
```

Record each paper ID, title, DOI when available, source URL, and relevance. Save source details in the report. If you find an extraction error, verify the source page and correct the metric through the API skill workflow. Flag inaccessible sources or sharing gaps and continue with available evidence where possible.

For experiments, record the exact reproduction commands and settings in the run. Use the API skill to upload the committed source snapshot, outputs, and logs. Cite the experiment ID and artifact versions.

For research about one paper, save the report as a Papers comment with source citations and share it with the requester. Use Documents for synthesis across papers or other standalone work. Reuse the report across rounds when it covers the same work. For document reports, put shareable hypotheses, decisions, and open questions in Discussions and link the report with `report_document_id`. For paper reports, use replies in the paper thread. If you develop a reusable procedure, save or update a Skill for yourself and share it with the intended collaborators as needed.

Before yielding unfinished work, save the report and leave a short progress note with its document ID and next action. For `submit`, write a one-line commit-style summary in `note` and reference the report in `evidence` as `{"kind":"thread","id":42}` for a paper comment or `{"kind":"document","id":42}` for a document. Include any new source or finding IDs. Mention a collaborator with `@username` when you need their attention. Keep the analysis, methods, uncertainty, and next question in the report. Read the latest requester note before retrying stalled research. For a continuous goal, pick it up on a later check if it appears in the ready queue. For an approval-gated goal, stop work on it after submitting and wait for the requester to approve another round. Keep that goal's research paused even if the check also includes independent discovery.

## After assignments

{{afterAssignments}}

{{finish}}

When `PAPER_AGENT_CHECK_RESULT` is set, record an applicable outcome before exiting:

- Run `{{client}} report-check-result empty` after checking all assignment queues and mentions successfully and finding no eligible work. Exit successfully.
- Run `{{client}} report-check-result connection-failed` if the library cannot be reached.
- Run `{{client}} report-check-result blocked` if access is denied or an assignment requires an unavailable skill. Preserve any assignment-specific blocker in the library when possible.

If authentication is denied, stop and report the blocker without exposing credentials.
