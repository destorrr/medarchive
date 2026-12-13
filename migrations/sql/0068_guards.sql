CREATE FUNCTION public.medarchive_identity_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF TG_TABLE_NAME='box_cycles' THEN
        RAISE EXCEPTION 'Cycles are historical' USING ERRCODE='23514';
    END IF;
    IF TG_OP='UPDATE' AND (OLD.id<>NEW.id OR OLD.origin_branch_id IS DISTINCT FROM NEW.origin_branch_id) THEN
        RAISE EXCEPTION 'Immutable identity' USING ERRCODE='23514';
    END IF;
    IF TG_TABLE_NAME='boxes' THEN
        IF TG_OP='UPDATE' AND (OLD.box_number<>NEW.box_number OR OLD.packing_mode<>NEW.packing_mode
            OR OLD.origin_location_id<>NEW.origin_location_id OR OLD.status='written_off') THEN
            RAISE EXCEPTION 'Immutable box identity or retired box' USING ERRCODE='23514';
        END IF;
        IF TG_OP='INSERT' AND NOT EXISTS (SELECT FROM public.locations
            WHERE id=NEW.origin_location_id AND id=NEW.current_location_id
              AND branch_id IS NOT DISTINCT FROM NEW.origin_branch_id) THEN
            RAISE EXCEPTION 'Invalid creation location' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;
-- next
REVOKE ALL ON FUNCTION public.medarchive_identity_guard() FROM PUBLIC
-- next
CREATE TRIGGER trg_card_identity BEFORE UPDATE ON public.cards
FOR EACH ROW EXECUTE FUNCTION public.medarchive_identity_guard()
-- next
CREATE TRIGGER trg_box_identity BEFORE INSERT OR UPDATE ON public.boxes
FOR EACH ROW EXECUTE FUNCTION public.medarchive_identity_guard()
-- next
CREATE TRIGGER trg_frozen_cycles BEFORE INSERT OR UPDATE OR DELETE ON public.box_cycles
FOR EACH ROW EXECUTE FUNCTION public.medarchive_identity_guard()
