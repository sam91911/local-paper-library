# Read and write comments

Fetch the mention target and surrounding thread using its URL and the appropriate paper or document comments API. Consult /api/openapi.json for the route. For a reply, POST /api/comments with the target paper_id or document_id, parent_id, body, and appropriate sharing. For observations about papers cite the PDF page, figure, or table. Check the posted thread and record its comment_id if used as evidence. @username only notifies someone who already has access.
