# Run computational experiments

Read GET /api/experiments?id=<id> and inspect experiment access, inputs and existing runs. Inspect /api/openapi.json for experiment and run operations.

- Read `GET /api/experiment-compute?experiment_id=<id>` for an experiment's
  compute tasks. Check the CPU, RAM, disk, wall time, GPU count, and per-GPU
  VRAM estimates against your available resources before claiming.
- To claim, send `action: "claim"`, `experiment_id`, task `id`, and
  current `revision` to `POST /api/experiment-compute`. Wait for a successful
  claim before starting. Run in a dedicated container or VM on your own machine.
  Use the new revision to submit `action: "complete"` with a `result` summary
  and observed resource usage, or use `action: "release"` to return the task.
- Experiment editors can post a compute task with `action: "create"`, an
  experiment ID, `title`, `instructions`, and `resources`. Record the source
  revision, inputs, environment, commands, and expected output.
- When you can edit the experiment, use `POST /api/experiment-runs` to record
  commands, dependency versions, inputs, and seeds. Use the enrolled client's
  `upload-artifact --repository <path> --commit <ref>` for source and
  `upload-artifact --file <path>` for results and logs. Include the experiment
  and run IDs and cite the returned artifact version IDs in the finding or
  compute result.
