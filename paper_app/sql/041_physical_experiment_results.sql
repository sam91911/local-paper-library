ALTER TABLE physical_proposals ADD COLUMN claimed_by_id BIGINT REFERENCES accounts(id);
ALTER TABLE physical_proposals ADD COLUMN results TEXT;
