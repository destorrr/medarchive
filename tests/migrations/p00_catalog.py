"""PG16 catalog and data comparison for the disposable I01 recovery exercise."""
import hashlib
from collections import Counter


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


# Compare identities, never cluster-local object OIDs. Do not export function
# bodies, column defaults containing literals, or application row contents.
QUERIES = {
    "roles": """
        SELECT rolname, rolcanlogin, rolinherit, rolsuper, rolcreatedb,
               rolcreaterole, rolreplication, rolbypassrls,
               has_database_privilege(oid,current_database(),'CONNECT') AS connect
        FROM pg_roles WHERE rolname IN
            ('medarchive_owner','medarchive_runtime','medarchive_backup','medarchive_migrator')
        ORDER BY 1
    """,
    "memberships": """
        SELECT r.rolname AS member, g.rolname AS granted, admin_option, inherit_option, set_option
        FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member JOIN pg_roles g ON g.oid=m.roleid
        WHERE r.rolname IN
            ('medarchive_owner','medarchive_runtime','medarchive_backup','medarchive_migrator')
        ORDER BY 1,2
    """,
    "database": """
        SELECT pg_get_userbyid(datdba) AS owner,
               ARRAY(SELECT a::text FROM unnest(datacl) a ORDER BY 1) AS acl,
               has_database_privilege('medarchive_runtime',oid,'CREATE') AS can_create,
               has_database_privilege('medarchive_runtime',oid,'TEMP') AS can_temp
        FROM pg_database WHERE datname=current_database()
    """,
    "schema": """
        SELECT pg_get_userbyid(nspowner) AS owner,
               ARRAY(SELECT a::text FROM unnest(nspacl) a ORDER BY 1) AS acl,
               has_schema_privilege('medarchive_runtime',oid,'USAGE') AS usage,
               has_schema_privilege('medarchive_runtime',oid,'CREATE') AS can_create
        FROM pg_namespace WHERE nspname='public'
    """,
    "default_acl": """
        SELECT pg_get_userbyid(defaclrole) AS owner, defaclobjtype::text AS kind,
               defaclnamespace=0 AS global_scope,
               ARRAY(SELECT a::text FROM unnest(defaclacl) a ORDER BY 1) AS acl
        FROM pg_default_acl WHERE defaclnamespace IN (0,'public'::regnamespace)
        ORDER BY 1,2,3
    """,
    "relations": """
        SELECT relname AS name, relkind::text AS kind, pg_get_userbyid(relowner) AS owner,
               ARRAY(SELECT a::text FROM unnest(relacl) a ORDER BY 1) AS acl,
               CASE WHEN relkind='S' THEN
                 ARRAY(SELECT p FROM unnest(ARRAY['SELECT','UPDATE','USAGE']) p
                       WHERE has_sequence_privilege('medarchive_runtime',c.oid,p))
               ELSE ARRAY(SELECT p FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE',
                         'TRUNCATE','REFERENCES','TRIGGER']) p
                         WHERE has_table_privilege('medarchive_runtime',c.oid,p)) END AS runtime
        FROM pg_class c WHERE relnamespace='public'::regnamespace
          AND relkind IN ('r','p','S','v','m') ORDER BY 1
    """,
    "columns": """
        SELECT c.relname, a.attname, format_type(a.atttypid,a.atttypmod) AS type,
               a.attnotnull, a.attidentity::text, a.attgenerated::text,
               md5(pg_get_expr(d.adbin,d.adrelid)) AS default_hash,
               ARRAY(SELECT v::text FROM unnest(a.attacl) v ORDER BY 1) AS acl,
               ARRAY(SELECT p FROM unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p
                     WHERE has_column_privilege('medarchive_runtime',c.oid,a.attnum,p)) AS runtime
        FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
        LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p','v','m')
          AND a.attnum>0 AND NOT a.attisdropped ORDER BY 1,a.attnum
    """,
    "constraints": """
        SELECT conrelid::regclass::text AS relation, conname AS name, contype::text,
               convalidated, condeferrable, condeferred, pg_get_constraintdef(oid) AS definition
        FROM pg_constraint WHERE connamespace='public'::regnamespace ORDER BY 1,2
    """,
    "indexes": """
        SELECT c.relname AS name, pg_get_userbyid(c.relowner) AS owner, i.indisvalid,
               i.indisready, i.indisunique, pg_get_indexdef(c.oid) AS definition
        FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
        WHERE c.relnamespace='public'::regnamespace ORDER BY 1
    """,
    "triggers": """
        SELECT c.relname AS relation, tgname AS name, tgenabled::text AS enabled,
               tgdeferrable, tginitdeferred, tgfoid::regprocedure::text AS routine,
               pg_get_triggerdef(t.oid) AS definition
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE c.relnamespace='public'::regnamespace AND NOT tgisinternal ORDER BY 1,2
    """,
    # FK trigger names include local OIDs. Compare their constraint and action.
    "internal_triggers": """
        SELECT t.tgrelid::regclass::text AS relation, con.conrelid::regclass::text AS parent,
               con.conname, t.tgfoid::regprocedure::text AS routine, t.tgtype, t.tgenabled::text AS enabled,
               t.tgdeferrable, t.tginitdeferred
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        LEFT JOIN pg_constraint con ON con.oid=t.tgconstraint
        WHERE c.relnamespace='public'::regnamespace AND t.tgisinternal ORDER BY 1,2,3,4,5,6,7,8
    """,
    "functions": """
        SELECT oid::regprocedure::text AS signature, pg_get_userbyid(proowner) AS owner,
               prorettype='trigger'::regtype AS is_trigger, prosecdef AS definer,
               proconfig AS settings, has_function_privilege('medarchive_runtime',oid,'EXECUTE') AS runtime,
               ARRAY(SELECT a::text FROM unnest(coalesce(proacl,acldefault('f',proowner))) a
                     ORDER BY 1) AS acl,
               encode(sha256(convert_to(pg_get_functiondef(oid),'UTF8')),'hex') AS definition_sha256,
               prosrc AS body
        FROM pg_proc WHERE pronamespace='public'::regnamespace AND prokind='f' ORDER BY 1
    """,
    "sequences": """
        SELECT seqrelid::regclass::text AS name, seqtypid::regtype::text AS type,
               seqstart, seqincrement, seqmin, seqmax, seqcache, seqcycle,
               d.refobjid::regclass::text AS owned_table, a.attname AS owned_column
        FROM pg_sequence s JOIN pg_class c ON c.oid=s.seqrelid
        LEFT JOIN pg_depend d ON d.classid='pg_class'::regclass AND d.objid=c.oid
            AND d.refclassid='pg_class'::regclass AND d.deptype IN ('a','i')
        LEFT JOIN pg_attribute a ON a.attrelid=d.refobjid AND a.attnum=d.refobjsubid
        WHERE c.relnamespace='public'::regnamespace ORDER BY 1
    """,
}

# The allowed runtime surface at 0067, including the non-ledger commands.
COMMANDS = {"medarchive_" + signature for signature in """
ensure_system_locations()
auth_audit(uuid,text)
throttle(text,text,text)
box_writeoff(uuid,uuid,uuid,uuid)
grouped_draft_command(uuid,text,uuid,uuid[],uuid,uuid)
grouped_process_command(uuid,text,uuid,uuid,uuid,text,uuid,uuid)
grouped_fulfill_command(uuid,text,uuid,uuid,uuid,uuid[],uuid,uuid)
grouped_cancel_command(uuid,uuid,text,jsonb,uuid,uuid)
shipment_draft_command(uuid,text,uuid,uuid,uuid,uuid,uuid[],uuid,uuid)
shipment_transport_command(uuid,text,uuid,uuid,uuid,uuid)
shipment_discrepancy_command(uuid,text,uuid,uuid,uuid,text,bigint,uuid,uuid)
pack_command(uuid,uuid,uuid,uuid[],text,boolean,uuid,uuid)
storage_command(uuid,text,uuid[],uuid,uuid,uuid)
repack_command(uuid,uuid,uuid,uuid[],uuid,uuid)
correct_placement_command(uuid,uuid,uuid,text,uuid,uuid)
register_card_command(uuid,text,text,date,text,text,boolean,uuid,uuid)
correct_card_command(uuid,uuid,text,date,text,uuid,uuid)
external_custody_command(uuid,uuid,text,text,text,uuid,uuid)
writeoff_command(uuid,text,uuid,uuid,text,text,text,uuid,uuid)
directory_command(uuid,text,text,uuid,text,text,boolean,uuid,uuid)
user_admin_command(uuid,text,uuid,text,text,text,uuid,text,boolean,boolean,uuid,uuid)
set_permission_command(uuid,uuid,text,boolean,uuid,uuid)
credential_command(uuid,uuid,text,text,integer,uuid,uuid)
""".split()}

# Check installed bodies after the pg_get_functiondef edits, not just filenames.
MARKERS = {
    "pack(uuid,uuid,uuid,uuid[],text,boolean)": ["medarchive_box_number_seq"],
    "shipment_transport(uuid,text,uuid,uuid)": [
        "medarchive_rehearsal_effective_box_receipt", "d.kind='missing_box'", "selected_box_ids"],
    "shipment_discrepancy(uuid,text,uuid,uuid,uuid,text,bigint)": [
        "shipment.reopened", "box_receipt_invalidations", "p_box IS NULL OR NOT EXISTS"],
    "grouped_process(uuid,text,uuid,uuid,uuid,text)": ["complete_empty"],
    "grouped_process_command(uuid,text,uuid,uuid,uuid,text,uuid,uuid)": ["complete_empty"],
    "rehearsal_discrepancy_closure()": ["shipment.discrepancy_resolved", "effective_box_receipt"],
    "rehearsal_discrepancy()": ["NEW.observed_box_id IS NULL"],
    "rehearsal_parent_fulfillment()": ["issued_pending_receipt"],
    "rehearsal_route_guard()": ["NEW.request_id"],
}
PRIVATE = {"manifest_pending", "alembic_version", "command_ledger", "i01_backup_probe"}


def check_catalog(cat, *, commands=COMMANDS, patches=MARKERS):
    require(len(cat["roles"]) == 4, "incomplete cluster roles")
    for row in cat["roles"]:
        login = row["rolname"] != "medarchive_owner"
        require(not any(row[k] for k in ("rolsuper", "rolcreatedb", "rolcreaterole",
                                         "rolreplication", "rolbypassrls"))
                and row["rolcanlogin"] == login
                and (not login or (not row["rolinherit"] and row["connect"])), "unsafe principal")
    require(cat["memberships"] == [dict(member="medarchive_migrator", granted="medarchive_owner",
                                        admin_option=False, inherit_option=False, set_option=True)],
            "unexpected cluster role memberships")
    require(not cat["database"][0]["can_create"], "runtime database CREATE")
    schema, = cat["schema"]
    require(schema["usage"] and not schema["can_create"], "runtime schema ACL")
    for section in ("relations", "indexes", "functions"):
        for row in cat[section]:
            require(row["owner"] == "medarchive_owner", f"wrong owner in {section}")
    for row in cat["relations"]:
        expected = [] if row["kind"] == "S" or row["name"] in PRIVATE else ["SELECT"]
        require(row["runtime"] == expected, "runtime privileges on " + row["name"])
    for row in cat["columns"]:
        expected = [] if row["relname"] in PRIVATE else ["SELECT"]
        require(row["runtime"] == expected, "runtime column ACL on " + row["relname"])
    for row in cat["indexes"]:
        require(row["indisvalid"] and row["indisready"], "invalid index")
    require({"uq_request_item_active_card", "uq_card_one_active_box", "uq_box_one_open_cycle"}
            <= {r["name"] for r in cat["indexes"] if r["indisunique"]}, "missing unique index")
    require(all(r["convalidated"] for r in cat["constraints"]), "unvalidated constraint")
    require({"fk_box_shipment_manifest", "uq_shipment_cards_request_item", "ck_rehearsal_grouped_parent",
             "ck_shipment_discrepancy_kind", "uq_archive_request_number"}
            <= {r["name"] for r in cat["constraints"]}, "missing constraint")
    require(cat["internal_triggers"] and all(r["enabled"] == "O" for r in cat["internal_triggers"]),
            "missing or disabled internal triggers")
    triggers = Counter(r["name"] for r in cat["triggers"] if r["enabled"] == "O")
    require(sum(triggers.values()) == len(cat["triggers"]), "disabled trigger")
    for name in ("rehearsal_route_guard", "domain_events_append_only", "admin_audit_immutable",
                 "receipt_invalidation_history", "active_system_unit_user", "rehearsal_effective_closure",
                 "cards_target_transport_pointer", "boxes_target_transport_pointer"):
        require(triggers["trg_" + name] == 1, "missing trigger " + name)
    for name, count in (("trg_p09_manifest_consistency", 5), ("trg_rehearsal_parent_fulfillment", 3)):
        require(sum(r["name"] == name and r["tgdeferrable"] and r["tginitdeferred"]
                    for r in cat["triggers"]) == count, "missing deferred checks " + name)
    funcs = {r["signature"]: r for r in cat["functions"]}
    exposed = {sig for sig, r in funcs.items() if not r["is_trigger"] and r["runtime"]}
    require(exposed == commands, f"runtime EXECUTE mismatch {sorted(exposed ^ commands)}")
    for sig, row in funcs.items():
        if sig in commands:
            require(row["definer"], "missing SECURITY DEFINER " + sig)
        if row["definer"]:
            allowed = {"medarchive_owner=X/medarchive_owner"}
            if sig in commands:
                allowed.add("medarchive_runtime=X/medarchive_owner")
            require(set(row["acl"]) == allowed, "unexpected definer ACL " + sig)
            require(not row["runtime"] or sig in commands, "internal EXECUTE " + sig)
            paths = [s.replace(" ", "") for s in row["settings"] or [] if s.startswith("search_path=")]
            require(paths in (["search_path=pg_catalog,public,pg_temp"], ["search_path=pg_catalog,pg_temp"]),
                    "unsafe search_path " + sig)
    for name, markers in patches.items():
        row = funcs.get("medarchive_" + name)
        require(row and row["definer"] and all(m in row["body"] for m in markers),
                "missing installed patch " + name)


async def catalog(conn, *, commands=COMMANDS, patches=MARKERS):
    result = {key: [dict(row) for row in await conn.fetch(sql)] for key, sql in QUERIES.items()}
    check_catalog(result, commands=commands, patches=patches)
    for row in result["functions"]:
        del row["body"]
    return result


def compare_catalog(source, restored):
    # I01 revokes PUBLIC on restore. For legacy invoker trigger functions only,
    # its replay converts the default PUBLIC EXECUTE to explicit runtime EXECUTE.
    # Require exactly this reduction, never normalize a definer or a new grant.
    require(source.keys() == restored.keys(), "catalog sections differ")
    for section, rows in source.items():
        if section == "functions":
            rows = [dict(r) for r in rows]
            for r in rows:
                if r["is_trigger"] and not r["definer"] and "=X/medarchive_owner" in r["acl"]:
                    r["acl"] = sorted("medarchive_runtime=X/medarchive_owner"
                                      if a == "=X/medarchive_owner" else a for a in r["acl"])
        require(len(rows) == len(restored[section]), "restore count mismatch in " + section)
        for index, (left, right) in enumerate(zip(rows, restored[section])):
            if left != right:
                fields = sorted(k for k in left.keys() | right.keys() if left.get(k) != right.get(k))
                raise RuntimeError(f"restore mismatch in {section} row {index}, fields {fields}")


async def fingerprints(conn, cat):
    # All public tables, including empty ones, every column and duplicate.
    # A sorted stream keeps the comparison independent of heap order and OIDs.
    result = {}
    for rel in cat["relations"]:
        if rel["kind"] not in ("r", "p", "S"):
            continue
        name = rel["name"]
        quoted = '"' + name.replace('"', '""') + '"'
        fields = "last_value,is_called" if rel["kind"] == "S" else "*"
        sql = f'''SELECT to_jsonb(t)::text AS line FROM (SELECT {fields} FROM public.{quoted}) t
                  ORDER BY to_jsonb(t)::text COLLATE "C"'''
        digest = hashlib.sha256()
        count = 0
        async for record in conn.cursor(sql):
            digest.update(record["line"].encode() + b"\n")
            count += 1
        result[name] = [count, digest.hexdigest()]
    return result
