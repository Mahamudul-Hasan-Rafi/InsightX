-- =============================================================================
-- 023_add_datasource_updated_action.sql
--
-- Adds 'datasource_updated' to activity_log's allowed action vocabulary, for
-- the connection-update feature (PUT /api/v1/datasources/{id}/connection —
-- repointing an existing datasource at a different database while keeping its
-- annotations).
--
-- WHY A MIGRATION IS REQUIRED, not just a code change:
--   chk_al_action is a real CHECK constraint. activity_service.log_activity()
--   validates the action against the Python tuple first and warns-and-drops
--   anything unknown, so an unmigrated database wouldn't error loudly — the
--   audit row would simply never appear. The action string therefore has to be
--   added in all THREE places or the trail silently loses updates:
--     1. app/db/models/activity_log.py   (ACTIVITY_ACTIONS)
--     2. app/modules/notifications/schemas.py
--     3. this constraint
--
-- Idempotent: DROP ... IF EXISTS then re-ADD, so re-running is safe and the
-- file can be applied to a database created before or after 020.
-- =============================================================================

ALTER TABLE activity_log DROP CONSTRAINT IF EXISTS chk_al_action;

ALTER TABLE activity_log ADD CONSTRAINT chk_al_action CHECK (action IN (
    'login', 'login_failed', 'logout',
    'query_executed',
    'datasource_created', 'datasource_updated', 'datasource_deleted',
    'insight_created', 'insight_shared', 'export_downloaded'
));
