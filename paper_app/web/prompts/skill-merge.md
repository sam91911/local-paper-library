# Merge project branches

Fetch GET /api/projects?id=<id>. Verify write access, the exact approved source and target tips, and authorization to publish to the target. If a tip differs from the request, report the change before merging. Merge in a clean checkout, resolve conflicts, verify ancestry and run relevant tests. Use a regular Git push and confirm the remote target tip. Record the SHA and checks in a project Log. Close the merge task after verification.
