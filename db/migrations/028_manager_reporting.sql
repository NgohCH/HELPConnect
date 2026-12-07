BEGIN;

-- A versioned synthetic first-response objective chosen at case acceptance.
CREATE TABLE IF NOT EXISTS case_ledger.manager_response_objectives (
    service text NOT NULL, effective_from timestamptz NOT NULL,
    target_seconds integer NOT NULL CHECK (target_seconds > 0),
    policy_version text NOT NULL CHECK (policy_version <> ''),
    PRIMARY KEY(service,effective_from)
);

-- Optional before the assignment feature has been installed.
CREATE FUNCTION case_ledger.manager_assignment_at(cutoff timestamptz)
RETURNS TABLE(case_id uuid, assignee text) LANGUAGE plpgsql STABLE
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF to_regclass('case_ledger.case_assignments') IS NOT NULL THEN
        RETURN QUERY SELECT DISTINCT ON (a.case_id) a.case_id, a.assignee_ref
            FROM case_ledger.case_assignments a WHERE a.recorded_at < cutoff
            ORDER BY a.case_id, a.recorded_at DESC,a.sequence DESC;
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.manager_assignment_at(timestamptz) FROM PUBLIC;

CREATE FUNCTION case_ledger.manager_contributions(p jsonb, begins timestamptz, ends timestamptz)
RETURNS TABLE(id uuid,service text,assignee text,departments text[],accepted_at timestamptz,status text,
    incoming boolean,backlog boolean,repeat_case boolean,closure_events bigint,reopen_events bigint,
    student_followups bigint,first_response_seconds numeric,resolution_seconds numeric,age_seconds numeric,
    wait_user numeric,wait_department numeric,wait_vendor numeric,sla text)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
WITH scoped AS MATERIALIZED (
    SELECT c.id,c.requester_ref, a.created,
        CASE WHEN c.submission->>'category' = 'access' THEN
                 CASE c.submission #>> '{answers,affected_service}'
                     WHEN 'moodle' THEN 'moodle-access' WHEN 'student-portal' THEN 'student-portal' ELSE 'other-access' END
             ELSE coalesce(c.submission->>'category','unknown') END AS service,
        CASE WHEN to_regclass('case_ledger.case_assignments') IS NULL THEN 'unknown'
             ELSE coalesce(assignment.assignee,'unassigned') END AS assignee,
        ARRAY(SELECT jsonb_object_keys(w.policy->'tasks') ORDER BY 1) AS departments
    FROM case_ledger.cases c
    JOIN LATERAL (SELECT min(a.occurred_at) AS created FROM case_ledger.audit a WHERE a.case_id=c.id
                  AND a.reason='case accepted' AND a.new_status='NEW') a ON a.created < ends
    LEFT JOIN case_ledger.manager_assignment_at(ends) assignment ON assignment.case_id=c.id
    LEFT JOIN case_ledger.local_workflows w ON w.case_id=c.id
    WHERE c.data_classification='internal' AND c.osc_owner_ref='synthetic-osc-queue'
), repeated AS (
    SELECT s.*, count(*) FILTER (WHERE created >= begins) OVER (
        PARTITION BY requester_ref,service ORDER BY created,id ROWS UNBOUNDED PRECEDING) AS service_index
    FROM scoped s
), filtered AS (
    SELECT * FROM repeated s WHERE (NOT p ? 'service' OR s.service=p->>'service')
        AND (NOT p ? 'agent' OR s.assignee=p->>'agent')
        AND (NOT p ? 'department' OR p->>'department'=ANY(s.departments))
), history AS (
    SELECT a.case_id,a.new_status,a.occurred_at,a.new_version,a.id,
        lead(a.occurred_at,1,ends) OVER (PARTITION BY a.case_id ORDER BY a.occurred_at,
                                         a.new_version NULLS FIRST,a.id) AS next_at
    FROM case_ledger.audit a JOIN filtered f ON f.id=a.case_id
    WHERE a.occurred_at >= f.created AND a.occurred_at < ends AND a.new_status IS DISTINCT FROM a.previous_status
), timelines AS (
    SELECT h.case_id,(array_agg(h.new_status ORDER BY h.occurred_at DESC,h.new_version DESC NULLS LAST,h.id DESC))[1] AS state,
        count(*) FILTER (WHERE h.occurred_at >= begins AND h.new_status IN
            ('CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN')) AS closures,
        count(*) FILTER (WHERE h.occurred_at >= begins AND h.new_status='REOPENED') AS reopens,
        min(h.occurred_at) FILTER (WHERE h.occurred_at >= begins AND h.new_status='RESOLVED') AS resolved,
        coalesce(sum(extract(epoch FROM h.next_at - greatest(h.occurred_at,begins)))
            FILTER (WHERE h.new_status='WAITING_USER' AND h.next_at>begins),0) AS user_wait,
        coalesce(sum(extract(epoch FROM h.next_at - greatest(h.occurred_at,begins)))
            FILTER (WHERE h.new_status='WAITING_DEPARTMENT' AND h.next_at>begins),0) AS department_wait,
        coalesce(sum(extract(epoch FROM h.next_at - greatest(h.occurred_at,begins)))
            FILTER (WHERE h.new_status='WAITING_VENDOR' AND h.next_at>begins),0) AS vendor_wait
    FROM history h GROUP BY h.case_id
), measures AS (
    SELECT f.*,h.*,m.first_reply,m.followups,o.target_seconds,
        h.state NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN') AS open,
        extract(epoch FROM m.first_reply - f.created) AS response_time
    FROM filtered f JOIN timelines h ON h.case_id=f.id
    LEFT JOIN LATERAL (
        SELECT min(m.recorded_at) FILTER (WHERE m.author_role IN ('agent','supervisor')
                   AND m.kind IN ('reply','request_information','propose_resolution')) AS first_reply,
               count(*) FILTER (WHERE m.author_role='requester' AND m.kind='reply' AND m.recorded_at>=begins) AS followups
        FROM case_ledger.case_messages m WHERE m.case_id=f.id AND m.recorded_at>=f.created AND m.recorded_at<ends
    ) m ON true
    LEFT JOIN LATERAL (
        SELECT o.target_seconds FROM case_ledger.manager_response_objectives o
        WHERE o.service=f.service AND o.effective_from<=f.created ORDER BY o.effective_from DESC LIMIT 1
    ) o ON true
)
SELECT m.id,m.service,m.assignee,m.departments,m.created,m.state,m.created>=begins,m.open,
       m.created>=begins AND m.service_index>1,m.closures,m.reopens,m.followups,
       CASE WHEN m.created>=begins THEN m.response_time END,extract(epoch FROM m.resolved-m.created),
       CASE WHEN m.open THEN extract(epoch FROM ends-m.created) END,m.user_wait,m.department_wait,m.vendor_wait,
       CASE WHEN m.created<begins THEN NULL WHEN m.target_seconds IS NULL THEN 'unknown'
            WHEN m.response_time<=m.target_seconds THEN 'met'
            WHEN m.first_reply IS NOT NULL OR ends>=m.created+make_interval(secs=>m.target_seconds) THEN 'missed'
            ELSE 'pending' END
FROM measures m WHERE m.open OR m.created>=begins OR m.closures>0 OR m.reopens>0 OR m.followups>0
    OR m.user_wait+m.department_wait+m.vendor_wait>0;
$$;
REVOKE ALL ON FUNCTION case_ledger.manager_contributions(jsonb,timestamptz,timestamptz) FROM PUBLIC;

CREATE FUNCTION case_ledger.manager_duration(values_ numeric[]) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT jsonb_build_object('samples',count(value),'median',percentile_cont(0.5) WITHIN GROUP (ORDER BY value),
        'p90',percentile_cont(0.9) WITHIN GROUP (ORDER BY value)) FROM unnest(values_) AS nums(value);
$$;
REVOKE ALL ON FUNCTION case_ledger.manager_duration(numeric[]) FROM PUBLIC;

CREATE TABLE IF NOT EXISTS case_ledger.manager_exports (
    export_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), actor_ref text NOT NULL, command_key text NOT NULL,
    filters jsonb NOT NULL, as_of timestamptz NOT NULL, created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    report_digest bytea NOT NULL, UNIQUE(actor_ref,command_key)
);
CREATE OR REPLACE TRIGGER immutable_manager_exports BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.manager_exports
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE FUNCTION case_ledger.manager_report(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    begins timestamptz := (p->>'from')::date::timestamp AT TIME ZONE 'Asia/Kuala_Lumpur';
    ends timestamptz := least((p->>'until')::date::timestamp AT TIME ZONE 'Asia/Kuala_Lumpur',statement_timestamp());
    result jsonb;
    prior case_ledger.manager_exports%ROWTYPE;
    filters jsonb := p - ARRAY['actor','role','key','projection'];
    digest bytea;
BEGIN
    IF (p->>'role',p->>'actor') IS DISTINCT FROM ('supervisor','synthetic-osc-supervisor') THEN
        RAISE EXCEPTION 'Forbidden' USING ERRCODE='HC003';
    END IF;
    IF p->>'projection' = 'operations' THEN
        WITH permitted AS (
            SELECT n.event_id,j.state FROM case_ledger.notification_events n
            JOIN case_ledger.cases c ON c.id=n.case_id
            LEFT JOIN case_ledger.notification_jobs j ON j.event_id=n.event_id
            WHERE c.data_classification='internal' AND c.osc_owner_ref='synthetic-osc-queue'
        )
        SELECT jsonb_build_object('state','observed','observed_at',statement_timestamp(),
            'backlog',count(*) FILTER (WHERE state IS NULL OR state IN ('ready','retry_wait')),
            'delivered',count(*) FILTER (WHERE state='delivered'),'dead_letter',count(*) FILTER (WHERE state='dead_letter'),
            'failed_attempts',(SELECT count(*) FROM case_ledger.notification_attempts a JOIN permitted USING(event_id)
                               WHERE a.outcome IN ('unavailable','lost_ack')),
            'last_attempt_at',(SELECT max(attempted_at) FROM case_ledger.notification_attempts JOIN permitted USING(event_id)),
            'recoveries',(SELECT count(*) FROM case_ledger.notification_recoveries JOIN permitted USING(event_id)),
            'last_recovery_at',(SELECT max(recorded_at) FROM case_ledger.notification_recoveries JOIN permitted USING(event_id)))
        INTO result FROM permitted;
        RETURN result;
    END IF;
    IF p->>'projection' = 'export' THEN
        PERFORM pg_advisory_xact_lock(hashtextextended((p->>'actor') || ':' || (p->>'key'),0));
        SELECT * INTO prior FROM case_ledger.manager_exports WHERE actor_ref=p->>'actor' AND command_key=p->>'key';
        IF FOUND THEN
            IF prior.filters IS DISTINCT FROM filters THEN RAISE EXCEPTION 'Changed export' USING ERRCODE='HC001'; END IF;
            ends := prior.as_of;
        END IF;
    END IF;
    IF p->>'projection' = 'cases' THEN
        WITH rows AS MATERIALIZED (SELECT * FROM case_ledger.manager_contributions(p,begins,ends)),
        page AS (SELECT * FROM rows ORDER BY accepted_at DESC,id LIMIT 50 OFFSET coalesce((p->>'offset')::integer,0))
        SELECT jsonb_build_object('total',(SELECT count(*) FROM rows),'as_of',ends,
            'cases',coalesce(jsonb_agg(to_jsonb(page) ORDER BY accepted_at DESC,id),'[]'::jsonb))
        INTO result FROM page;
        RETURN result;
    END IF;
    WITH rows AS MATERIALIZED (SELECT * FROM case_ledger.manager_contributions(p,begins,ends)),
    dimensions AS (
        SELECT dim.kind,dim.label,count(*) FILTER (WHERE r.incoming) AS incoming,
            count(*) FILTER (WHERE r.backlog) AS backlog
        FROM rows r CROSS JOIN LATERAL (
            VALUES ('service',r.service),('agent',r.assignee)
            UNION ALL SELECT 'department',unnest(CASE WHEN cardinality(r.departments)=0
                                                     THEN ARRAY['none'] ELSE r.departments END)
        ) dim(kind,label) GROUP BY dim.kind,dim.label
    ), breakdown AS (
        SELECT kind,jsonb_object_agg(label,jsonb_build_object('incoming',incoming,'backlog',backlog)) AS values_
        FROM dimensions GROUP BY kind
    )
    SELECT jsonb_build_object('from',begins,'as_of',ends,'time_zone','Asia/Kuala_Lumpur',
        'by_service',coalesce((SELECT values_ FROM breakdown WHERE kind='service'),'{}'::jsonb),
        'by_agent',coalesce((SELECT values_ FROM breakdown WHERE kind='agent'),'{}'::jsonb),
        'by_department',coalesce((SELECT values_ FROM breakdown WHERE kind='department'),'{}'::jsonb),
        'incoming',count(*) FILTER (WHERE incoming),'backlog',count(*) FILTER (WHERE backlog),
        'closure_events',coalesce(sum(closure_events),0),'reopen_events',coalesce(sum(reopen_events),0),
        'repeat_cases',count(*) FILTER (WHERE repeat_case),'student_followups',coalesce(sum(student_followups),0),
        'first_response_seconds',case_ledger.manager_duration(array_agg(first_response_seconds)),
        'resolution_seconds',case_ledger.manager_duration(array_agg(resolution_seconds)),
        'age_seconds',case_ledger.manager_duration(array_agg(age_seconds)),
        'wait_seconds',jsonb_build_object('WAITING_USER',coalesce(sum(wait_user),0),
            'WAITING_DEPARTMENT',coalesce(sum(wait_department),0),'WAITING_VENDOR',coalesce(sum(wait_vendor),0)),
        'first_response_sla',jsonb_build_object('met',count(*) FILTER(WHERE sla='met'),'missed',count(*) FILTER(WHERE sla='missed'),
            'unknown',count(*) FILTER(WHERE sla='unknown'),'pending',count(*) FILTER(WHERE sla='pending')))
    INTO result FROM rows;
    IF p->>'projection'='export' THEN
        digest := sha256(convert_to(result::text,'UTF8'));
        IF prior.export_id IS NULL THEN
            INSERT INTO case_ledger.manager_exports(actor_ref,command_key,filters,as_of,report_digest)
            VALUES(p->>'actor',p->>'key',filters,ends,digest) RETURNING * INTO STRICT prior;
        ELSIF digest IS DISTINCT FROM prior.report_digest THEN
            RAISE EXCEPTION 'Scope or source data changed' USING ERRCODE='HC001';
        END IF;
        RETURN jsonb_build_object('export_id',prior.export_id,'report',result);
    END IF;
    RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.manager_report(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.manager_report(jsonb) TO helpconnect_case_api;
COMMIT;
