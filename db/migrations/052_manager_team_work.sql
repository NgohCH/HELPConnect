BEGIN;
CREATE FUNCTION case_ledger.manager_team_work(p jsonb) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    WITH eligible AS (
        SELECT c.id,c.status,left(coalesce(c.corrected_text,c.submission->>'text',''),120) AS subject,
            a.assignee_ref AS assignee,least(a.due_at,deadline.due_at) AS due_at,
            a.due_at AS followup_due_at,deadline.due_at AS case_due_at,priority.case_id IS NOT NULL AS priority_review,
            greatest(audited.recorded_at,a.recorded_at,updates.recorded_at,
                workflow_update.recorded_at,priority.requested_at) AS last_update,
            CASE WHEN c.status IN ('WAITING_USER','WAITING_DEPARTMENT','WAITING_VENDOR')
                THEN coalesce(transition.reason,replace(c.status,'WAITING_','')) END AS wait_reason
        FROM case_ledger.cases c
        LEFT JOIN case_ledger.intake_priority_reviews priority ON priority.case_id=c.id
        LEFT JOIN LATERAL (
            SELECT max(occurred_at) AS recorded_at FROM case_ledger.audit
            WHERE case_id=c.id AND reason IN ('case accepted','case description corrected')
        ) audited ON true
        LEFT JOIN LATERAL (
            SELECT assignee_ref,due_at,recorded_at FROM case_ledger.case_assignments
            WHERE case_id=c.id AND queue_ref=c.osc_owner_ref ORDER BY sequence DESC LIMIT 1
        ) a ON true
        LEFT JOIN LATERAL (
            SELECT max(recorded_at) AS recorded_at FROM case_ledger.case_messages WHERE case_id=c.id
        ) updates ON true
        LEFT JOIN LATERAL (
            SELECT min((value->>'due_at')::timestamptz) AS due_at
            FROM jsonb_each(case_ledger.service_targets(c.id,statement_timestamp()))
            WHERE key IN ('response','resolution') AND value->>'status' IN ('pending','overdue')
        ) deadline ON true
        LEFT JOIN LATERAL (
            SELECT occurred_at AS recorded_at,request->>'reason' AS reason
            FROM case_ledger.local_workflow_actions WHERE case_id=c.id AND request->>'action'='transition'
            ORDER BY version DESC LIMIT 1
        ) transition ON true
        LEFT JOIN LATERAL (
            SELECT max(occurred_at) AS recorded_at FROM case_ledger.local_workflow_actions WHERE case_id=c.id
        ) workflow_update ON true
        WHERE c.data_classification='internal' AND c.osc_owner_ref='synthetic-osc-queue'
          AND c.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN')
          AND (p->>'status' IS NULL OR c.status=p->>'status')
          AND (p->>'assignee' IS NULL OR coalesce(a.assignee_ref,'unassigned')=p->>'assignee')
    ), classified AS (
        SELECT *,CASE
            WHEN due_at<statement_timestamp() THEN 'overdue'
            WHEN due_at<=statement_timestamp()+interval '24 hours' THEN 'soon'
            WHEN due_at IS NOT NULL THEN 'scheduled'
            ELSE 'none' END AS deadline_state
        FROM eligible
    ), page AS (
        SELECT * FROM classified WHERE p->>'deadline' IS NULL OR deadline_state=p->>'deadline'
        ORDER BY due_at NULLS LAST,id LIMIT 51 OFFSET coalesce((p->>'offset')::integer,0)
    ), numbered AS (
        SELECT *,row_number() OVER (ORDER BY due_at NULLS LAST,id) AS position FROM page
    )
    SELECT jsonb_build_object('cases',coalesce(jsonb_agg(to_jsonb(numbered)-'position'
        ORDER BY position) FILTER (WHERE position<=50),'[]'),
        'has_more',count(*)>50,'agents',(SELECT jsonb_object_agg(agent_ref,display_name)
        FROM case_ledger.osc_queue_agents WHERE queue_ref='synthetic-osc-queue'))
    FROM numbered
    HAVING (p->>'role',p->>'actor') IS NOT DISTINCT FROM ('supervisor','synthetic-osc-supervisor');
$$;
REVOKE ALL ON FUNCTION case_ledger.manager_team_work(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.manager_team_work(jsonb) TO helpconnect_case_api;

COMMIT;
