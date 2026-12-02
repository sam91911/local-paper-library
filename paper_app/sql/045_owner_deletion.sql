ALTER TABLE documents ADD COLUMN deleted_at TEXT;
ALTER TABLE tasks ADD COLUMN deleted_at TEXT;
ALTER TABLE activity_logs ADD COLUMN deleted_at TEXT;
ALTER TABLE project_issues ADD COLUMN deleted_at TEXT;
ALTER TABLE physical_proposals ADD COLUMN deleted_at TEXT;
