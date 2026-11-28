"""I06 allow empty archive boxes to be placed on active shelves."""
from alembic import op

revision = "0024h_empty_box_placement"
down_revision = "0024g_box_receipt"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE OR REPLACE FUNCTION medarchive_guard_archive_placement()
    RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        location_kind text;
        shelf_active boolean;
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Историю размещения коробки нельзя удалять'
                USING ERRCODE = '23514';
        END IF;
        IF TG_OP = 'UPDATE' AND (
            NEW.box_id IS DISTINCT FROM OLD.box_id OR NEW.shelf_id IS DISTINCT FROM OLD.shelf_id
            OR NEW.placed_at IS DISTINCT FROM OLD.placed_at OR NEW.placed_by IS DISTINCT FROM OLD.placed_by
            OR (OLD.removed_at IS NOT NULL AND (
                NEW.removed_at IS DISTINCT FROM OLD.removed_at
                OR NEW.removed_by IS DISTINCT FROM OLD.removed_by
            ))
        ) THEN
            RAISE EXCEPTION 'Нельзя изменять исходные данные или повторно открывать размещение коробки'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.removed_at IS NULL THEN
            SELECT l.kind INTO location_kind
            FROM boxes b JOIN locations l ON l.id = b.current_location_id
            WHERE b.id = NEW.box_id AND b.current_shipment_id IS NULL AND b.status = 'active';
            SELECT is_active INTO shelf_active FROM archive_shelves WHERE id = NEW.shelf_id;
            IF location_kind IS DISTINCT FROM 'archive' OR shelf_active IS DISTINCT FROM true
               THEN
                RAISE EXCEPTION 'Размещать можно только активную коробку из архива на активной полке'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        RETURN NEW;
    END;
    $$;
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (
                SELECT 1 FROM box_placements p WHERE p.removed_at IS NULL
                AND NOT EXISTS (
                    SELECT 1 FROM box_cycles c JOIN box_card_memberships m ON m.box_cycle_id=c.id
                    WHERE c.box_id=p.box_id AND c.ended_at IS NULL AND m.removed_at IS NULL
                )
            ) THEN RAISE EXCEPTION 'Cannot downgrade active empty box placements'; END IF;
        END $$;
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION medarchive_guard_archive_placement()
    RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        location_kind text;
        shelf_active boolean;
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Историю размещения коробки нельзя удалять'
                USING ERRCODE = '23514';
        END IF;
        IF TG_OP = 'UPDATE' AND (
            NEW.box_id IS DISTINCT FROM OLD.box_id OR NEW.shelf_id IS DISTINCT FROM OLD.shelf_id
            OR NEW.placed_at IS DISTINCT FROM OLD.placed_at OR NEW.placed_by IS DISTINCT FROM OLD.placed_by
            OR (OLD.removed_at IS NOT NULL AND (
                NEW.removed_at IS DISTINCT FROM OLD.removed_at
                OR NEW.removed_by IS DISTINCT FROM OLD.removed_by
            ))
        ) THEN
            RAISE EXCEPTION 'Нельзя изменять исходные данные или повторно открывать размещение коробки'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.removed_at IS NULL THEN
            SELECT l.kind INTO location_kind
            FROM boxes b JOIN locations l ON l.id = b.current_location_id
            WHERE b.id = NEW.box_id AND b.current_shipment_id IS NULL AND b.status = 'active';
            SELECT is_active INTO shelf_active FROM archive_shelves WHERE id = NEW.shelf_id;
            IF location_kind IS DISTINCT FROM 'archive' OR shelf_active IS DISTINCT FROM true
               OR NOT EXISTS (
                    SELECT 1 FROM box_cycles bc
                    JOIN box_card_memberships m ON m.box_cycle_id = bc.id
                    WHERE bc.box_id = NEW.box_id AND bc.ended_at IS NULL AND m.removed_at IS NULL
               ) THEN
                RAISE EXCEPTION 'Размещать можно только активную непустую коробку из архива на активной полке'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        RETURN NEW;
    END;
    $$;
    """)
