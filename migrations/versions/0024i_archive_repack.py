"""I06 permit archive repacking without removing shelf placement."""
from alembic import op

revision = "0024i_archive_repack"
down_revision = "0024h_empty_box_placement"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE OR REPLACE FUNCTION medarchive_guard_box_membership_mutation()
    RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        cycle_id uuid;
        box_id_value uuid;
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Историю состава коробки нельзя удалять; закройте членство'
                USING ERRCODE = '23514';
        END IF;
        IF TG_OP = 'UPDATE' AND (
            NEW.box_cycle_id IS DISTINCT FROM OLD.box_cycle_id OR
            NEW.card_id IS DISTINCT FROM OLD.card_id OR
            NEW.added_at IS DISTINCT FROM OLD.added_at OR
            NEW.added_by IS DISTINCT FROM OLD.added_by OR
            (OLD.removed_at IS NOT NULL AND (
                NEW.removed_at IS DISTINCT FROM OLD.removed_at
                OR NEW.removed_by IS DISTINCT FROM OLD.removed_by
            )) OR
            (NEW.removed_at IS NULL AND NEW.removed_by IS DISTINCT FROM OLD.removed_by)
        ) THEN
            RAISE EXCEPTION 'Исторические данные членства коробки неизменяемы'
                USING ERRCODE = '23514';
        END IF;
        cycle_id := NEW.box_cycle_id;
        SELECT box_id INTO box_id_value FROM box_cycles WHERE id = cycle_id;
        IF box_id_value IS NOT NULL AND (
            EXISTS (SELECT 1 FROM boxes b WHERE b.id = box_id_value AND b.current_shipment_id IS NOT NULL)
            OR EXISTS (
                SELECT 1 FROM shipment_boxes sb
                JOIN shipments s ON s.id = sb.shipment_id
                WHERE sb.box_id = box_id_value AND s.status IN ('draft', 'in_transit')
            )
            OR EXISTS (
                SELECT 1 FROM box_placements p
                JOIN boxes b ON b.id = p.box_id
                JOIN locations l ON l.id = b.current_location_id
                WHERE p.box_id = box_id_value AND p.removed_at IS NULL
                  AND l.kind <> 'archive'
            )
        ) THEN
            RAISE EXCEPTION 'Состав коробки нельзя менять во время отправления или недопустимого размещения'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END;
    $$;
    """)


def downgrade():
    op.execute("""
    CREATE OR REPLACE FUNCTION medarchive_guard_box_membership_mutation()
    RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        cycle_id uuid;
        box_id_value uuid;
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Историю состава коробки нельзя удалять; закройте членство'
                USING ERRCODE = '23514';
        END IF;
        IF TG_OP = 'UPDATE' AND (
            NEW.box_cycle_id IS DISTINCT FROM OLD.box_cycle_id OR
            NEW.card_id IS DISTINCT FROM OLD.card_id OR
            NEW.added_at IS DISTINCT FROM OLD.added_at OR
            NEW.added_by IS DISTINCT FROM OLD.added_by OR
            (OLD.removed_at IS NOT NULL AND (
                NEW.removed_at IS DISTINCT FROM OLD.removed_at
                OR NEW.removed_by IS DISTINCT FROM OLD.removed_by
            )) OR
            (NEW.removed_at IS NULL AND NEW.removed_by IS DISTINCT FROM OLD.removed_by)
        ) THEN
            RAISE EXCEPTION 'Исторические данные членства коробки неизменяемы'
                USING ERRCODE = '23514';
        END IF;
        cycle_id := NEW.box_cycle_id;
        SELECT box_id INTO box_id_value FROM box_cycles WHERE id = cycle_id;
        IF box_id_value IS NOT NULL AND (
            EXISTS (SELECT 1 FROM boxes b WHERE b.id = box_id_value AND b.current_shipment_id IS NOT NULL)
            OR EXISTS (
                SELECT 1 FROM shipment_boxes sb
                JOIN shipments s ON s.id = sb.shipment_id
                WHERE sb.box_id = box_id_value AND s.status IN ('draft', 'in_transit')
            )
            OR EXISTS (
                SELECT 1 FROM box_placements p
                WHERE p.box_id = box_id_value AND p.removed_at IS NULL
            )
        ) THEN
            RAISE EXCEPTION 'Состав коробки нельзя менять во время отправления или размещения на полке'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END;
    $$;
    """)
