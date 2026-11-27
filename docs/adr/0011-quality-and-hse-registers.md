# ADR-0011 — Quality and HSE registers

**Status:** Accepted · 27 Nov 2026

## Context
Blueprint layer 4A (QA/QC, HSE), §2.2-D (field-generated evidence: inspection requests, NCRs, incidents, near
misses, corrective actions), §6.2 (performance measured from defined, auditable records; safety indicators must
not reward under-reporting; exposure-adjusted rates) and the knowledge-graph principle that quality, execution
and commercial records share identifiers.

## Decision
1. **Inspection requests** (`assurance_inspection_requests`) against an ITP step and point (hold / witness /
   review / surveillance), optionally a BOQ item. The result (accepted, accepted with comments, rejected) needs the
   inspection report and is recorded by QA — never by whoever requested it; comments are required unless accepted.
   A rejected inspection can be re-inspected once (attempt 2, 3 …) or raise an NCR.
2. **NCRs** (`assurance_ncrs`): severity, requirement not met, evidence. Major and critical NCRs **hold payment**
   for their BOQ item by default (a payment advice including that BOQ item is refused with `NCR_PAYMENT_HOLD`
   until the NCR is closed). Lifecycle: OPEN → DISPOSITION_PROPOSED (root cause, rework / repair / use-as-is with
   technical justification / reject-replace, cost responsibility; by site or contracts) → IN_CORRECTION (approved
   by QA, not the proposer) → CLOSED (QA, all corrective actions verified, closure evidence). VOID only from OPEN,
   by a QA person other than the raiser.
3. **HSE events** (`assurance_hse_events`): incident (with injury severity first aid → fatality), near miss, unsafe
   act / condition, environmental, property damage, good practice. Anyone working on the project can report;
   nothing is deleted; only a count of persons affected is stored (no names or medical details). Recordable
   injuries, environmental and property-damage events need an investigation (report required for recordables)
   before closing. **Reclassification** keeps the full history; a downgrade cannot be made by the reporter and is
   counted in the KPIs.
4. **Corrective actions** (`assurance_corrective_actions`), shared by NCRs and HSE events: owner (subcontractor /
   EPC), due date, evidence when done, verified by QA (NCR) or HSE (HSE event) — not by whoever completed it;
   reopened with a reason.
5. **Man-hours** per subcontract and month (`assurance_manhours`) are the exposure denominator.
6. **KPIs with definitions** (`/subcontracts/{id}/assurance-kpis`, also project level): first-pass inspection
   acceptance (re-inspections excluded), open NCRs, average age of open NCRs, average days to close, corrective-
   action closure and overdue, TRIR (per 200,000 h), LTIFR (per 1,000,000 h), near misses (more reports is not a
   worse score), observations, downward reclassifications. Each KPI returns its formula, numerator, denominator,
   source and notes, so the subcontractor scorecard can be reproduced and challenged.
7. **Trace:** inspection GAVE_RISE_TO NCR (EVIDENCED_BY the report) → CORRECTED_BY actions → AFFECTS payment hold →
   CLOSED_BY closure evidence. Dashboard: pending inspections, open NCRs, NCRs holding payment, recordables, near
   misses, events awaiting investigation, open and overdue actions.

## Consequences
- Demo: SC-101-01 IR-001 accepted, IR-002 rejected → major NCR-001 holding payment for BOQ 2.01 (repair done,
  awaiting QA verification; re-inspection IR-003 requested); NCR-002 minor, closed. HSE-001 near miss and HSE-002
  first aid closed; HSE-003 reported as first aid, reclassified upward to medical treatment and investigated;
  HSE-004 unsafe condition with an EPC action due. Man-hours for SC-101-01 and SC-101-03.
- Not yet included: daily progress reports, permits to work, photo capture from mobile, punch lists (closeout).

## Tests
`tests/test_assurance.py` (9): inspection evidence and segregation, re-inspection chain and first-pass KPI, NCR
lifecycle and segregation, payment hold until closure, void rules, reporting and severity rules, reclassification
history and downgrade counting, HSE closure rules with LTIFR, man-hours, KPI definitions and access.
