# HELP Service Experience Platform — Mermaid Architecture Pack

**Status:** Proposed target architecture, for design review (23 November 2026)  
**Scope:** Student lifecycle enquiries, service requests, incidents, complaints, survey follow-up and continuous improvement. Facility booking and student activities remain separate systems.  
**Operating principle:** One user-facing case, one accountable coordinating owner, many authorised departmental contributors.

> These diagrams specify the intended architecture, not current deployed functionality. Confirm interfaces, departmental authority, legal requirements and SLA baselines before implementation.

## 1. System context and boundaries

```mermaid
flowchart TB
    U[Students / staff / applicants / alumni]
    OSC[One Stop Centre / service teams]
    P[HELP Service Experience Platform]
    ID[Microsoft Entra ID / SSO]
    PR[HELP Person Registry]
    SV[Survey / Project Listen]
    SYS[EMS / SIS / Moodle / Finance]
    NOTIF[Email / Teams / approved channels]
    LEG[Legacy ticketing system]
    AN[Management / service leadership]
    EXT[Facility booking / student activities]

    U -->|Report and track cases| P
    OSC -->|Coordinate and resolve| P
    P <-->|Authenticate| ID
    P <-->|Authorised identity lookup| PR
    SV -->|Consent-appropriate follow-up events| P
    P <-->|Least-privilege APIs| SYS
    P -->|Notifications| NOTIF
    P <-->|Temporary coexistence adapter| LEG
    P -->|Reports / service insights| AN
    EXT -.->|Future case intake only, not booking logic| P
```

## 2. Logical component architecture

```mermaid
flowchart TB
    subgraph EXP[Experience and access]
      PORT[Responsive self-service portal]
      AG[OSC / department agent workspace]
      IN[Email / counter / API intake]
    end
    subgraph SEC[Identity and policy]
      AUTH[Entra authentication]
      PERSON[Person ID and authorised context]
      ACCESS[Roles + case-level access policies]
    end
    subgraph CORE[Case and service management core]
      CASE[Case ledger + timeline]
      TRI[Triage / category / priority]
      OWN[Accountable owner and departmental tasks]
      WF[Workflow + SLA + escalation]
      COMM[Comms and notification controls]
      KB[Service catalogue + knowledge base]
      PROB[Major incidents / problems / improvements]
    end
    subgraph INT[Integration boundary]
      API[Versioned APIs / webhook validation]
      BUS[Durable queue + idempotent event processing]
      ADAPT[Adapters: Survey / EMS / SIS / Moodle / Finance / Legacy]
    end
    subgraph DATA[Isolated platform data and operations]
      DB[(Case database)]
      OBJ[(Encrypted evidence store)]
      AUD[(Tamper-evident audit events)]
      BI[Role-filtered analytics and dashboards]
      OPS[Observability / backup / restore / security alerts]
    end
    EXP --> SEC --> CORE
    CORE <--> INT
    CORE --> DB
    CORE --> OBJ
    CORE --> AUD
    DB --> BI
    AUD --> BI
    CORE --> OPS
    INT --> OPS
    API <--> BUS <--> ADAPT
```

## 3. Cross-department collaboration (example)

```mermaid
sequenceDiagram
    autonumber
    actor Student
    participant Portal as Service Portal
    participant Registry as Person Registry
    participant Case as Case Engine / OSC
    participant Fin as Finance
    participant Reg as Registry / Admissions
    participant IT as IT / LMS
    Student->>Portal: "I paid, but Moodle is blocked"
    Portal->>Registry: Resolve Person ID (authorised claims)
    Registry-->>Portal: Minimal student context
    Portal->>Case: Create one student-facing case
    Case-->>Student: Case reference and acknowledgement
    Note over Case: OSC accountable; one student-facing timeline
    par Investigations
      Case->>Fin: Task A: verify payment
      Fin-->>Case: Payment status + evidence
    and
      Case->>Reg: Task B: verify enrolment
      Reg-->>Case: Enrolment status + evidence
    end
    Case->>IT: Task C: verify or restore LMS access
    IT-->>Case: Access verified / corrective action
    Case->>Case: Check required tasks + resolution evidence
    Case-->>Student: Consolidated resolution and confirmation request
    alt Student confirms or closure policy expires
      Case->>Case: Close case + audit + metrics
    else Issue persists
      Student->>Case: Reopen with reason
      Case->>IT: Follow-up task (same case)
    end
```

## 4. Case workflow and resolution safeguards

```mermaid
flowchart TD
    START([Issue or authorised feedback received]) --> VERIFY{Authenticated or verified guest?}
    VERIFY -- No --> GUEST[Verified guest / assisted intake]
    GUEST --> CREATE
    VERIFY -- Yes --> CREATE[Create case + acknowledgement]
    CREATE --> SCREEN{Sensitive / urgent / safeguarding?}
    SCREEN -- Yes --> RESTRICT[Restricted workflow + trained owner + urgent escalation]
    SCREEN -- No --> TRIAGE[Triage severity / service / duplicate links]
    RESTRICT --> TRIAGE
    TRIAGE --> OWNER[Assign accountable service owner]
    OWNER --> TASK[Create internal departmental tasks]
    TASK --> WORK[Teams investigate and record evidence]
    WORK --> DONE{All required actions complete?}
    DONE -- No --> BLOCK{Blocked / at SLA risk?}
    BLOCK -- Yes --> ESC[Escalate to service or department manager]
    BLOCK -- No --> WORK
    ESC --> WORK
    DONE -- Yes --> QUALITY[Owner verifies outcome + consolidates response]
    QUALITY --> RES[Mark resolved; notify user]
    RES --> ACCEPT{Confirmed / closure policy met?}
    ACCEPT -- No; issue persists --> REOPEN[Reopen same case; retain history]
    REOPEN --> TASK
    ACCEPT -- Yes --> CLOSE[Close; audit, metrics, retention rule]
    CLOSE --> TREND[Link recurring issues to problem / improvement record]
```

## 5. Parallel operation and phased cutover

```mermaid
flowchart LR
    IN[Channels: portal / email / counter / integrations] --> ROUTE[Ownership and intake routing rules]
    ROUTE -->|Legacy-owned service areas| OLD[Legacy ticketing: authoritative]
    ROUTE -->|Pilot / migrated service areas| NEW[New platform: authoritative]
    OLD --> MAP[Coexistence adapter: reference mapping + reconciliation]
    NEW --> MAP
    MAP --> READ[Read-only shadow visibility / exception queue]
    OLD --> NC[Legacy controls its own notifications]
    NEW --> NN[New platform controls its own notifications]
    MAP -.->|Never create an independent second active owner| GUARD[No duplicate lifecycle changes or messages]
    READ --> GATE{Exit gate passed?}
    GATE -- No --> ROUTE
    GATE -- Yes --> WAVE[Transfer next service area; reconcile open cases]
    WAVE --> ROUTE
```

**Cutover controls:** Define authoritative system per case; idempotent mapping; replays and error handling; daily exception reconciliation; notification suppression for shadow copies; verified archive/retention and rollback. No unconditional bidirectional write synchronisation.

## 6. Service management feedback loop

```mermaid
flowchart LR
    CASES[Cases / tasks / SLA events] --> METRIC[Metrics and service analysis]
    SURVEY[Survey feedback with appropriate permissions] --> METRIC
    METRIC --> HOT[Hotspots / repeated issues / lifecycle patterns]
    HOT --> PROBLEM[Major incident or root-cause/problem record]
    PROBLEM --> ACTION[Improvement action + owner + due date]
    ACTION --> VERIFY[Measure effect over weeks / semesters]
    VERIFY -->|Issue persists| PROBLEM
    VERIFY -->|Improved and evidenced| REPORT[Management report / close improvement]
    REPORT --> KB[Update guidance / processes / service catalogue]
    KB --> CASES
```

## 7. Data ownership and key entities

```mermaid
erDiagram
    PERSON_REFERENCE ||--o{ CASE : raises
    SERVICE ||--o{ CASE : categorises
    CASE ||--o{ DEPARTMENT_TASK : coordinates
    DEPARTMENT ||--o{ DEPARTMENT_TASK : performs
    CASE ||--o{ CASE_EVENT : records
    CASE ||--o{ CASE_MESSAGE : communicates
    CASE ||--o{ CASE_EVIDENCE : attaches
    CASE ||--o{ CASE_SLA : measures
    CASE }o--o{ PROBLEM : linked_to
    PROBLEM ||--o{ IMPROVEMENT_ACTION : drives
    CASE ||--o{ LEGACY_REFERENCE : maps_temporarily
    PERSON_REFERENCE {
      uuid person_id
      string identity_source
    }
    CASE {
      uuid case_id
      string public_reference
      string accountable_team_id
      string status
      datetime created_at
    }
    SERVICE {
      uuid service_id
      string catalogue_name
    }
    DEPARTMENT {
      uuid department_id
      string name
    }
    DEPARTMENT_TASK {
      uuid task_id
      uuid assigned_team_id
      string status
      datetime due_at
    }
    CASE_EVENT {
      uuid event_id
      datetime occurred_at
      string event_type
    }
    CASE_MESSAGE {
      uuid message_id
      string visibility
    }
    CASE_EVIDENCE {
      uuid evidence_id
      string access_classification
    }
    CASE_SLA {
      uuid sla_id
      string policy_version
    }
    PROBLEM {
      uuid problem_id
      string state
    }
    IMPROVEMENT_ACTION {
      uuid improvement_id
      string state
    }
    LEGACY_REFERENCE {
      string legacy_system
      string legacy_ticket_id
    }
```

**Data policy:** The case platform stores a stable Person ID reference, not a duplicate master identity record; accesses connected systems only by authorised API; restricts sensitive notes and evidence at case level; captures immutable accountability events; applies class-specific retention and deletion policies.

## 8. Service operating model and responsibility

| Workflow step | Accountable | Responsible / consulted | Observable result |
|---|---|---|---|
| Case intake | OSC / service desk (or authorised service owner) | Requestor, channel adapters | Unique case, acknowledgement |
| Triage and ownership | OSC case owner | Service catalogue rules, specialised teams | Priority, service, accountable owner |
| Department investigation | Assigned department manager | Named task agent; other teams as needed | Task result, evidence, due date |
| Cross-department coordination | OSC case owner | All assigned task owners | Dependency tracking, escalations |
| Sensitive or formal matters | Designated restricted-case owner | Specialised authorised team | Confidential handling, restricted visibility |
| User-facing resolution | OSC case owner | Resolving teams | Consolidated response and resolution evidence |
| Confirmation and closure | OSC case owner / closure policy | Requestor | Outcome confirmed or documented exception |
| Continuous improvement | Service manager / improvement sponsor | Departments and management | Root-cause action and measured effect |

**Governance prerequisite:** OSC must have agreed authority and escalation paths to coordinate departmental work. Roles and access policies must allow specialised teams to own restricted cases without exposing them to the general OSC queue.

## 9. Non-functional design and migration acceptance gates

- Security: SSO, least-privilege authorisation, per-case restrictions, encryption, rate limiting, abuse detection, malware scanning, structured audit, patch and vulnerability alerts.
- Resilience: health probes, retries with dead-letter queue, safe restart/self-healing, tested recovery, incident runbook; fail safely when AI or connectors are unavailable.
- Integrity: transactional case updates, idempotent ingestion, versioned events, no duplicate communications, consistent SLA calculation, time zone aware audit.
- Privacy: survey anonymity preserved; no automatic re-identification; minimal context lookup; retention/export/deletion by case class and applicable obligation.
- Experience: mobile-responsive, accessible, human-readable status, no unnecessary identification forms, multilingual issue description support.
- Pilot exit: complete reconciliation, proven authorisation, validated lifecycle/notifications, audit completeness, backup restore, baseline SLA and satisfaction evidence, department sign-off.

## 10. Decisions to confirm before build

1. Which department/team owns each service class and which cases bypass the general OSC queue?
2. What authority does OSC have to escalate non-performing departments?
3. What legacy ticketing interface is available (API, export, email gateway), and what is the precise authoritative-system rule for every migration wave?
4. What are the approved SLAs, operating calendars, privacy classes and retention schedules?
5. Which legacy data must be migrated and which can remain in a controlled archive?
6. Which initial services qualify for the real-case pilot, and what measurable go/no-go criteria will leadership approve?
