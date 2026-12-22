CREATE OR REPLACE FUNCTION public.medarchive_assert_box_card_consistency()
RETURNS trigger LANGUAGE plpgsql VOLATILE SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    card_ids uuid[] := '{}';
    box_ids uuid[] := '{}';
    lock_key integer;
    invalid boolean;
BEGIN
    IF TG_TABLE_NAME = 'box_cycles' THEN
        RETURN NULL; -- Historical since 0068, never joined by the predicate.
    END IF;
    IF current_setting('transaction_isolation') IN ('repeatable read', 'serializable') THEN
        RAISE EXCEPTION 'Box/card writes require fresh READ COMMITTED snapshots'
            USING ERRCODE = '0A000';
    END IF;

    -- Missing OLD/NEW records contribute NULL, removed before locking.
    CASE TG_TABLE_NAME
        WHEN 'cards' THEN
            card_ids := array_remove(ARRAY[OLD.id, NEW.id], NULL);
        WHEN 'boxes' THEN
            box_ids := array_remove(ARRAY[OLD.id, NEW.id], NULL);
        WHEN 'box_card_memberships' THEN
            card_ids := array_remove(ARRAY[OLD.card_id, NEW.card_id], NULL);
            box_ids := array_remove(ARRAY[OLD.box_id, NEW.box_id], NULL);
        ELSE
            RAISE EXCEPTION 'Unexpected consistency trigger source';
    END CASE;

    -- Serialize even an absent membership. Never read a dependent row in
    -- the statement that waits for its lock: it would use the old snapshot.
    IF cardinality(card_ids) > 0 THEN
        FOR lock_key IN SELECT DISTINCT hashtext(k::text) FROM unnest(card_ids) k ORDER BY 1
        LOOP
            PERFORM pg_advisory_xact_lock(7601, lock_key);
        END LOOP;
        box_ids := box_ids || ARRAY(
            SELECT m.box_id FROM public.box_card_memberships m
            WHERE m.card_id = ANY(card_ids) AND m.removed_at IS NULL
        );
    END IF;
    FOR lock_key IN SELECT DISTINCT hashtext(k::text) FROM unnest(box_ids) k ORDER BY 1
    LOOP
        PERFORM pg_advisory_xact_lock(7602, lock_key);
    END LOOP;

    -- Separate statements keep both paths indexable with a generic plan.
    IF TG_TABLE_NAME = 'boxes' THEN
        SELECT EXISTS (
            /* violations */ AND m.box_id = ANY(box_ids)
        ) INTO invalid;
    ELSE
        SELECT EXISTS (
            /* violations */ AND m.card_id = ANY(card_ids)
        ) INTO invalid;
    END IF;
    IF invalid THEN
        RAISE EXCEPTION 'Активный состав коробки не совпадает с местонахождением карты или коробки'
            USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$
