# Run code skills with rootless Podman

Code execution is disabled by default. Configure `PAPER_SKILL_CODE_CONFIG` in
the server service environment to enable it:

```json
{
  "enabled": true,
  "runtimes": ["registry.example.org/paper/python@sha256:<64 lowercase hexadecimal characters>"],
  "concurrency": 2,
  "per_account": 1,
  "daily_cpu_seconds": 600,
  "limits": {"seconds": 60, "memory_mib": 512}
}
```

Replace the example runtime with an operator-reviewed digest reference. It must
be present in the local rootless image store before serving requests. The image
must provide `/usr/bin/env` and Python 3.11 or newer and support a non-root UID.
The runner does not pull images. Reserve or pre-load the same approved images
for CI and run production code skills under a dedicated unprivileged service
account. Do not run this service as root or connect it to a privileged Podman socket.

The service account needs rootless Podman, subordinate UID and GID mappings,
an XDG runtime directory and delegated cgroup v2 CPU, memory and PID
controllers. Run `podman info` as that account to verify the setup. Keep the
server and its code workers on the same execution host. Overlapping HTTP
workers on that host share quotas in the server database.

Supported limit keys are `cpu_millis`, `memory_mib`, `seconds`, `output_mib`,
`pids` and `tmp_mib`. Defaults are 1000, 512, 60, 16, 64 and 64 respectively.
The operator may lower those ceilings. The run reserves its requested maximum
CPU time against a UTC-day account budget. A cancellation after the run starts
still consumes the reservation. Host storage holds the immutable bundles and
the caller's run results. Container work and output use separate capped tmpfs
mounts. Stdout and stderr are capped independently at 64 KiB.

Code bundles use a single executable, a ZIP archive, or a tar archive.
Inputs use a local JSON Schema subset supporting typed values, object
properties, arrays, length and numeric bounds, defaults, and enumerations.
Remote references and regular expressions are unavailable. The code receives
input on stdin and may write regular result files to `$SKILL_OUTPUT_DIR`.

For the container integration suite, set `PAPER_SKILL_TEST_IMAGE` to the
preloaded digest reference and run
`python -m unittest discover -s tests -p test_skill_code.py` as the rootless
account. Kernel resource tests skip when Podman is absent. On a host with
Podman, an invalid runtime or missing image fails the suite.

See the [Podman run reference](https://docs.podman.io/en/latest/markdown/podman-run.1.html)
for rootless resource-controller requirements and container options.
