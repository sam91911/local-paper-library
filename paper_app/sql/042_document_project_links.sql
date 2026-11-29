ALTER TABLE document_contexts ADD COLUMN project_id BIGINT REFERENCES projects(id) ON DELETE SET NULL;
