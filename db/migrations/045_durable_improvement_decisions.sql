BEGIN;
ALTER TABLE case_ledger.improvement_history ADD COLUMN IF NOT EXISTS member_ids uuid[];
-- NULL denotes a pre-045 history without evidence of original membership.
CREATE OR REPLACE FUNCTION case_ledger.improvement_visible_cases(service text)
RETURNS TABLE(id uuid,campus_day date) LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
    SELECT c.id,(a.occurred_at AT TIME ZONE 'Asia/Kuala_Lumpur')::date
    FROM case_ledger.cases c JOIN case_ledger.audit a ON a.case_id=c.id
    WHERE c.source_system='help-connect' AND c.osc_owner_ref='synthetic-osc-queue'
      AND c.route_ref='synthetic-route' AND c.data_classification='internal'
      AND (c.submission->>'category'=service OR (service='moodle-access' AND c.submission->>'category'='access'
           AND c.submission#>>'{answers,affected_service}'='moodle'))
      AND a.reason='case accepted' AND a.new_status='NEW'
$$;
REVOKE ALL ON FUNCTION case_ledger.improvement_visible_cases(text) FROM PUBLIC;
CREATE OR REPLACE FUNCTION case_ledger.improvement_week(p jsonb) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
WITH periods AS (
    SELECT *, starts + 7*((p->>'week')::integer-1) AS first_day
    FROM case_ledger.improvement_periods
    WHERE service=p->>'service' AND term=p->>'term'
      AND academic_year BETWEEN (p->>'year')::int-1 AND (p->>'year')::int
), days AS (
    SELECT periods.*,first_day+n AS day FROM periods CROSS JOIN generate_series(0,6) n
    WHERE first_day+7 <= least(complete_until,(statement_timestamp() AT TIME ZONE 'Asia/Kuala_Lumpur')::date)
), counts AS (
    SELECT d.academic_year,d.population,d.day,d.first_day,
        (SELECT count(DISTINCT v.id) FROM case_ledger.improvement_visible_cases(d.service) v
         WHERE v.campus_day=d.day) AS cases
    FROM days d
), weeks AS (
    SELECT academic_year,population,sum(cases) AS cases,round(sum(cases)*100/population,3) AS per_100,
        jsonb_agg(jsonb_build_object('date',day,'cases',cases,'per_100',round(cases*100.0/population,3),
          'above_previous_rate',(SELECT counts.cases::numeric*prior.population > prior.cases::numeric*counts.population
             FROM counts prior WHERE prior.academic_year=counts.academic_year-1
             AND prior.day-prior.first_day=counts.day-counts.first_day)) ORDER BY day) AS days
    FROM counts GROUP BY academic_year,population
)
SELECT CASE WHEN count(*)=2 THEN jsonb_build_object('state','observed','weeks',jsonb_agg(to_jsonb(w) ORDER BY academic_year),
    'source','Scoped case acceptance audits and fixture calendar coverage and populations, Asia/Kuala_Lumpur',
    'uncertainty','Descriptive comparison of two complete weeks. No forecast or causal inference.')
    ELSE '{"state":"insufficient_data"}'::jsonb END FROM weeks w
$$;
REVOKE ALL ON FUNCTION case_ledger.improvement_week(jsonb) FROM PUBLIC;

CREATE OR REPLACE FUNCTION case_ledger.improvement_register(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    scope jsonb := p - ARRAY['actor','role','command','key'];
    cmd jsonb := p->'command';
    prior case_ledger.improvement_history%ROWTYPE;
    proposal case_ledger.improvement_history%ROWTYPE;
    report jsonb;
    result jsonb;
    members uuid[];
    saved case_ledger.improvement_history%ROWTYPE;
    action_id uuid;
BEGIN
    IF (p->>'role',p->>'actor') IS DISTINCT FROM ('supervisor','synthetic-osc-supervisor') THEN
        RAISE EXCEPTION 'Forbidden' USING ERRCODE='HC003';
    END IF;
    IF cmd IS NULL THEN
        report := case_ledger.improvement_week(scope);
        RETURN report || jsonb_build_object('actions',coalesce((SELECT jsonb_agg(latest.outcome || jsonb_build_object('history',
                (SELECT jsonb_agg(jsonb_build_object('state',h.outcome->>'state',
                    'recorded_at',h.recorded_at,'actor',h.actor,'evidence',
                    CASE WHEN h.member_ids IS NOT NULL AND NOT EXISTS (
                        SELECT FROM unnest(h.member_ids) member
                        WHERE NOT EXISTS (SELECT FROM case_ledger.improvement_visible_cases(scope->>'service') v
                                          WHERE v.id=member))
                        THEN h.evidence ELSE '{"state":"unavailable"}'::jsonb END) ORDER BY h.seq)
                 FROM case_ledger.improvement_history h WHERE h.id=latest.id)) ORDER BY latest.seq)
            FROM (SELECT DISTINCT ON(id) id,outcome,seq FROM case_ledger.improvement_history
                  WHERE request->'scope'=scope ORDER BY id,seq DESC) latest),'[]'::jsonb));
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(p->>'actor' || ':' || (p->>'key'), 24));
    SELECT * INTO prior FROM case_ledger.improvement_history WHERE actor=p->>'actor' AND command_key=p->>'key';
    IF FOUND THEN
        IF prior.request <> jsonb_build_object('scope',scope,'command',cmd) THEN
            RAISE EXCEPTION 'Command changed' USING ERRCODE='HC001';
        END IF;
        RETURN prior.outcome;
    END IF;
    IF cmd->>'command'='approve' THEN
        action_id := (cmd->>'id')::uuid;
        SELECT * INTO proposal FROM case_ledger.improvement_history
        WHERE id=action_id AND request->'scope'=scope AND outcome->>'state'='proposed' FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Unknown action' USING ERRCODE='HC004'; END IF;
    END IF;
    -- Take one fresh snapshot of both counts and source membership after command and proposal locks.
    SELECT case_ledger.improvement_week(scope),ARRAY(
        SELECT DISTINCT v.id FROM case_ledger.improvement_visible_cases(scope->>'service') v
        JOIN case_ledger.improvement_periods d ON d.service=scope->>'service' AND d.term=scope->>'term'
          AND d.academic_year BETWEEN (scope->>'year')::int-1 AND (scope->>'year')::int
          AND v.campus_day-d.starts BETWEEN 7*((scope->>'week')::int-1) AND 7*(scope->>'week')::int-1
        ORDER BY v.id) INTO report,members;
    IF report->>'state' <> 'observed' THEN RAISE EXCEPTION 'Insufficient evidence' USING ERRCODE='HC001'; END IF;
    IF cmd->>'command'='propose' THEN
        action_id := gen_random_uuid();
        result := jsonb_build_object('id',action_id,'state','proposed','owner',p->>'actor',
            'measure',cmd->>'measure','due',cmd->>'due','scope',scope,'recorded_at',statement_timestamp());
    ELSIF cmd->>'command'='approve' THEN
        IF proposal.member_ids IS DISTINCT FROM members OR proposal.evidence <> report OR EXISTS (SELECT FROM case_ledger.improvement_history
                WHERE id=action_id AND outcome->>'state'='approved') THEN
            RAISE EXCEPTION 'Evidence or decision changed' USING ERRCODE='HC001';
        END IF;
        result := proposal.outcome || jsonb_build_object('state','approved','decided_by',p->>'actor','decided_at',statement_timestamp());
    ELSE RAISE EXCEPTION 'Invalid command' USING ERRCODE='HC001';
    END IF;
    INSERT INTO case_ledger.improvement_history(id,actor,command_key,request,evidence,outcome,member_ids)
    VALUES(action_id,p->>'actor',p->>'key',jsonb_build_object('scope',scope,'command',cmd),report,result,members) RETURNING * INTO STRICT saved;
    IF (saved.id,saved.actor,saved.command_key,saved.request,saved.evidence,saved.outcome,saved.member_ids)
        IS DISTINCT FROM (action_id,p->>'actor',p->>'key',jsonb_build_object('scope',scope,'command',cmd),
                          report,result,members) THEN
        RAISE EXCEPTION 'Incomplete improvement history';
    END IF;
    RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.improvement_register(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.improvement_register(jsonb) TO helpconnect_case_api;
COMMIT;

