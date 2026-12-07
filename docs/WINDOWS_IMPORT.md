# Windows build import and continuation

- Windows source `ef9050952f45b9c1647ce65a5560fa44d654b414`, verified on the local `preflight/launch-774b2b0` worktree. Evidence commit `e2ba7c4e6fa2b7c855c54c575fe05b52869b1020` adds the verification record and logs only.
- GitHub base `5cebb0f8ea1aff233e761b8bf041ac7d5664250d`. The snapshot retains the GitHub Compose service, rollout plans and two previews. Windows history and historical acceptance records remain in the source repository.
- The source record reports 22 Windows unit, 26 Linux quality, 248 PostgreSQL/HTTP and four Windows Chrome journeys passing. It includes negative, retry and concurrency checks for named engineer handover and the durable dependent check. See the review PR for fresh checks on the import.
- The T-005 replay regression vendors the five historical synthetic writer inputs from `98440b8b01a6d63a3fdee34af4dbcc8444a25bd6` so fresh GitHub clones can run the same regression. Local completion markers refer to Windows ancestors and remain local. A historical technical pass does not transfer a ticket completion marker to the GitHub snapshot.
- The SC-04 Docker boundary regression verifies that the case API and workers select the host's local Docker engine even when a remote Docker context is configured. The public scaffold build context includes application and unit test source only.
- Keep raw attestations and completion markers in the ignored local evidence directories. Publish a reviewed, sanitised summary with each PR. Required completion and release checks still need the underlying local evidence.
- The public browser harness covers a lost intake acknowledgement and named engineer journeys. Historical browser scripts for recovery-handle order, queue paging and focus, and the broader role walkthrough remain in the Windows checkout with their evidence. The imported HTTP suite retains its applicable receipt, paging and restore tests. The broader populated-restore walkthrough is a separate acceptance check.

## Acceptance and next package

| Scope | Status and next action |
| --- | --- |
| T-006, T-023 | Named acceptance and native Narrator observation remain open. Carry forward the historical browser coverage. |
| T-017 | The historical structural check passed for the approved synthetic scope. The service owner still decides task alert events, timing, channel and fallback. |
| T-018, T-026 | Confirmed incident membership designation and treatment of withdrawn members remain policy decisions. Merge and split await named product approval. |
| HC-CAMPUS-01 | Take up the Stage 1 requester and case-type gap on `feat/campus-requesters` from the reviewed import. Compare current intake, requester access and migrations first. Keep stable references, receipts and history in the acceptance set while adding synthetic lecturer and staff cases. |
| HC-CAMPUS-07A | Stage 1 includes authorised manual Event creation and the complete coordinator-managed delivery checklist. Stage 2 adds department queue assignments and handbacks. |
| HC-CAMPUS-02, 03, 04 | Reuse scoped assignments, workflow tasks, case clocks and queue filters already in the snapshot. Follow the campus plan's dependency order for the extensions. |
| HC-CAMPUS-05, 07B, 06 | Stage 3 connector work uses synthetic adapters. The event-system trigger follows the manual Event flow. Stage 4 service improvement follows the staged activation gates. |

Use one reviewable branch and PR per package. Keep live authentication and university integrations disconnected. The Project Owner controls stage activation.

## Rollback

Before merge, close the import PR to leave GitHub main at its existing baseline. For local verification, stop the pilot and let it remove its disposable database. Keep the original Windows repository for source and acceptance history.
