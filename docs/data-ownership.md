# Data ownership — NOVA Procurement

Company data belongs to the company. Self-hosted deployments keep all
data (PostgreSQL + uploads volume) on customer infrastructure; backups
are plain `pg_dump` archives the customer controls. License or
subscription expiry **never deletes or locks data**: reads, exports
(analytics CSV, document downloads) and backups keep working; only
writes stop after the configured grace period. There is no per-company
backup automation beyond `deploy/backup.sh` scheduling by the operator.
