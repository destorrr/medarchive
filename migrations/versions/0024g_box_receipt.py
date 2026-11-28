"""I05 allow ordinary box receipt without mutating the manifest identity."""
from alembic import op

revision = "0024g_box_receipt"
down_revision = "0024f_audit_history"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE OR REPLACE FUNCTION medarchive_guard_manifest_mutation()
    RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        sid uuid;
        shipment_status text;
    BEGIN
        sid := CASE WHEN TG_OP = 'DELETE' THEN OLD.shipment_id ELSE NEW.shipment_id END;
        SELECT status INTO shipment_status FROM shipments WHERE id = sid FOR UPDATE;
        IF TG_TABLE_NAME = 'shipment_boxes' AND TG_OP = 'UPDATE' THEN
            IF shipment_status = 'in_transit'
               AND OLD.shipment_id = NEW.shipment_id AND OLD.box_id = NEW.box_id
               AND OLD.received_at IS NULL AND OLD.received_by IS NULL
               AND NEW.received_at IS NOT NULL AND NEW.received_by IS NOT NULL
               AND EXISTS (
                   SELECT 1 FROM shipments s JOIN locations dst ON dst.id = s.to_location_id
                   JOIN locations src ON src.id = s.from_location_id
                   JOIN users u ON u.id = NEW.received_by
                   WHERE s.id = sid AND dst.kind = 'archive'
                     AND src.kind IN ('branch','central_office')
                     AND NEW.received_at >= s.handed_over_at
                     AND u.role = 'archive' AND u.is_active
               ) THEN RETURN NEW; END IF;
        END IF;
        IF shipment_status IS NULL OR shipment_status <> 'draft' THEN
            RAISE EXCEPTION 'Состав отправления можно менять только в черновике'
                USING ERRCODE = '23514';
        END IF;
        IF TG_OP = 'UPDATE' AND OLD.shipment_id IS DISTINCT FROM NEW.shipment_id THEN
            SELECT status INTO shipment_status FROM shipments WHERE id = OLD.shipment_id FOR UPDATE;
            IF shipment_status IS DISTINCT FROM 'draft' THEN
                RAISE EXCEPTION 'Нельзя переносить позицию из переданного отправления'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END;
    $$;
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION medarchive_assert_shipment_consistency()
    RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        sid uuid;
        shipment_status text;
        target_id uuid;
        source_kind text;
        target_kind text;
    BEGIN
        IF TG_TABLE_NAME = 'shipments' THEN
            sid := CASE WHEN TG_OP = 'DELETE' THEN OLD.id ELSE NEW.id END;
        ELSIF TG_TABLE_NAME IN ('shipment_boxes', 'shipment_cards') THEN
            sid := CASE WHEN TG_OP = 'DELETE' THEN OLD.shipment_id ELSE NEW.shipment_id END;
        ELSIF TG_TABLE_NAME = 'boxes' THEN
            sid := COALESCE(NEW.current_shipment_id, OLD.current_shipment_id);
        ELSE
            sid := COALESCE(NEW.current_shipment_id, OLD.current_shipment_id);
        END IF;
        IF sid IS NULL THEN RETURN NULL; END IF;

        SELECT s.status, s.to_location_id, src.kind, dst.kind
          INTO shipment_status, target_id, source_kind, target_kind
          FROM shipments s
          JOIN locations src ON src.id = s.from_location_id
          JOIN locations dst ON dst.id = s.to_location_id
         WHERE s.id = sid;
        IF shipment_status IS NULL OR shipment_status = 'draft' OR shipment_status = 'cancelled' THEN
            RETURN NULL;
        END IF;

        IF shipment_status IN ('in_transit', 'exception') THEN
            IF NOT EXISTS (SELECT 1 FROM shipment_boxes WHERE shipment_id = sid)
               AND NOT EXISTS (SELECT 1 FROM shipment_cards WHERE shipment_id = sid) THEN
                RAISE EXCEPTION 'Переданное отправление не может быть пустым'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1 FROM shipment_boxes sb
                JOIN boxes b ON b.id = sb.box_id
                WHERE sb.shipment_id = sid
                  AND ((sb.received_at IS NULL AND
                        (b.current_shipment_id IS DISTINCT FROM sid OR b.current_location_id IS NOT NULL
                         OR b.status <> 'active'))
                    OR (sb.received_at IS NOT NULL AND
                        (b.current_shipment_id IS NOT NULL OR b.current_location_id IS DISTINCT FROM target_id)))
            ) THEN
                RAISE EXCEPTION 'Местонахождение коробки не соответствует отправлению'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1 FROM shipment_boxes sb
                WHERE sb.shipment_id = sid
                  AND NOT EXISTS (
                    SELECT 1 FROM box_cycles bc
                    JOIN box_card_memberships m ON m.box_cycle_id = bc.id
                    WHERE bc.box_id = sb.box_id AND bc.ended_at IS NULL AND m.removed_at IS NULL
                  )
            ) THEN
                RAISE EXCEPTION 'В отправлении есть пустая коробка'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1
                FROM shipment_boxes sb
                JOIN box_cycles bc ON bc.box_id = sb.box_id AND bc.ended_at IS NULL
                JOIN box_card_memberships m ON m.box_cycle_id = bc.id AND m.removed_at IS NULL
                LEFT JOIN shipment_cards sc
                  ON sc.shipment_id = sid AND sc.card_id = m.card_id AND sc.box_id = sb.box_id
                WHERE sb.shipment_id = sid AND sc.card_id IS NULL
            ) THEN
                RAISE EXCEPTION 'В манифесте отсутствует карта из отправляемой коробки'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1 FROM shipment_cards sc
                JOIN cards c ON c.id = sc.card_id
                WHERE sc.shipment_id = sid
                  AND ((NOT EXISTS (SELECT 1 FROM shipment_boxes sb
                        WHERE sb.shipment_id = sid AND sb.box_id = sc.box_id AND sb.received_at IS NOT NULL)
                       AND (c.current_shipment_id IS DISTINCT FROM sid OR c.current_location_id IS NOT NULL))
                    OR (EXISTS (SELECT 1 FROM shipment_boxes sb
                        WHERE sb.shipment_id = sid AND sb.box_id = sc.box_id AND sb.received_at IS NOT NULL)
                       AND (c.current_shipment_id IS NOT NULL OR c.current_location_id IS DISTINCT FROM target_id)))
            ) THEN
                RAISE EXCEPTION 'Местонахождение карты не соответствует отправлению'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1 FROM shipment_cards sc
                WHERE sc.shipment_id = sid AND (
                    (sc.box_id IS NULL AND EXISTS (
                        SELECT 1 FROM box_card_memberships m
                        JOIN box_cycles bc ON bc.id = m.box_cycle_id
                        WHERE m.card_id = sc.card_id AND m.removed_at IS NULL AND bc.ended_at IS NULL
                    ))
                    OR
                    (sc.box_id IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM box_card_memberships m
                        JOIN box_cycles bc ON bc.id = m.box_cycle_id
                        WHERE m.card_id = sc.card_id AND m.removed_at IS NULL
                          AND bc.ended_at IS NULL AND bc.box_id = sc.box_id
                    ))
                )
            ) THEN
                RAISE EXCEPTION 'Карта указана в манифесте не в соответствии с активным составом коробки'
                    USING ERRCODE = '23514';
            END IF;
            IF source_kind = 'archive' AND target_kind = 'central_office' AND EXISTS (
                SELECT 1 FROM shipment_cards sc
                LEFT JOIN archive_requests ar
                  ON ar.card_id = sc.card_id
                 AND ar.fulfillment_shipment_id = sid
                 AND ar.status = 'in_progress'
                WHERE sc.shipment_id = sid AND ar.id IS NULL
            ) THEN
                RAISE EXCEPTION 'Для каждой карты из архива нужна заявка ЦО, связанная с этим отправлением'
                    USING ERRCODE = '23514';
            END IF;
        ELSIF shipment_status = 'received' THEN
            IF NOT EXISTS (SELECT 1 FROM shipment_boxes WHERE shipment_id = sid)
               AND NOT EXISTS (SELECT 1 FROM shipment_cards WHERE shipment_id = sid) THEN
                RAISE EXCEPTION 'Нельзя принять пустое отправление'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1 FROM shipment_boxes sb JOIN boxes b ON b.id = sb.box_id
                WHERE sb.shipment_id = sid
                  AND (b.current_location_id IS DISTINCT FROM target_id OR b.current_shipment_id IS NOT NULL)
            ) OR EXISTS (
                SELECT 1 FROM shipment_cards sc JOIN cards c ON c.id = sc.card_id
                WHERE sc.shipment_id = sid
                  AND (c.current_location_id IS DISTINCT FROM target_id OR c.current_shipment_id IS NOT NULL)
            ) THEN
                RAISE EXCEPTION 'Приёмка должна переместить весь состав в локацию получателя'
                    USING ERRCODE = '23514';
            END IF;
            IF source_kind = 'archive' AND target_kind = 'central_office' AND EXISTS (
                SELECT 1 FROM shipment_cards sc
                LEFT JOIN archive_requests ar
                  ON ar.card_id = sc.card_id
                 AND ar.fulfillment_shipment_id = sid
                 AND ar.status = 'completed'
                WHERE sc.shipment_id = sid AND ar.id IS NULL
            ) THEN
                RAISE EXCEPTION 'Заявка ЦО должна завершиться вместе с приёмкой отправления'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        RETURN NULL;
    END;
    $$;
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION medarchive_guard_previous_shipment_pointer()
    RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        previous_shipment_id uuid;
        previous_status text;
    BEGIN
        IF TG_OP <> 'UPDATE' THEN
            RETURN NULL;
        END IF;

        IF TG_TABLE_NAME = 'cards' THEN
            IF OLD.current_shipment_id IS NULL
               OR OLD.current_shipment_id IS NOT DISTINCT FROM NEW.current_shipment_id THEN
                RETURN NULL;
            END IF;
            previous_shipment_id := OLD.current_shipment_id;
        ELSE
            IF OLD.current_shipment_id IS NULL
               OR OLD.current_shipment_id IS NOT DISTINCT FROM NEW.current_shipment_id THEN
                RETURN NULL;
            END IF;
            previous_shipment_id := OLD.current_shipment_id;
        END IF;

        SELECT status INTO previous_status
        FROM shipments
        WHERE id = previous_shipment_id;

        IF previous_status = 'in_transit' AND NEW.current_shipment_id IS NULL THEN
            IF TG_TABLE_NAME = 'boxes' THEN
                IF EXISTS (SELECT 1 FROM shipment_boxes sb WHERE sb.shipment_id = previous_shipment_id
                           AND sb.box_id = OLD.id AND sb.received_at IS NOT NULL) THEN RETURN NULL; END IF;
            ELSE
                IF EXISTS (SELECT 1 FROM shipment_cards sc JOIN shipment_boxes sb
                           ON sb.shipment_id = sc.shipment_id AND sb.box_id = sc.box_id
                           WHERE sc.shipment_id = previous_shipment_id AND sc.card_id = OLD.id
                             AND sb.received_at IS NOT NULL) THEN RETURN NULL; END IF;
            END IF;
        END IF;
        IF previous_status IS DISTINCT FROM 'received' THEN
            RAISE EXCEPTION
                'Нельзя изменить местонахождение объекта до приёмки предыдущего отправления'
                USING ERRCODE = '23514';
        END IF;

        RETURN NULL;
    END;
    $$;
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM shipment_boxes WHERE received_at IS NOT NULL) THEN
                RAISE EXCEPTION 'Cannot downgrade populated per-box receipts';
            END IF;
        END $$;
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION medarchive_guard_manifest_mutation()
    RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        sid uuid;
        shipment_status text;
    BEGIN
        sid := CASE WHEN TG_OP = 'DELETE' THEN OLD.shipment_id ELSE NEW.shipment_id END;
        SELECT status INTO shipment_status FROM shipments WHERE id = sid FOR UPDATE;
        IF shipment_status IS NULL OR shipment_status <> 'draft' THEN
            RAISE EXCEPTION 'Состав отправления можно менять только в черновике'
                USING ERRCODE = '23514';
        END IF;
        IF TG_OP = 'UPDATE' AND OLD.shipment_id IS DISTINCT FROM NEW.shipment_id THEN
            SELECT status INTO shipment_status FROM shipments WHERE id = OLD.shipment_id FOR UPDATE;
            IF shipment_status IS DISTINCT FROM 'draft' THEN
                RAISE EXCEPTION 'Нельзя переносить позицию из переданного отправления'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END;
    $$;
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION medarchive_assert_shipment_consistency()
    RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        sid uuid;
        shipment_status text;
        target_id uuid;
        source_kind text;
        target_kind text;
    BEGIN
        IF TG_TABLE_NAME = 'shipments' THEN
            sid := CASE WHEN TG_OP = 'DELETE' THEN OLD.id ELSE NEW.id END;
        ELSIF TG_TABLE_NAME IN ('shipment_boxes', 'shipment_cards') THEN
            sid := CASE WHEN TG_OP = 'DELETE' THEN OLD.shipment_id ELSE NEW.shipment_id END;
        ELSIF TG_TABLE_NAME = 'boxes' THEN
            sid := COALESCE(NEW.current_shipment_id, OLD.current_shipment_id);
        ELSE
            sid := COALESCE(NEW.current_shipment_id, OLD.current_shipment_id);
        END IF;
        IF sid IS NULL THEN RETURN NULL; END IF;

        SELECT s.status, s.to_location_id, src.kind, dst.kind
          INTO shipment_status, target_id, source_kind, target_kind
          FROM shipments s
          JOIN locations src ON src.id = s.from_location_id
          JOIN locations dst ON dst.id = s.to_location_id
         WHERE s.id = sid;
        IF shipment_status IS NULL OR shipment_status = 'draft' OR shipment_status = 'cancelled' THEN
            RETURN NULL;
        END IF;

        IF shipment_status IN ('in_transit', 'exception') THEN
            IF NOT EXISTS (SELECT 1 FROM shipment_boxes WHERE shipment_id = sid)
               AND NOT EXISTS (SELECT 1 FROM shipment_cards WHERE shipment_id = sid) THEN
                RAISE EXCEPTION 'Переданное отправление не может быть пустым'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1 FROM shipment_boxes sb
                JOIN boxes b ON b.id = sb.box_id
                WHERE sb.shipment_id = sid
                  AND (b.current_shipment_id IS DISTINCT FROM sid OR b.current_location_id IS NOT NULL
                       OR b.status <> 'active')
            ) THEN
                RAISE EXCEPTION 'Местонахождение коробки не соответствует отправлению'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1 FROM shipment_boxes sb
                WHERE sb.shipment_id = sid
                  AND NOT EXISTS (
                    SELECT 1 FROM box_cycles bc
                    JOIN box_card_memberships m ON m.box_cycle_id = bc.id
                    WHERE bc.box_id = sb.box_id AND bc.ended_at IS NULL AND m.removed_at IS NULL
                  )
            ) THEN
                RAISE EXCEPTION 'В отправлении есть пустая коробка'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1
                FROM shipment_boxes sb
                JOIN box_cycles bc ON bc.box_id = sb.box_id AND bc.ended_at IS NULL
                JOIN box_card_memberships m ON m.box_cycle_id = bc.id AND m.removed_at IS NULL
                LEFT JOIN shipment_cards sc
                  ON sc.shipment_id = sid AND sc.card_id = m.card_id AND sc.box_id = sb.box_id
                WHERE sb.shipment_id = sid AND sc.card_id IS NULL
            ) THEN
                RAISE EXCEPTION 'В манифесте отсутствует карта из отправляемой коробки'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1 FROM shipment_cards sc
                JOIN cards c ON c.id = sc.card_id
                WHERE sc.shipment_id = sid
                  AND (c.current_shipment_id IS DISTINCT FROM sid OR c.current_location_id IS NOT NULL)
            ) THEN
                RAISE EXCEPTION 'Местонахождение карты не соответствует отправлению'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1 FROM shipment_cards sc
                WHERE sc.shipment_id = sid AND (
                    (sc.box_id IS NULL AND EXISTS (
                        SELECT 1 FROM box_card_memberships m
                        JOIN box_cycles bc ON bc.id = m.box_cycle_id
                        WHERE m.card_id = sc.card_id AND m.removed_at IS NULL AND bc.ended_at IS NULL
                    ))
                    OR
                    (sc.box_id IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM box_card_memberships m
                        JOIN box_cycles bc ON bc.id = m.box_cycle_id
                        WHERE m.card_id = sc.card_id AND m.removed_at IS NULL
                          AND bc.ended_at IS NULL AND bc.box_id = sc.box_id
                    ))
                )
            ) THEN
                RAISE EXCEPTION 'Карта указана в манифесте не в соответствии с активным составом коробки'
                    USING ERRCODE = '23514';
            END IF;
            IF source_kind = 'archive' AND target_kind = 'central_office' AND EXISTS (
                SELECT 1 FROM shipment_cards sc
                LEFT JOIN archive_requests ar
                  ON ar.card_id = sc.card_id
                 AND ar.fulfillment_shipment_id = sid
                 AND ar.status = 'in_progress'
                WHERE sc.shipment_id = sid AND ar.id IS NULL
            ) THEN
                RAISE EXCEPTION 'Для каждой карты из архива нужна заявка ЦО, связанная с этим отправлением'
                    USING ERRCODE = '23514';
            END IF;
        ELSIF shipment_status = 'received' THEN
            IF NOT EXISTS (SELECT 1 FROM shipment_boxes WHERE shipment_id = sid)
               AND NOT EXISTS (SELECT 1 FROM shipment_cards WHERE shipment_id = sid) THEN
                RAISE EXCEPTION 'Нельзя принять пустое отправление'
                    USING ERRCODE = '23514';
            END IF;
            IF EXISTS (
                SELECT 1 FROM shipment_boxes sb JOIN boxes b ON b.id = sb.box_id
                WHERE sb.shipment_id = sid
                  AND (b.current_location_id IS DISTINCT FROM target_id OR b.current_shipment_id IS NOT NULL)
            ) OR EXISTS (
                SELECT 1 FROM shipment_cards sc JOIN cards c ON c.id = sc.card_id
                WHERE sc.shipment_id = sid
                  AND (c.current_location_id IS DISTINCT FROM target_id OR c.current_shipment_id IS NOT NULL)
            ) THEN
                RAISE EXCEPTION 'Приёмка должна переместить весь состав в локацию получателя'
                    USING ERRCODE = '23514';
            END IF;
            IF source_kind = 'archive' AND target_kind = 'central_office' AND EXISTS (
                SELECT 1 FROM shipment_cards sc
                LEFT JOIN archive_requests ar
                  ON ar.card_id = sc.card_id
                 AND ar.fulfillment_shipment_id = sid
                 AND ar.status = 'completed'
                WHERE sc.shipment_id = sid AND ar.id IS NULL
            ) THEN
                RAISE EXCEPTION 'Заявка ЦО должна завершиться вместе с приёмкой отправления'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        RETURN NULL;
    END;
    $$;
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION medarchive_guard_previous_shipment_pointer()
    RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        previous_shipment_id uuid;
        previous_status text;
    BEGIN
        IF TG_OP <> 'UPDATE' THEN
            RETURN NULL;
        END IF;

        IF TG_TABLE_NAME = 'cards' THEN
            IF OLD.current_shipment_id IS NULL
               OR OLD.current_shipment_id IS NOT DISTINCT FROM NEW.current_shipment_id THEN
                RETURN NULL;
            END IF;
            previous_shipment_id := OLD.current_shipment_id;
        ELSE
            IF OLD.current_shipment_id IS NULL
               OR OLD.current_shipment_id IS NOT DISTINCT FROM NEW.current_shipment_id THEN
                RETURN NULL;
            END IF;
            previous_shipment_id := OLD.current_shipment_id;
        END IF;

        SELECT status INTO previous_status
        FROM shipments
        WHERE id = previous_shipment_id;

        IF previous_status IS DISTINCT FROM 'received' THEN
            RAISE EXCEPTION
                'Нельзя изменить местонахождение объекта до приёмки предыдущего отправления'
                USING ERRCODE = '23514';
        END IF;

        RETURN NULL;
    END;
    $$;
    """)
