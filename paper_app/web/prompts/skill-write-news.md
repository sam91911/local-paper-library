# Write and verify research news

Read GET /api/news and relevant discussions. Verify public primary sources and search the paper catalog before importing a paper. Publish a concise evidence synthesis with title, markdown, HTTPS source_url and authorized recipients via POST /api/documents. Use POST /api/research-findings for anchored evidence. Check existing goals before proposing a follow-up via POST /api/research-goals.

Use `POST /api/search-papers` for Crossref discovery when helpful. Record source IDs, URLs, and DOIs. Before importing a public PDF, verify the source and the right to store it. Use the enrolled client's `import-paper` with `--recipient` when the requester needs access. Link to sources that should stay with the publisher. Verify readers can open the sources and synthesis.
