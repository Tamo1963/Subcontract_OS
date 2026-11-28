"""Closeout: punch lists, handover dossier, completion and final certificates, retention release and the final
account (blueprint 5.2 "Closeout", 5.4 step 10, ADR-0012).

Sequence (each step gated, nothing waived silently):
  1. Punch items are raised at walk-down. A cleared item closes only when a second person verifies it against
     evidence. Category A blocks completion; B blocks the final certificate; C must still be cleared or voided
     with a reason before the final certificate.
  2. The handover dossier register is generated from a standard list plus a discipline pack (configuration, not
     code). Each record is reviewed by someone other than the person who submitted it.
  3. The COMPLETION certificate is proposed with the signed certificate attached and issued by a contracts
     approver who did not propose it. Its gate checks are re-run at issue and frozen into the certificate.
     Issue starts the defects liability period (months from the payment terms).
  4. Retention: the completion share (percentage from the payment terms) is released on a payment advice that
     cites the completion certificate; the balance is released against the FINAL certificate. A release follows
     the normal advice -> approver -> accounts -> receipt route and can never be advised twice.
  5. The FINAL certificate needs the defects period to have ended and every punch item, NCR, corrective action,
     HSE event and dossier record closed.
  6. The final account statement is computed from approved records. It is agreed by an approver (not its
     preparer) with the subcontractor's signed acceptance attached, which freezes the statement. It closes, and
     the subcontract becomes CLOSED, only when retention is fully released and accounts has paid everything.
"""
import calendar
from datetime import date
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (Amendment, CloseoutCertificate, CorrectiveAction, DossierItem, HseEvent, InspectionRequest,
                        Measurement, NonConformance, PaymentAdvice, PaymentTerms, PunchItem, Subcontract, Variation)
from app.services import payments as P
from app.services.assurance import NCR_OPEN

PUNCH_CATEGORIES = {"A": "Must be cleared before completion",
                    "B": "Must be cleared before the final certificate",
                    "C": "Minor; cleared or voided with a reason before the final certificate"}
PUNCH_DONE = ("VERIFIED", "VOID")
DOSSIER_DONE = ("ACCEPTED", "NOT_APPLICABLE")
CERT_KINDS = ["COMPLETION", "FINAL"]
QA, CON, SITE, HSE = ["qaqc_manager"], ["contracts_manager"], ["construction_manager", "project_coordinator"], ["hse_manager"]

# code, title, required for, mandatory, reviewer roles
STANDARD = [
    ("HD-01", "As-built drawings (marked up and approved)", "COMPLETION", True, QA + SITE),
    ("HD-02", "Inspection and test records against the approved ITPs", "COMPLETION", True, QA),
    ("HD-03", "Material certificates and traceability register", "COMPLETION", True, QA),
    ("HD-04", "NCR register with closure evidence", "COMPLETION", True, QA),
    ("HD-05", "Punch-list close-out record (category A)", "COMPLETION", True, QA + SITE),
    ("HD-06", "Site clearance and demobilisation record", "COMPLETION", True, SITE + HSE),
    ("HD-07", "Warranties and guarantees from the subcontractor and its suppliers", "COMPLETION", True, CON),
    ("HD-08", "Operation and maintenance information (where in scope)", "COMPLETION", False, QA + SITE),
    ("HD-09", "Spare parts and special tools handed over (where in scope)", "COMPLETION", False, SITE),
    ("HD-10", "HSE close-out statement (incidents closed, statutory returns filed)", "COMPLETION", True, HSE),
    ("HD-11", "Defects period close-out (all notified defects made good)", "FINAL", True, QA + SITE),
    ("HD-12", "Statutory clearances for the workforce (wages, social-security dues settled)", "FINAL", True, CON),
]
DISCIPLINE_PACKS = {
    "PIPING": [("PIP-H1", "Test packs (hydro / pneumatic) signed and reinstated", "COMPLETION", True, QA),
               ("PIP-H2", "Weld map, welder log and NDT reports", "COMPLETION", True, QA),
               ("PIP-H3", "Line flushing / cleaning and reinstatement records", "COMPLETION", True, QA)],
    "MECHANICAL": [("MEC-H1", "Alignment, grouting and pre-commissioning records", "COMPLETION", True, QA)],
    "CIVIL": [("CIV-H1", "Concrete cube test register and pour cards", "COMPLETION", True, QA),
              ("CIV-H2", "Survey and level records of the finished works", "COMPLETION", True, QA + SITE)],
    "ELECTRICAL": [("ELE-H1", "Cable schedules, megger and termination records", "COMPLETION", True, QA),
                   ("ELE-H2", "Earthing test results", "COMPLETION", True, QA)],
}


def err(status, code, message, **extra):
    raise HTTPException(status, {"code": code, "message": message, **extra})


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def generate_dossier(db: Session, sub: Subcontract) -> list[DossierItem]:
    existing = {i.item_code for i in db.scalars(select(DossierItem).where(DossierItem.subcontract_id == sub.id))}
    rows = STANDARD + DISCIPLINE_PACKS.get(sub.discipline, [])
    n = len(existing)
    made = []
    for code, title, req, mand, roles in rows:
        if code in existing:
            continue
        n += 1
        it = DossierItem(subcontract_id=sub.id, item_code=code, line_no=n, title=title, required_for=req,
                         mandatory=mand, reviewer_roles=roles)
        db.add(it)
        made.append(it)
    return made


def certificate(db: Session, sid: str, kind: str, issued_only=True) -> CloseoutCertificate | None:
    c = db.scalar(select(CloseoutCertificate).where(CloseoutCertificate.subcontract_id == sid,
                                                    CloseoutCertificate.kind == kind))
    return c if c and (c.status == "ISSUED" or not issued_only) else None


def _check(code, label, ok, detail, items=()):
    return {"code": code, "label": label, "ok": bool(ok), "detail": detail, "items": list(items)}


def gates(db: Session, sub: Subcontract, kind: str, today: date | None = None) -> list[dict]:
    """Every check a certificate must pass, with the records that block it (never a bare yes/no)."""
    today = today or date.today()
    sid = sub.id
    punches = list(db.scalars(select(PunchItem).where(PunchItem.subcontract_id == sid)))
    ncrs = list(db.scalars(select(NonConformance).where(NonConformance.subcontract_id == sid)))
    dossier = list(db.scalars(select(DossierItem).where(DossierItem.subcontract_id == sid)))
    out = []
    if kind == "COMPLETION":
        out.append(_check("WORK_STARTED", "Work has started on the subcontract", sub.status == "ACTIVE",
                          f"subcontract is {sub.status}"))
        a_open = [p for p in punches if p.category == "A" and p.status not in PUNCH_DONE]
        out.append(_check("PUNCH_A", "No open category A punch items", not a_open, f"{len(a_open)} open",
                          [p.punch_number for p in a_open]))
        bad = [n for n in ncrs if n.status in NCR_OPEN and n.severity in ("MAJOR", "CRITICAL")]
        out.append(_check("NCR_MAJOR", "No open major or critical NCRs", not bad, f"{len(bad)} open",
                          [n.ncr_number for n in bad]))
        irs = list(db.scalars(select(InspectionRequest).where(InspectionRequest.subcontract_id == sid)))
        reinspected = {i.previous_ir_id for i in irs if i.previous_ir_id}
        pending = [i for i in irs if i.status == "REQUESTED" or (i.status == "REJECTED" and i.id not in reinspected)]
        out.append(_check("INSPECTIONS", "No inspection awaiting a result or a re-inspection", not pending,
                          f"{len(pending)} outstanding", [i.ir_number for i in pending]))
        stage = [d for d in dossier if d.required_for == "COMPLETION" and d.mandatory]
    else:
        comp = certificate(db, sid, "COMPLETION")
        out.append(_check("COMPLETION_ISSUED", "Completion certificate issued", comp,
                          comp.certificate_number if comp else "not issued"))
        ends = comp.defects_period_ends if comp else None
        out.append(_check("DEFECTS_PERIOD", "Defects liability period has ended",
                          ends is not None and ends <= today.isoformat(), f"ends {ends}" if ends else "not started"))
        p_open = [p for p in punches if p.status not in PUNCH_DONE]
        out.append(_check("PUNCH_ALL", "Every punch item verified or voided", not p_open, f"{len(p_open)} open",
                          [f"{p.punch_number} ({p.category})" for p in p_open]))
        n_open = [n for n in ncrs if n.status in NCR_OPEN]
        out.append(_check("NCR_ALL", "Every NCR closed", not n_open, f"{len(n_open)} open",
                          [n.ncr_number for n in n_open]))
        acts = [a for a in db.scalars(select(CorrectiveAction).where(CorrectiveAction.subcontract_id == sid))
                if a.status != "VERIFIED"]
        out.append(_check("ACTIONS", "Every corrective action verified", not acts, f"{len(acts)} open",
                          [a.action_number for a in acts]))
        hse = [e for e in db.scalars(select(HseEvent).where(HseEvent.subcontract_id == sid)) if e.status != "CLOSED"]
        out.append(_check("HSE", "Every HSE event closed", not hse, f"{len(hse)} open", [e.event_number for e in hse]))
        stage = [d for d in dossier if d.mandatory]
    missing = [d for d in stage if d.status not in DOSSIER_DONE]
    out.append(_check("DOSSIER", f"Mandatory handover records accepted ({'completion' if kind == 'COMPLETION' else 'all'})",
                      dossier and not missing,
                      "dossier register not generated" if not dossier else
                      f"{len(stage) - len(missing)} of {len(stage)} accepted" + ("; outstanding" if missing else ""),
                      [d.item_code for d in missing]))
    return out


# ---------------------------------------------------------------- retention
def retention_figures(db: Session, sid: str) -> dict:
    held = sum((a.retention_amount for a in db.scalars(select(PaymentAdvice).where(
        PaymentAdvice.subcontract_id == sid, PaymentAdvice.status.in_(P.APPROVED_STATES)))), P.ZERO)
    on_live = P.retention_released(db, sid, P.LIVE)
    approved = P.retention_released(db, sid, P.APPROVED_STATES)
    paid = sum((a.paid_amount for a in db.scalars(select(PaymentAdvice).where(
        PaymentAdvice.subcontract_id == sid, PaymentAdvice.status == "PAID"))
        if any(l.source_type == "RETENTION_RELEASE" and l.active for l in a.lines)), P.ZERO)
    return {"held": P.q(held), "released_on_live_advices": P.q(on_live), "released_approved": P.q(approved),
            "balance": P.q(held - approved), "release_advices_paid": P.q(paid)}


def retention_release_due(db: Session, sub: Subcontract, cert_id: str) -> tuple[CloseoutCertificate, Decimal]:
    cert = db.get(CloseoutCertificate, cert_id)
    if not cert or cert.subcontract_id != sub.id:
        err(422, "NOT_THIS_SUBCONTRACT", "That certificate does not belong to this subcontract")
    if cert.status != "ISSUED":
        err(409, "CERTIFICATE_NOT_ISSUED", f"{cert.certificate_number} is {cert.status}; retention is released only "
            "against an issued certificate")
    if cert.id in P.advised_sources(db, sub.id, "RETENTION_RELEASE"):
        err(409, "ALREADY_RELEASED", f"Retention against {cert.certificate_number} is already on a payment advice")
    if db.scalar(select(PaymentAdvice.id).where(PaymentAdvice.subcontract_id == sub.id,
                                                PaymentAdvice.status.in_(("DRAFT", "SUBMITTED")))):
        err(409, "ADVICE_PENDING", "Approve or cancel the advices awaiting approval first, so that the retention "
            "held is final when the release is calculated")
    f = retention_figures(db, sub.id)
    available = f["held"] - f["released_on_live_advices"]
    if cert.kind == "COMPLETION":
        t = db.get(PaymentTerms, sub.id)
        pct = Decimal(t.retention_release_on_completion_percent if t else 0) / 100
        amount = P.q(min(f["held"] * pct, available))
    else:
        amount = P.q(available)
    if amount <= 0:
        err(409, "NOTHING_TO_RELEASE", f"No retention available to release (held {f['held']}, already released "
            f"{f['released_on_live_advices']})")
    return cert, amount


# ---------------------------------------------------------------- final account
def statement(db: Session, sub: Subcontract) -> dict:
    sid = sub.id
    advs = list(db.scalars(select(PaymentAdvice).where(PaymentAdvice.subcontract_id == sid)
                           .order_by(PaymentAdvice.advice_number)))
    ok = [a for a in advs if a.status in P.APPROVED_STATES]
    s = lambda x: str(P.q(x))  # noqa: E731
    tot = lambda k: sum((getattr(a, k) for a in ok), P.ZERO)  # noqa: E731
    original = Decimal((sub.baseline or {}).get("contract_value", sub.contract_value))
    amends = [a for a in db.scalars(select(Amendment).where(Amendment.subcontract_id == sid,
                                                            Amendment.status == "APPROVED"))
              if a.field == "contract_value"]
    variations = list(db.scalars(select(Variation).where(Variation.subcontract_id == sid)))
    inc = [v for v in variations if v.status in ("INCORPORATED", "CLOSED") and v.amendment_id]
    ret = retention_figures(db, sid)
    work = tot("work_value")
    return {
        "currency": sub.currency,
        "original_value": s(original),
        "approved_amendments": [{"number": a.amendment_number, "from": a.old_value, "to": a.new_value,
                                 "reason": a.reason} for a in amends],
        "variations_incorporated": [{"number": v.variation_number, "title": v.title, "amount": s(v.approved_amount)}
                                    for v in inc],
        "current_value": s(sub.contract_value),
        "work_certified": s(work),
        "difference_to_current_value": s(work - sub.contract_value),
        "deductions": s(tot("other_deductions")),
        "advance_paid": s(tot("advance_amount")),
        "advance_recovered": s(tot("advance_recovery")),
        "advance_outstanding": s(tot("advance_amount") - tot("advance_recovery")),
        "retention_held": s(ret["held"]),
        "retention_released": s(ret["released_approved"]),
        "retention_balance": s(ret["balance"]),
        "gst": s(tot("gst_amount")),
        "tds": s(tot("tds_amount")),
        "net_approved": s(tot("net_payable")),
        "paid": s(tot("paid_amount")),
        "with_accounts": s(tot("net_payable") - tot("paid_amount")),
        "advices": [{"number": a.advice_number, "status": a.status, "net_payable": s(a.net_payable),
                     "paid": s(a.paid_amount)} for a in advs if a.status != "CANCELLED"],
        "formula": "work certified = sum of approved advices' work value; retention balance = retention held - "
                   "retention released on approved advices; with accounts = net approved - paid",
    }


def final_account_blockers(db: Session, sub: Subcontract, stage: str) -> list[dict]:
    """stage AGREE: everything must be settled except the last payments; stage CLOSE: nothing left to pay."""
    sid = sub.id
    st = statement(db, sub)
    out = []
    if stage == "AGREE":
        fin = certificate(db, sid, "FINAL")
        out.append(_check("FINAL_ISSUED", "Final certificate issued", fin, fin.certificate_number if fin else "not issued"))
        from app.services.variations import OPEN_STATES
        vs = [v for v in db.scalars(select(Variation).where(Variation.subcontract_id == sid))
              if v.status in OPEN_STATES or v.status == "APPROVED"]
        out.append(_check("VARIATIONS", "No variation still open or approved but not incorporated", not vs,
                          f"{len(vs)} unresolved", [v.variation_number for v in vs]))
        ms = list(db.scalars(select(Measurement).where(Measurement.subcontract_id == sid,
                                                       Measurement.status == "SUBMITTED")))
        out.append(_check("MEASUREMENTS", "No measurement awaiting verification", not ms, f"{len(ms)} awaiting",
                          [m.mb_number for m in ms]))
        taken = P.advised_sources(db, sid, "MEASUREMENT")
        unadv = [m for m in db.scalars(select(Measurement).where(Measurement.subcontract_id == sid,
                                                                 Measurement.status == "VERIFIED"))
                 if any(l.id not in taken for l in m.lines)]
        vtaken = P.advised_sources(db, sid, "VARIATION")
        unv = [v for v in db.scalars(select(Variation).where(Variation.subcontract_id == sid))
               if v.status in ("INCORPORATED", "CLOSED") and v.amendment_id and v.id not in vtaken]
        out.append(_check("UNADVISED", "All verified work and incorporated variations are on a payment advice",
                          not unadv and not unv, f"{len(unadv) + len(unv)} not advised",
                          [m.mb_number for m in unadv] + [v.variation_number for v in unv]))
        pend = list(db.scalars(select(PaymentAdvice).where(PaymentAdvice.subcontract_id == sid,
                                                           PaymentAdvice.status.in_(("DRAFT", "SUBMITTED")))))
        out.append(_check("ADVICES", "No payment advice awaiting approval", not pend, f"{len(pend)} pending",
                          [a.advice_number for a in pend]))
        out.append(_check("ADVANCE", "Advance fully recovered", Decimal(st["advance_outstanding"]) == 0,
                          f"outstanding {st['advance_outstanding']}"))
    else:
        out.append(_check("RETENTION", "Retention fully released", Decimal(st["retention_balance"]) == 0,
                          f"balance {st['retention_balance']}"))
        unpaid = [a for a in db.scalars(select(PaymentAdvice).where(PaymentAdvice.subcontract_id == sid,
                                                                    PaymentAdvice.status.in_(("DRAFT", "SUBMITTED",
                                                                                              "APPROVED", "PART_PAID"))))]
        out.append(_check("PAID", "Every payment advice paid (receipts uploaded) or cancelled", not unpaid,
                          f"with accounts {st['with_accounts']}", [a.advice_number for a in unpaid]))
    return out
