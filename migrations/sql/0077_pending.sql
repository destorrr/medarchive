-- A row means an outstanding obligation, never a cached verdict. Only the
-- owner can write it. There are no committed rows in normal operation.
CREATE TABLE public.manifest_pending (
    writer xid8 NOT NULL,
    source_table name NOT NULL,
    constraint_name name NOT NULL,
    object_id uuid NOT NULL,
    PRIMARY KEY (writer, source_table, constraint_name, object_id)
);
-- next
REVOKE ALL ON public.manifest_pending FROM PUBLIC;
-- next
CREATE FUNCTION public.medarchive_mark_manifest() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    object_key uuid;
BEGIN
    CASE TG_TABLE_NAME
        WHEN 'cards' THEN object_key := coalesce(NEW.current_shipment_id, OLD.current_shipment_id);
        WHEN 'shipment_cards' THEN
            object_key := CASE WHEN TG_OP='DELETE' THEN OLD.shipment_id ELSE NEW.shipment_id END;
        WHEN 'archive_request_items' THEN object_key := NEW.request_id;
        ELSE RAISE EXCEPTION 'Unexpected manifest source';
    END CASE;
    IF object_key IS NOT NULL THEN
        INSERT INTO public.manifest_pending
        SELECT pg_current_xact_id(), TG_TABLE_NAME, constraint_name, object_key
        FROM unnest(TG_ARGV) AS names(constraint_name)
        ON CONFLICT DO NOTHING;
    END IF;
    RETURN NULL;
END $$;
-- next
REVOKE ALL ON FUNCTION public.medarchive_mark_manifest() FROM PUBLIC;
