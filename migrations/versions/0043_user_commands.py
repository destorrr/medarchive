"""I10 protected administrative user mutations."""
from alembic import op

revision = "0043_user_commands"
down_revision = "0042_directory_commands"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_user_admin(uuid,text,uuid,text,text,text,uuid,text,boolean,boolean)"

def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_user_admin(
        p_actor uuid,p_action text,p_target uuid,p_username text,p_name text,p_role text,
        p_branch uuid,p_hash text,p_active boolean,p_confirmed boolean
    ) RETURNS TABLE(result_code text,user_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        u public.users%ROWTYPE;
        uid uuid := p_target;
        uname text := lower(btrim(coalesce(p_username,'')));
        fname text := btrim(coalesce(p_name,''));
        next_active boolean;
        before_data jsonb;
        after_data jsonb;
    BEGIN
        PERFORM pg_advisory_xact_lock(741928363);
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active OR a.role<>'admin'
            THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid; RETURN; END IF;
        IF p_action IS NULL OR p_action NOT IN ('create','update')
            THEN RETURN QUERY SELECT 'action'::text,NULL::uuid; RETURN; END IF;
        IF p_role IS NULL OR p_role NOT IN ('branch','central_office','archive','admin')
            OR (p_role='branch')<>(p_branch IS NOT NULL) OR fname=''
            THEN RETURN QUERY SELECT 'fields'::text,NULL::uuid; RETURN; END IF;
        IF p_action='create' THEN
            IF uname='' OR coalesce(p_hash,'')='' THEN RETURN QUERY SELECT 'fields'::text,NULL::uuid; RETURN; END IF;
            IF p_role='admin' AND p_confirmed IS DISTINCT FROM true THEN RETURN QUERY SELECT 'confirm'::text,NULL::uuid; RETURN; END IF;
            IF EXISTS (SELECT 1 FROM public.users WHERE username=uname)
                THEN RETURN QUERY SELECT 'duplicate'::text,NULL::uuid; RETURN; END IF;
        ELSE
            SELECT * INTO u FROM public.users WHERE id=uid FOR UPDATE;
            IF NOT FOUND THEN RETURN QUERY SELECT 'missing'::text,NULL::uuid; RETURN; END IF;
            next_active:=coalesce(p_active,u.is_active);
            IF uid=a.id AND (fname IS DISTINCT FROM u.full_name OR p_role IS DISTINCT FROM u.role
                OR p_branch IS DISTINCT FROM u.branch_id OR next_active IS DISTINCT FROM u.is_active OR p_hash IS NOT NULL)
                THEN RETURN QUERY SELECT 'self'::text,NULL::uuid; RETURN; END IF;
            IF p_role='admin' AND (u.role<>'admin' OR (next_active AND NOT u.is_active))
                AND p_confirmed IS DISTINCT FROM true THEN RETURN QUERY SELECT 'confirm'::text,NULL::uuid; RETURN; END IF;
            IF u.role='admin' AND u.is_active AND (p_role<>'admin' OR NOT next_active)
                AND NOT EXISTS (SELECT 1 FROM public.users WHERE role='admin' AND is_active AND id<>uid)
                THEN RETURN QUERY SELECT 'last'::text,NULL::uuid; RETURN; END IF;
        END IF;
        IF p_role='branch' THEN
            PERFORM 1 FROM public.branches WHERE id=p_branch AND is_active FOR UPDATE;
            IF NOT FOUND THEN RETURN QUERY SELECT 'branch'::text,NULL::uuid; RETURN; END IF;
        END IF;
        IF p_action='create' THEN
            INSERT INTO public.users(username,full_name,password_hash,role,branch_id,is_active)
                VALUES(uname,fname,p_hash,p_role,p_branch,p_role<>'admin') RETURNING * INTO u;
            uid:=u.id;
            INSERT INTO public.admin_security_audit(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('admin.user_created','user',uid,a.id,jsonb_build_object('username',u.username,
                    'full_name',u.full_name,'role',u.role,'branch_id',u.branch_id,'is_active',u.is_active));
        ELSE
            before_data:=jsonb_build_object('full_name',u.full_name,'role',u.role,'branch_id',u.branch_id,'is_active',u.is_active);
            after_data:=jsonb_build_object('full_name',fname,'role',p_role,'branch_id',p_branch,'is_active',next_active);
            UPDATE public.users SET full_name=fname,role=p_role,branch_id=p_branch,is_active=next_active,
                password_hash=coalesce(nullif(p_hash,''),u.password_hash),
                session_version=u.session_version+CASE WHEN p_role IS DISTINCT FROM u.role
                    OR p_branch IS DISTINCT FROM u.branch_id OR next_active IS DISTINCT FROM u.is_active
                    OR p_hash IS NOT NULL THEN 1 ELSE 0 END
                WHERE id=uid;
            IF before_data IS DISTINCT FROM after_data OR p_hash IS NOT NULL THEN
                INSERT INTO public.admin_security_audit(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES('admin.user_updated','user',uid,a.id,jsonb_build_object('username',u.username,'before',before_data,
                        'after',after_data,'password_changed',p_hash IS NOT NULL));
            END IF;
            IF u.role IS DISTINCT FROM p_role THEN
                INSERT INTO public.admin_security_audit(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES('admin.user_role_changed','user',uid,a.id,jsonb_build_object('before',jsonb_build_object('role',u.role),
                        'after',jsonb_build_object('role',p_role)));
            END IF;
        END IF;
        RETURN QUERY SELECT 'ok'::text,uid;
    END $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
    DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_user_admin(uuid,text,uuid,text,text,text,uuid,text,boolean,boolean) TO medarchive_runtime;
        END IF;
    END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
