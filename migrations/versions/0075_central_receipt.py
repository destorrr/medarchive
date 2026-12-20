"""P08-FIX-02. Unpack branch deliveries at central office, with linked compensation."""
from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0075_central_receipt"
down_revision = "0074_request_results"
branch_labels = depends_on = None
SQL = Path(__file__).resolve().parents[1] / "sql"


def patch(name, *changes):
    """Keep installed ownership, signatures, grants and all unrelated checks."""
    db = op.get_bind()
    body = db.execute(text("""
        SELECT pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace='public'::regnamespace
        AND proname=:name AND proowner=current_user::regrole
    """), {"name": "medarchive_" + name}).scalar_one()
    for old, new in changes:
        if body.count(old) != 1:
            raise RuntimeError(f"Unexpected definition: {name}, {old}")
        body = body.replace(old, new)
    db.exec_driver_sql(body)


def upgrade():
    op.get_bind().exec_driver_sql("""LOCK TABLE public.shipments, public.shipment_boxes,
        public.shipment_cards, public.boxes, public.cards, public.box_card_memberships,
        public.box_receipt_invalidations, public.domain_events IN ACCESS EXCLUSIVE MODE""")
    unpack, check, restore, exception = (SQL / "0075_central_receipt.sql").read_text().split("-- next")
    finish = "PERFORM public.medarchive_finish_delivery(p_ship,p_actor);"
    patch("receive_box_command",
          ("expected integer;", "expected integer; receipt_id bigint; extracted integer;"),
          (finish, unpack + finish))

    # The original eligibility checks still apply to every other receipt, including
    # already accepted branch boxes without a linked automatic write-off.
    start = "b.status<>'active' OR b.current_location_id IS DISTINCT FROM dst.id"
    invalidate = "VALUES(p_event,correction_id,sh.id,p_box,a.id);"
    move = "UPDATE public.boxes SET current_location_id=NULL,current_shipment_id=p_ship"
    patch("shipment_discrepancy",
          ("correction_id bigint;", "correction_id bigint; retirement bigint; restored_at timestamptz;"),
          ("IF " + start, check + "ELSIF " + start),
          (invalidate, invalidate + restore),
          (move, "UPDATE public.boxes SET status='active',current_location_id=NULL,current_shipment_id=p_ship"))
    # Other boxes may still be in transit. Only a completed individual
    # extraction at this destination releases its own manifest cards.
    patch("guard_card_external_custody_update", (
        "WHERE sc.card_id = NEW.id AND s.status IN ('draft', 'in_transit')",
        """WHERE sc.card_id = NEW.id AND s.status IN ('draft', 'in_transit')
                  AND NOT (s.status='in_transit' AND sc.received_at IS NOT NULL
                      AND s.boxed AND s.to_location_id=NEW.current_location_id
                      AND public.medarchive_rehearsal_effective_box_receipt(s.id,sc.box_id) IS NOT NULL
                      AND EXISTS (SELECT FROM public.domain_events ev WHERE ev.aggregate_type='box'
                          AND ev.aggregate_id=sc.box_id AND ev.event_type='box.auto_written_off'
                          AND ev.payload->>'shipment_id'=s.id::text))"""))
    patch("identity_guard", ("OR OLD.status='written_off'", exception))


def downgrade():
    raise RuntimeError("Restore the verified pre-0075 backup with the matching application.")
