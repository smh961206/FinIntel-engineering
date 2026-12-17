"""ADR-041：限制在专用角色的授权提交操作。"""

from alembic import op

revision = "m101_0003"
down_revision = "m101_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION finintel.commit_platform_auth(
            p_platform text, p_scan uuid, p_id uuid, p_old bytea, p_new bytea, p_key text
        ) RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            v_cursor bigint;
            v_operation text;
        BEGIN
            IF p_platform IS NULL OR p_platform NOT IN ('bilibili','douyin') THEN
                RETURN false;
            END IF;
            PERFORM pg_advisory_xact_lock(hashtext('finintel.scan.' || p_platform));
            IF p_scan IS NULL THEN
                IF p_new IS NOT NULL OR p_key IS NOT NULL THEN RETURN false; END IF;
                IF p_id IS NULL THEN
                    IF EXISTS (SELECT FROM finintel.platform_credentials
                               WHERE platform=p_platform AND revoked_at IS NULL) THEN
                        RETURN false;
                    END IF;
                ELSE
                    UPDATE finintel.platform_credentials
                    SET state='REVOKED', revoked_at=clock_timestamp()
                    WHERE platform=p_platform AND id=p_id AND ciphertext=p_old
                      AND revoked_at IS NULL;
                    IF NOT FOUND THEN RETURN false; END IF;
                END IF;
                UPDATE finintel.auth_sessions SET state='cancelled'
                WHERE platform=p_platform AND state IN ('pending','scanned');
                v_operation := 'credential.revoked';
            ELSE
                IF p_id IS NULL OR p_new IS NULL OR octet_length(p_new)=0
                    OR p_key IS NULL OR length(p_key)=0 THEN RETURN false; END IF;
                PERFORM FROM finintel.auth_sessions
                WHERE id=p_scan AND platform=p_platform AND state='scanned'
                    AND expires_at>clock_timestamp() FOR UPDATE;
                IF NOT FOUND THEN RETURN false; END IF;
                IF p_old IS NULL THEN
                    INSERT INTO finintel.platform_credentials
                        (id, platform, ciphertext, key_id, state, checked_at)
                    VALUES (p_id,p_platform,p_new,p_key,'VALID',clock_timestamp())
                    ON CONFLICT (platform) WHERE revoked_at IS NULL DO NOTHING;
                ELSE
                    UPDATE finintel.platform_credentials
                    SET ciphertext=p_new,key_id=p_key,state='VALID',checked_at=clock_timestamp()
                    WHERE id=p_id AND platform=p_platform AND ciphertext=p_old
                        AND revoked_at IS NULL;
                END IF;
                IF NOT FOUND THEN RETURN false; END IF;
                UPDATE finintel.auth_sessions SET state='confirmed',credential_id=p_id
                WHERE id=p_scan AND expires_at>clock_timestamp();
                IF NOT FOUND THEN RAISE EXCEPTION 'scan expired'; END IF;
                v_operation := 'credential.confirmed';
            END IF;
            INSERT INTO finintel.audit_log(actor,operation,object_id,changes)
            VALUES ('collector',v_operation,p_id,jsonb_build_object('platform',p_platform));
            IF p_id IS NOT NULL THEN
                UPDATE finintel.event_cursor SET last_id=last_id+1
                WHERE singleton RETURNING last_id INTO STRICT v_cursor;
                INSERT INTO finintel.domain_events(event_id,topic,object_id,payload)
                VALUES (v_cursor,'auth.updated',p_id,jsonb_build_object(
                    'resource_id',p_id,'revision',NULL,'version_id',NULL));
            END IF;
            RETURN true;
        END $$;
        REVOKE ALL ON FUNCTION finintel.commit_platform_auth FROM PUBLIC,
            finintel_app,finintel_backup;
        GRANT EXECUTE ON FUNCTION finintel.commit_platform_auth TO finintel_collector;
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION finintel.commit_platform_auth(text,uuid,uuid,bytea,bytea,text)")
