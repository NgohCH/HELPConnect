BEGIN;

CREATE OR REPLACE FUNCTION case_ledger.manager_assignment_at(cutoff timestamptz)
RETURNS TABLE(case_id uuid, assignee text) LANGUAGE plpgsql STABLE
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF to_regclass('case_ledger.case_assignments') IS NOT NULL THEN
        RETURN QUERY SELECT DISTINCT ON (a.case_id) a.case_id, a.assignee_ref
            FROM case_ledger.case_assignments a WHERE a.recorded_at < cutoff AND a.queue_ref='synthetic-osc-queue'
            ORDER BY a.case_id,a.sequence DESC;
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.manager_assignment_at(timestamptz) FROM PUBLIC;

-- Only a schema with the corrected assignment scope exposes this entry point.
CREATE OR REPLACE FUNCTION case_ledger.scoped_manager_report(p jsonb) RETURNS jsonb
LANGUAGE sql VOLATILE SET search_path = pg_catalog, pg_temp AS $$
    SELECT case_ledger.manager_report(p);
$$;
REVOKE ALL ON FUNCTION case_ledger.scoped_manager_report(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.scoped_manager_report(jsonb) TO helpconnect_case_api;
GRANT EXECUTE ON FUNCTION case_ledger.manager_report(jsonb) TO helpconnect_case_api;
COMMIT;
