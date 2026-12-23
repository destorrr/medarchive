"""Aggregate-only Q15 report on an isolated copy. No DDL, DML or identifiers in output."""
import asyncio
import json
import os
from pathlib import Path

import asyncpg

from medarchive.domain.service_calendar_v1 import ORGANIZATION_TIMEZONE

SQL = Path(__file__).resolve().parents[1] / "migrations/sql"


def evidence_issues(evidence, current):
    def valid(value):
        return type(value) is int and 1900 <= value <= current

    return {
        "card_year": sum(not valid(row.get("service_year")) for row in evidence["years"]),
        "box_year": sum(not ((row["mode"] == "mixed" and row.get("service_year") is None)
                             or (row["mode"] == "initial" and valid(row.get("service_year"))))
                        for row in evidence["origins"]),
    }


async def report(db, evidence=None):
    async with db.transaction(isolation="repeatable_read", readonly=True):
        await db.execute("SET LOCAL search_path=pg_catalog,public")
        revision = await db.fetchval("SELECT version_num FROM public.alembic_version")
        year = await db.fetchval("SELECT extract(year FROM transaction_timestamp() AT TIME ZONE $1)::int",
                                 ORGANIZATION_TIMEZONE)
        result = dict(revision=revision, year=year, organization_timezone=ORGANIZATION_TIMEZONE,
                      session_timezone=await db.fetchval("SHOW TimeZone"),
                      readonly=await db.fetchval("SHOW transaction_read_only"), evidence=None)
        if evidence is not None:
            result["evidence"] = evidence_issues(evidence, year)
            params = json.dumps(evidence["years"]), json.dumps(evidence["origins"])
        if revision == "0067_system_units":
            if evidence is None:
                raise ValueError("0068 evidence required")
            result["blockers"] = [dict(r) for r in await db.fetch(
                (SQL / "0068_preflight.sql").read_text(encoding="utf-8"), *params)]
            return result
        if revision not in ("0069_box_logistics", "0070_year_guards", "0071_service_year", "0072_history_view", "0073_archive_issue", "0074_request_results", "0075_central_receipt", "0076_local_consistency", "0077_manifest_checks"):
            raise ValueError("Unexpected revision")
        result["blockers"] = [dict(r) for r in await db.fetch(
            (SQL / "0070_preflight.sql").read_text(encoding="utf-8"), ORGANIZATION_TIMEZONE)]
        if evidence is not None:
            result["evidence"].update(await db.fetchrow("""
                SELECT (SELECT count(*) FROM jsonb_to_recordset($1::jsonb) y(card_id uuid,service_year int)
                        LEFT JOIN cards c ON c.id=y.card_id
                        WHERE c.id IS NULL OR c.service_year IS DISTINCT FROM y.service_year) AS card_drift,
                       (SELECT count(*) FROM jsonb_to_recordset($2::jsonb)
                            o(box_id uuid,location_id uuid,branch_id uuid,mode text,service_year int)
                        LEFT JOIN boxes b ON b.id=o.box_id
                        WHERE b.id IS NULL OR (b.origin_location_id,b.origin_branch_id,b.packing_mode,b.service_year)
                          IS DISTINCT FROM (o.location_id,o.branch_id,o.mode,o.service_year)) AS box_drift
            """, *params))
        result["review"] = dict(await db.fetchrow("""
            SELECT (SELECT count(*) FROM archive_request_items WHERE reservation_active) AS reservations,
                   (SELECT count(*) FROM shipments WHERE status IN
                       ('draft','in_transit','partially_received','exception')) AS open_shipments,
                   (SELECT count(*) FROM shipment_cards) AS manifest_rows,
                   (SELECT count(*) FROM command_ledger) AS ledger_rows,
                   (SELECT count(*) FROM domain_events) AS events
        """))
        result["historical_years"] = [dict(r) for r in await db.fetch("""
            WITH history AS (
                SELECT 'event' AS source, payload AS data FROM domain_events
                UNION ALL SELECT 'audit', payload FROM admin_security_audit
                UNION ALL SELECT 'ledger', result_envelope->'result_payload' FROM command_ledger
            ), years AS (
                SELECT source, data->>key AS value FROM history
                CROSS JOIN unnest(ARRAY['service_year','before','after']) AS keys(key)
                WHERE key='service_year' OR (data ? 'box_id' AND data ? 'command_id')
            )
            SELECT source, count(*) AS outside_range FROM years
            WHERE value IS NOT NULL AND CASE WHEN value ~ '^[0-9]{4}$'
                  THEN value::int NOT BETWEEN 1900 AND $1 ELSE true END GROUP BY source ORDER BY source
        """, year)]
        return result


async def main():
    path = os.getenv("MEDARCHIVE_0068_EVIDENCE_FILE")
    evidence = json.loads(Path(path).read_text(encoding="utf-8")) if path else None
    db = await asyncpg.connect(os.environ["MEDARCHIVE_Q15_READ_URL"])
    try:
        result = await report(db, evidence)
    finally:
        await db.close()
    print(json.dumps(result, indent=2))
    return int(bool(result["blockers"] or any((result["evidence"] or {}).values())))


if __name__ == "__main__":
    try:
        status = asyncio.run(main())
    except Exception:
        raise SystemExit("Q15 preflight failed. Check isolated DB, read access, revision and evidence.") from None
    raise SystemExit(status)
