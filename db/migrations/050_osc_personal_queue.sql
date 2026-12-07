BEGIN;
ALTER TABLE case_ledger.intake_queue_views ADD COLUMN work_filter text
    CHECK (work_filter IN ('mine', 'unassigned'));

ALTER FUNCTION case_ledger.queue_search_matches(case_ledger.cases,jsonb) RENAME TO queue_search_before_050;
CREATE FUNCTION case_ledger.queue_search_matches(c case_ledger.cases,p jsonb) RETURNS boolean
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
    SELECT case_ledger.queue_search_before_050(c,p) AND CASE
        WHEN p->>'work' IS NULL THEN true
        ELSE (SELECT a.assignee_ref FROM case_ledger.case_assignments a
              WHERE a.case_id=c.id AND a.queue_ref=c.osc_owner_ref ORDER BY a.sequence DESC LIMIT 1)
            IS NOT DISTINCT FROM CASE WHEN p->>'work'='mine' THEN p->>'actor' END
        END;
$$;
REVOKE ALL ON FUNCTION case_ledger.queue_search_matches(case_ledger.cases,jsonb) FROM PUBLIC;

ALTER FUNCTION case_ledger.page_intake_queue(jsonb) RENAME TO page_intake_queue_before_050;
REVOKE EXECUTE ON FUNCTION case_ledger.page_intake_queue_before_050(jsonb) FROM helpconnect_case_api;
CREATE FUNCTION case_ledger.page_intake_queue(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    work text := p->>'work';
    page jsonb;
BEGIN
    IF p ? 'view' THEN
        SELECT work_filter INTO work FROM case_ledger.intake_queue_views
        WHERE id=(p->>'view')::uuid AND actor_ref=p->>'actor' AND acting_role=p->>'role'
              AND queue_ref=p->>'queue' AND expires_at>statement_timestamp();
        IF NOT FOUND THEN RETURN NULL; END IF;
    END IF;
    IF work IS NOT NULL AND work NOT IN ('mine','unassigned') THEN RETURN NULL; END IF;
    page := case_ledger.page_intake_queue_before_050(p || jsonb_build_object('work',work));
    IF NOT (p ? 'view') AND work IS NOT NULL AND page->>'next' IS NOT NULL THEN
        UPDATE case_ledger.intake_queue_views SET work_filter=work
        WHERE id=split_part(page->>'next', ':', 1)::uuid;
        IF NOT FOUND THEN RAISE EXCEPTION 'Missing queue snapshot'; END IF;
    END IF;
    RETURN page;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.page_intake_queue(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.page_intake_queue(jsonb) TO helpconnect_case_api;
-- The distinct entry point prevents older databases from treating My work as an unfiltered queue.
CREATE FUNCTION case_ledger.published_work_queue_page(p jsonb) RETURNS jsonb
LANGUAGE sql SET search_path=pg_catalog,pg_temp AS $$
    SELECT case_ledger.published_agent_queue_page(p) WHERE p->>'work' IN ('mine','unassigned');
$$;
REVOKE ALL ON FUNCTION case_ledger.published_work_queue_page(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.published_work_queue_page(jsonb) TO helpconnect_case_api;
COMMIT;
