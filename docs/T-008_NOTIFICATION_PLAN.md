# T-008 synthetic notification delivery plan

**Scope** SC-02, SC-10 and SC-19 on the signed-off T-005 baseline.
Preflight 20261128-192529-7080caa5, approved for local implementation.

**Interfaces** Use the existing loopback intake and a separate one-shot
notification worker for the disposable PostgreSQL fixture. The worker
derives recipient and eligibility from the committed ledger. Its private
provider double stores one receipt per case and event. There are no
network calls, real recipients or T-005 workflow replay operations.

**Local policy** Use three automatic attempts. Wait one second after the
first failure and two after the second. After exhaustion, retain the
Dead-letter queue entry and record one escalation for the event.
A trusted fixture operator may authorise one new attempt with a stable
command ID and allowlisted reason. A matching, still-authorised retry
returns the same recorded outcome. An unsuccessful recovery returns to the queue without
another escalation. These timing and attempt limits are synthetic defaults.

1. Verify SC-02 fails before introducing the worker. Deliver one receipt
   through concurrent replay of an ordinary committed intake event.
2. Verify SC-10 fails before adding the provider failure and retry path.
   Recover a known provider failure and an ambiguous acknowledgement
   using the same event ID.
3. Verify SC-19 fails before exposing the bounded queue and operator
   recovery. Check least privilege, escalation, rollback and restore.
4. Run focused and full tests on the exact candidate. Obtain fresh
   independent Standards and Spec reviews and save the local handoff.
   Stop for human sign-off.

Review focus includes untrusted or duplicate outbox records, provider
acknowledgement loss, operator races, rollback guards and private channels.
