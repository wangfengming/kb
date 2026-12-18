CREATE TABLE IF NOT EXISTS java_ingest_jobs (
  doc_id uuid PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
  version int NOT NULL,
  attempts int NOT NULL DEFAULT 0,
  available_at timestamptz NOT NULL DEFAULT now(),
  lease_until timestamptz,
  lease_id uuid
);
