BEGIN;

CREATE TABLE case_ledger.case_links (
    child_id uuid PRIMARY KEY REFERENCES case_ledger.cases,
    parent_id uuid NOT NULL REFERENCES case_ledger.cases,
    actor_ref text NOT NULL,
    idempotency_key text NOT NULL,
    linked_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    UNIQUE (parent_id, actor_ref, idempotency_key),
    CHECK (parent_id <> child_id)
);

CREATE TRIGGER case_links_append_only
BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.case_links
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

-- Serialise graph edits with status transitions inside this local ledger.
CREATE FUNCTION case_ledger.check_family_transition() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(182190, 20);
    IF NEW.status IN ('RESOLVED','CLOSED_RESOLVED','CLOSED_UNRESOLVED') AND EXISTS (
        SELECT FROM case_ledger.case_links l JOIN case_ledger.cases c ON c.id = l.child_id
        WHERE l.parent_id = NEW.id AND c.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN')
    ) THEN
        RAISE EXCEPTION 'Ineligible case status' USING ERRCODE = 'HC006';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.check_family_transition() FROM PUBLIC;
CREATE TRIGGER check_family_transition BEFORE UPDATE OF status ON case_ledger.cases
FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status)
EXECUTE FUNCTION case_ledger.check_family_transition();

CREATE FUNCTION case_ledger.case_children(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    parent uuid := (p->>'id')::uuid;
    child uuid := (p->>'child')::uuid;
    prior case_ledger.case_links%ROWTYPE;
    visible jsonb;
    parent_case case_ledger.cases%ROWTYPE;
BEGIN
    IF child IS NOT NULL OR p ? 'text' THEN
        IF p->>'role' IS DISTINCT FROM 'agent' THEN
            RETURN NULL;
        END IF;
        PERFORM pg_advisory_xact_lock(182190, 20);
    END IF;
    IF case_ledger.read_cases(p || jsonb_build_object('projection','detail')) IS NULL THEN
        RETURN NULL;
    END IF;
    IF p ? 'text' THEN
        SELECT * INTO STRICT parent_case FROM case_ledger.cases WHERE id = parent;
        child := case_ledger.accept_case(
            p->>'actor', p->>'role', parent_case.requester_ref, parent_case.source_system,
            'child-of-' || parent, p->>'key',
            jsonb_build_object('text',p->>'text','category',parent_case.submission->>'category'),
            parent_case.route_ref,parent_case.data_classification,(p->>'correlation')::uuid
        );
    END IF;
    IF child IS NULL THEN
        WITH permitted AS MATERIALIZED (
            SELECT case_ledger.read_cases(p || jsonb_build_object('id',l.child_id,'projection','detail')) AS detail
            FROM case_ledger.case_links l WHERE l.parent_id = parent
        )
        SELECT coalesce(jsonb_agg(jsonb_build_object('id',detail->'id','status',detail->'status')
                                  ORDER BY detail->>'id'), '[]'::jsonb) INTO visible
        FROM permitted WHERE detail IS NOT NULL;
        RETURN visible;
    END IF;
    IF case_ledger.read_cases(p || jsonb_build_object('id',child,'projection','detail')) IS NULL THEN
        RAISE EXCEPTION 'Case unavailable' USING ERRCODE = 'HC004';
    END IF;
    SELECT * INTO prior FROM case_ledger.case_links WHERE parent_id = parent
        AND actor_ref = p->>'actor' AND idempotency_key = p->>'key';
    IF FOUND THEN
        IF prior.child_id <> child THEN
            RAISE EXCEPTION 'Conflicting request' USING ERRCODE = 'HC001';
        END IF;
        RETURN jsonb_build_object('child_id',child);
    END IF;
    IF parent = child OR EXISTS (SELECT FROM case_ledger.case_links WHERE child_id = child)
        OR EXISTS (
            WITH RECURSIVE ancestors(id) AS (
                SELECT parent UNION
                SELECT l.parent_id FROM case_ledger.case_links l JOIN ancestors a ON a.id = l.child_id
            ) SELECT FROM ancestors WHERE id = child
        ) OR EXISTS (
            SELECT FROM case_ledger.cases c, case_ledger.cases d WHERE c.id = parent AND d.id = child
            AND c.status IN ('RESOLVED','CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN')
            AND d.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN')
        ) THEN
        RAISE EXCEPTION 'Ineligible case status' USING ERRCODE = 'HC006';
    END IF;
    INSERT INTO case_ledger.case_links(child_id,parent_id,actor_ref,idempotency_key)
        VALUES (child,parent,p->>'actor',p->>'key');
    RETURN jsonb_build_object('child_id',child);
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.case_children(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.case_children(jsonb) TO helpconnect_case_api;

CREATE FUNCTION case_ledger.case_family_counts(p jsonb) RETURNS jsonb
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    WITH visible AS MATERIALIZED (
        SELECT (item->>'id')::uuid AS id FROM jsonb_array_elements(
            case_ledger.read_cases(p || jsonb_build_object('projection','queue'))
        ) item
    ), edges AS (
        SELECT l.parent_id, l.child_id FROM case_ledger.case_links l
        JOIN visible parent ON parent.id = l.parent_id JOIN visible child ON child.id = l.child_id
    )
    SELECT jsonb_build_object('cases', (SELECT count(*) FROM visible),
        'parent_incidents', (SELECT count(DISTINCT e.parent_id) FROM edges e WHERE NOT EXISTS
                            (SELECT FROM edges ancestor WHERE ancestor.child_id = e.parent_id)))
    WHERE p->>'role' IN ('agent','analyst');
$$;
REVOKE ALL ON FUNCTION case_ledger.case_family_counts(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.case_family_counts(jsonb) TO helpconnect_case_api;

COMMIT;
