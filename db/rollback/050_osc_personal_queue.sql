BEGIN;
LOCK TABLE case_ledger.intake_queue_views IN ACCESS EXCLUSIVE MODE;
-- Transient filtered cursors must expire rather than reopen as a team queue.
DELETE FROM case_ledger.intake_queue_views WHERE work_filter IS NOT NULL;
DROP FUNCTION case_ledger.published_work_queue_page(jsonb);
DROP FUNCTION case_ledger.page_intake_queue(jsonb);
ALTER FUNCTION case_ledger.page_intake_queue_before_050(jsonb) RENAME TO page_intake_queue;
GRANT EXECUTE ON FUNCTION case_ledger.page_intake_queue(jsonb) TO helpconnect_case_api;
DROP FUNCTION case_ledger.queue_search_matches(case_ledger.cases,jsonb);
ALTER FUNCTION case_ledger.queue_search_before_050(case_ledger.cases,jsonb) RENAME TO queue_search_matches;
ALTER TABLE case_ledger.intake_queue_views DROP COLUMN work_filter;
COMMIT;
