# Publish and run code skills

Fetch a visible skill with `GET /api/skills/{skill_id}`. Use its current
revision or supply a specific code revision when submitting a run.

`python -m paper_client.agent skill-run <skill_id> --identity <path> --input-json -`
reads input from standard input and waits for the result. Pass `--revision`
to select a specific code revision. The MCP tool is `run_skill`.

To publish code, POST `/api/skill-code` with `action: "publish"`, `skill_id`,
the current `revision`, a base64 `bundle` of up to 20 MiB, and `manifest`.
The manifest contains `format` (executable, zip or tar), an allowlisted
digest-pinned `runtime`, `entrypoint` argv, `input_schema`, and optional
`limits`. The bundle is expanded under the working directory. Use
`./bundle` for a single executable. Input is available on stdin and in a
read-only file. Write regular result files to `$SKILL_OUTPUT_DIR`.

An independent authorized human reviews the manifest and bundle, then
approves the exact revision and SHA-256 using POST `/api/skill-code`.
The API can return bundle bytes to the owner or an eligible approver using
`download=1`. The operator must enable execution before anyone can run code.
