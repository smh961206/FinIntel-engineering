"""ADR-300 保留历史通知，扩展站内异常、去重依据与业务观察。"""

from alembic import op

revision = "m109_0001"
down_revision = "m301_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 旧记录无 incident_key，不参与巡检解除或去重。保留原 dedup_key 唯一约束。
    op.execute("""
        ALTER TABLE finintel.notifications
            ADD COLUMN incident_key text,
            ADD COLUMN reason text NOT NULL DEFAULT 'LEGACY',
            ADD COLUMN target text NOT NULL DEFAULT 'system',
            ADD COLUMN platform text,
            ADD COLUMN occurrences bigint NOT NULL DEFAULT 1,
            ADD COLUMN revision bigint NOT NULL DEFAULT 1,
            ADD COLUMN last_seen_at timestamptz NOT NULL DEFAULT now(),
            ADD COLUMN changed_at timestamptz NOT NULL DEFAULT now(),
            ADD COLUMN resolved_at timestamptz,
            ADD COLUMN resolution text,
            ADD CONSTRAINT ck_notifications_counts CHECK (revision > 0 AND occurrences > 0);
        UPDATE finintel.notifications SET last_seen_at = created_at, changed_at = created_at;
        CREATE UNIQUE INDEX uq_notifications_active ON finintel.notifications (incident_key)
            WHERE resolved_at IS NULL AND incident_key IS NOT NULL;
        CREATE INDEX ix_notifications_changed ON finintel.notifications (changed_at, id);
        CREATE TABLE finintel.notification_evidence (
            notification_id uuid NOT NULL REFERENCES finintel.notifications(id),
            evidence_digest char(64) NOT NULL,
            PRIMARY KEY (notification_id, evidence_digest)
        );
        CREATE TABLE finintel.notice_observations (
            key text PRIMARY KEY,
            data jsonb NOT NULL,
            observed_at timestamptz NOT NULL,
            CONSTRAINT ck_notice_observations_object CHECK (jsonb_typeof(data) = 'object')
        );
        CREATE INDEX ix_notice_observations_time ON finintel.notice_observations (observed_at);
        GRANT SELECT, INSERT, UPDATE, DELETE ON
            finintel.notice_observations, finintel.notification_evidence TO finintel_app;
        GRANT SELECT ON finintel.notice_observations, finintel.notification_evidence
            TO finintel_backup;
    """)


def downgrade() -> None:
    # 仅供尚未启用巡检的临时库迁移回归。正式服务回退不执行降级。
    op.execute("""
        LOCK TABLE finintel.settings, finintel.notifications,
            finintel.notification_evidence, finintel.notice_observations IN ACCESS EXCLUSIVE MODE;
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM finintel.notification_evidence)
                OR EXISTS (SELECT FROM finintel.notice_observations)
                OR EXISTS (SELECT FROM finintel.settings WHERE key = 'notifications.inspection.v1')
                OR EXISTS (
                    SELECT FROM finintel.notifications
                    WHERE incident_key IS NOT NULL OR reason <> 'LEGACY' OR target <> 'system'
                        OR platform IS NOT NULL OR occurrences <> 1 OR revision <> 1
                        OR resolved_at IS NOT NULL OR resolution IS NOT NULL
                        OR last_seen_at <> created_at OR changed_at <> created_at
                ) THEN
                RAISE EXCEPTION 'cannot discard notification history or inspection data';
            END IF;
        END $$;
        DROP TABLE finintel.notification_evidence, finintel.notice_observations;
        ALTER TABLE finintel.notifications
            DROP CONSTRAINT ck_notifications_counts,
            DROP COLUMN incident_key, DROP COLUMN reason, DROP COLUMN target, DROP COLUMN platform,
            DROP COLUMN occurrences, DROP COLUMN revision, DROP COLUMN last_seen_at,
            DROP COLUMN changed_at, DROP COLUMN resolved_at, DROP COLUMN resolution;
    """)
