# ADR-0012 — Closeout: punch list, handover dossier, certificates, retention release and final account

**Status:** Accepted · 28 Nov 2026

## Context
Blueprint §5.2 (closeout workflow: punch list, quality dossier, final account and releases), §5.4 step 10
(retention and securities released when contractually due), §2.2-D (punch lists, handover dossiers, as-builts,
completion certificates) and the closeout KPIs in §6.2 (dossier completeness, outstanding punch items). Payments
follow the organisation's process already in place (ADR-0010): payment advice → approver → accounts pays outside
the system and uploads the receipt.

## Decision
1. **Punch list** (`closeout_punch_items`): category A (before completion), B (before the final certificate),
   C (minor). OPEN → CLEARED (site, with evidence) → VERIFIED by a second person (QA/QC or construction, never
   the person who cleared it); a return sends it back to OPEN with the reason. VOID only with a reason; nothing is
   deleted.
2. **Handover dossier** (`closeout_dossier_items`): generated on request from a standard list plus a discipline
   pack (piping test packs, weld maps; civil cube registers; electrical megger and earthing records) — configuration,
   not code paths. Each record is required for COMPLETION or FINAL and is accepted by its reviewer role, not by
   the submitter. Only non-mandatory records can be marked not applicable, with a reason.
3. **Certificates** (`closeout_certificates`), one COMPLETION and one FINAL per subcontract. Proposed by contracts or
   construction with the signed certificate attached; issued by a contracts approver who did not propose it. The
   gate checks are run at proposal and again at issue, and the result is frozen into the certificate.
   - COMPLETION: work started; no open category A punch items; no open major/critical NCRs; no inspection awaiting
     a result or a re-inspection; completion dossier records accepted. Issue starts the defects liability period
     (months from the payment terms).
   - FINAL: completion issued; defects period ended; every punch item, NCR, corrective action and HSE event of the
     subcontract closed; all mandatory dossier records accepted.
4. **Retention release** uses the normal payment advice. A `RETENTION_RELEASE` line cites an issued certificate:
   COMPLETION releases the configured share (`retention_release_on_completion_percent`, default 50) of retention
   held on approved advices; FINAL releases the balance. A release is money already earned and taxed — no
   retention, GST or TDS is applied to it — and it is part of the stored calculation, so PAY-01 recalculation still
   reconciles. It can be advised only once per certificate (cancelling the advice frees it), and not while other
   advices await approval (the held amount must be final).
5. **Final account** (`closeout_final_accounts`): the statement is computed from approved records (original and
   current value, amendments, incorporated variations, work certified, deductions, advance, retention held and
   released, GST, TDS, net approved, paid, with accounts). DRAFT → SUBMITTED (commercial) → AGREED by a contracts
   approver who did not prepare it, with the subcontractor's signed acceptance / no-claim certificate attached; the
   statement is frozen at agreement. To agree: final certificate issued, no open or unincorporated variation, no
   measurement awaiting verification, all verified work and incorporated variations advised, no advice awaiting
   approval, advance fully recovered. To CLOSE: retention balance zero and every advice paid (receipts uploaded).
   Closing sets the subcontract to **CLOSED**; after that nothing more can be raised on it.
6. **Read models:** `/subcontracts/{id}/closeout` (stage, punch list, dossier, both gates with the blocking
   records, retention, final account with agree/close checks), `/projects/{id}/closeout`, a trace endpoint
   (certificate EVIDENCED_BY signed copy; advice RELEASES_RETENTION_AGAINST certificate; final account SETTLES
   subcontract, ACCEPTED_BY acceptance document) and a dashboard card.

## Consequences
- Migration 0009 adds four tables and two payment-terms columns (server defaults 50 % and 12 months for existing
  rows).
- Demo: SC-101-01 has a punch walk-down (two category A items open, one cleared awaiting verification) and a
  part-assembled dossier, so its completion gate shows what blocks it. A new small subcontract **SC-101-04**
  (temporary site facilities, Deccan Civil) runs the full closeout: completion certificate, 50 % retention release
  paid, 3-month defects period ended, final certificate, balance of retention approved and **with accounts**, final
  account agreed. Paying that last advice lets the final account — and the subcontract — close.
- Gate checks are deterministic rules over records; they do not judge whether a certificate is contractually
  correct. The signed certificate remains the governing document.
- Not yet included: performance-security (bank guarantee) return tracking, warranty-claim register during the
  defects period, partial (sectional) completion certificates.

## Tests
`tests/test_closeout.py` (11): punch verification and segregation, void with reason; dossier template, independent
review, mandatory records; completion gate listing blocking records, issue by another person, frozen snapshot,
defects-period end; duplicate/future certificates refused; retention released once per certificate, no GST/TDS,
recalculation reconciles; release needs an issued certificate; final gate waits for the defects period; final
account agree checks, evidence and segregation, return; close only when everything is paid → subcontract CLOSED;
portfolio view, access and trace.
