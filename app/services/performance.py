"""Subcontractor performance scorecard (blueprint §6.2, ADR-0013).

Measurement is separated from judgement:
  * The scorecard is computed only from records already in the system, as of a stated date, by a published
    scoring model (weights, targets, minimum samples). Every metric keeps its formula, numerator, denominator,
    source, the records counted and what was excluded, so the score can be reproduced and challenged.
  * The reviewer's judgement (recommendation, commentary, context notes) is stored beside the score and never
    changes it.

Fairness rules from the blueprint:
  * Rates are exposure-adjusted (man-hours for HSE, value certified for NCRs).
  * Safety indicators must not reward under-reporting: near misses and observations are shown for context but are
    never scored, and downward reclassifications are flagged.
  * A metric with too small a sample is reported as "not enough data" and left out; the overall score is
    re-weighted over the dimensions that have data, and no rating is given if less than half the weight is covered.
  * Targets can differ by discipline (configuration, not code), because a piping radiography rejection rate is not
    comparable to a civil one.
"""
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (AuditEvent, CorrectiveAction, DossierItem, EvidenceLink, HseEvent, InspectionRequest,
                        ManHours, Measurement, MobilisationItem, NonConformance, Obligation, PaymentAdvice, PunchItem,
                        Subcontract, Variation)

MODEL_VERSION = "2026.1"
RATING_BANDS = [("A", 85), ("B", 70), ("C", 55), ("D", 0)]
MIN_COVERAGE = 50
RECOMMENDATIONS = ["PREFERRED", "ACCEPTABLE", "CONDITIONAL", "NOT_RECOMMENDED"]

DIMENSIONS = [  # code, title, weight
    ("SCHEDULE", "Schedule and responsiveness", 20),
    ("QUALITY", "Quality", 20),
    ("HSE", "Health, safety and environment", 25),
    ("COMMERCIAL", "Commercial discipline", 15),
    ("COORDINATION", "Documentation and coordination", 10),
    ("CLOSEOUT", "Punch and handover", 10),
]

# code: dimension, title, unit, formula, good (scores 100), poor (scores 0), minimum sample, source
METRICS = {
    "OBLIGATIONS_ON_TIME": ("SCHEDULE", "Contractual obligations met on time", "%",
                            "obligations with accepted evidence submitted by the due date / obligations due",
                            95, 60, 3, "Obligation register + evidence reviews"),
    "MOBILISATION_ON_TIME": ("SCHEDULE", "Mobilisation items closed by their due date", "%",
                             "subcontractor items verified with evidence submitted by the due date / items due",
                             95, 60, 3, "Mobilisation checklist"),
    "FIRST_PASS_INSPECTION": ("QUALITY", "First-pass inspection acceptance", "%",
                              "first inspections accepted / first inspections with a result",
                              95, 70, 3, "Inspection requests (attempt 1)"),
    "MAJOR_NCR_RATE": ("QUALITY", "Major or critical NCRs per INR 1 crore of work certified", "per crore",
                       "major + critical NCRs raised x 1,00,00,000 / work value on approved advices",
                       0, 1.0, 5000000, "NCR register + approved payment advices"),
    "NCR_CLOSURE_DAYS": ("QUALITY", "Average days to close an NCR", "days",
                         "sum(closed - raised) / NCRs closed", 14, 60, 1, "NCR register"),
    "TRIR": ("HSE", "Recordable injury rate (TRIR)", "per 200,000 h",
             "recordable injuries x 200,000 / man-hours", 0, 2.0, 50000, "HSE register + man-hours"),
    "LTIFR": ("HSE", "Lost-time injury frequency (LTIFR)", "per 1,000,000 h",
              "lost-time injuries x 1,000,000 / man-hours", 0, 2.0, 50000, "HSE register + man-hours"),
    "ACTIONS_ON_TIME": ("HSE", "Subcontractor corrective actions done by the due date", "%",
                        "subcontractor actions completed by the due date and verified / actions due",
                        95, 60, 2, "Corrective actions (quality and HSE)"),
    "MEASUREMENT_FIRST_TIME": ("COMMERCIAL", "Measurements verified without being returned", "%",
                               "measurements verified / measurements verified or returned", 100, 70, 2,
                               "Measurement sheets"),
    "NOTICES_ON_TIME": ("COMMERCIAL", "Variation notices given on time", "%",
                        "notices given by the due date / variations whose notice fell due", 100, 50, 1,
                        "Variation register (notice clock from the subcontract clause)"),
    "EVIDENCE_FIRST_TIME": ("COORDINATION", "Obligation evidence accepted first time", "%",
                            "evidence submissions accepted / submissions reviewed", 95, 60, 3,
                            "Evidence reviews"),
    "DOSSIER_FIRST_TIME": ("COORDINATION", "Handover records accepted first time", "%",
                           "records accepted with no earlier rejection / records accepted", 95, 60, 3,
                           "Handover dossier + audit ledger"),
    "PUNCH_ON_TIME": ("CLOSEOUT", "Punch items cleared by the target date", "%",
                      "items cleared on or before their target / items whose target has passed", 95, 60, 3,
                      "Punch list"),
    "PUNCH_FIRST_TIME": ("CLOSEOUT", "Punch items verified first time", "%",
                         "items verified without a return / items verified", 95, 60, 3,
                         "Punch list + audit ledger"),
}
# discipline -> metric -> (good, poor). Radiography-heavy piping work gets a wider first-pass band.
DISCIPLINE_TARGETS = {"PIPING": {"FIRST_PASS_INSPECTION": (90, 65)}}
CONTEXT_ONLY = ["near misses reported", "safety observations", "downward HSE reclassifications"]


def model_for(discipline: str) -> dict:
    over = DISCIPLINE_TARGETS.get(discipline, {})
    return {"version": MODEL_VERSION, "rating_bands": RATING_BANDS, "minimum_coverage_percent": MIN_COVERAGE,
            "dimensions": [{"code": c, "title": t, "weight": w} for c, t, w in DIMENSIONS],
            "metrics": {k: {"dimension": v[0], "title": v[1], "unit": v[2], "formula": v[3],
                            "good": over.get(k, (v[4], v[5]))[0], "poor": over.get(k, (v[4], v[5]))[1],
                            "minimum_sample": v[6], "source": v[7],
                            "discipline_override": k in over} for k, v in METRICS.items()},
            "not_scored": CONTEXT_ONLY}


def _r(x, places="0.1"):
    return float(Decimal(str(x)).quantize(Decimal(places), rounding=ROUND_HALF_UP))


def score(value, good, poor) -> float:
    """Linear between poor (0) and good (100), clamped. Works whether higher or lower is better."""
    if good == poor:
        return 100.0 if value == good else 0.0
    return _r(max(0.0, min(100.0, 100 * (value - poor) / (good - poor))))


def rating_for(overall, coverage) -> str:
    if overall is None or coverage < MIN_COVERAGE:
        return "INSUFFICIENT_DATA"
    return next(b for b, lo in RATING_BANDS if overall >= lo)


def _d(dt) -> str:
    return dt.date().isoformat() if isinstance(dt, datetime) else (dt or "")


def raw_metrics(db: Session, sub: Subcontract, asof: str) -> tuple[dict, dict]:
    """Numerators, denominators and the records behind them, as of the end of `asof` (inclusive)."""
    sid = sub.id
    out = {}

    def put(code, num, den, records, excluded="", value=None):
        out[code] = {"numerator": num, "denominator": den, "records": records, "excluded": excluded,
                     "value": value}

    # Schedule
    # An item counts once it is due OR already done by the period end: finishing early earns credit at once.
    cand = [o for o in db.scalars(select(Obligation).where(Obligation.subcontract_id == sid,
                                                           Obligation.responsible_party == "SUBCONTRACTOR"))
            if o.due_at]
    ev = {}
    for e in db.scalars(select(EvidenceLink).where(EvidenceLink.obligation_id.in_([o.id for o in cand] or [""]))):
        ev.setdefault(e.obligation_id, []).append(e)
    done_by = lambda o: any(e.review_status == "ACCEPTED" and _d(e.submitted_at) <= asof  # noqa: E731
                            for e in ev.get(o.id, []))
    obls = [o for o in cand if o.due_at <= asof or done_by(o)]
    met = [o for o in obls if any(e.review_status == "ACCEPTED" and _d(e.submitted_at) <= o.due_at
                                  for e in ev.get(o.id, []))]
    put("OBLIGATIONS_ON_TIME", len(met), len(obls), [o.obligation_number for o in obls if o not in met],
        "obligations not yet due and not yet met; EPC-side obligations and internal controls")
    mob = [m for m in db.scalars(select(MobilisationItem).where(MobilisationItem.subcontract_id == sid,
                                                                MobilisationItem.responsible_party == "SUBCONTRACTOR"))
           if m.due_date and m.status != "WAIVED"
           and (m.due_date <= asof or (m.status == "VERIFIED" and m.verified_at and _d(m.verified_at) <= asof))]
    ok = [m for m in mob if m.status == "VERIFIED" and _d(m.submitted_at) <= m.due_date]
    put("MOBILISATION_ON_TIME", len(ok), len(mob), [m.item_code for m in mob if m not in ok],
        "items not yet due and still open, EPC items and items waived under an approved exception")
    # Quality
    irs = [i for i in db.scalars(select(InspectionRequest).where(InspectionRequest.subcontract_id == sid))
           if i.attempt == 1 and i.inspected_on and i.inspected_on <= asof
           and i.status in ("ACCEPTED", "ACCEPTED_WITH_COMMENTS", "REJECTED")]
    put("FIRST_PASS_INSPECTION", sum(i.status != "REJECTED" for i in irs), len(irs),
        [i.ir_number for i in irs if i.status == "REJECTED"], "re-inspections; inspections awaiting a result")
    ncrs = [n for n in db.scalars(select(NonConformance).where(NonConformance.subcontract_id == sid))
            if n.raised_on <= asof and n.status != "VOID"]
    work = sum((a.work_value for a in db.scalars(select(PaymentAdvice).where(
        PaymentAdvice.subcontract_id == sid, PaymentAdvice.status.in_(("APPROVED", "PART_PAID", "PAID"))))
        if a.approved_at and _d(a.approved_at) <= asof), Decimal(0))
    major = [n for n in ncrs if n.severity in ("MAJOR", "CRITICAL")]
    put("MAJOR_NCR_RATE", len(major), float(work), [n.ncr_number for n in major], "voided NCRs; minor NCRs",
        value=_r(len(major) * 10000000 / float(work), "0.01") if work else None)
    closed = [n for n in ncrs if n.closed_on and n.closed_on <= asof]
    days = [(date.fromisoformat(n.closed_on) - date.fromisoformat(n.raised_on)).days for n in closed]
    put("NCR_CLOSURE_DAYS", sum(days), len(closed), [f"{n.ncr_number}: {d} d" for n, d in zip(closed, days)],
        "NCRs still open (their age is shown on the quality register)")
    # HSE
    hours = sum(h.hours for h in db.scalars(select(ManHours).where(ManHours.subcontract_id == sid))
                if f"{h.month}-01" <= asof)
    hse = [e for e in db.scalars(select(HseEvent).where(HseEvent.subcontract_id == sid)) if e.occurred_on <= asof]
    rec = [e for e in hse if e.event_type == "INCIDENT" and e.severity in
           ("MEDICAL_TREATMENT", "RESTRICTED_WORK", "LOST_TIME", "FATALITY")]
    lti = [e for e in rec if e.severity in ("LOST_TIME", "FATALITY")]
    put("TRIR", len(rec), hours, [e.event_number for e in rec], "first-aid cases",
        value=_r(len(rec) * 200000 / hours, "0.01") if hours else None)
    put("LTIFR", len(lti), hours, [e.event_number for e in lti], "",
        value=_r(len(lti) * 1000000 / hours, "0.01") if hours else None)
    acts = [a for a in db.scalars(select(CorrectiveAction).where(CorrectiveAction.subcontract_id == sid,
                                                                 CorrectiveAction.owner_party == "SUBCONTRACTOR"))
            if a.due_date <= asof or (a.status == "VERIFIED" and a.verified_on and a.verified_on <= asof)]
    on = [a for a in acts if a.status == "VERIFIED" and a.done_on and a.done_on <= a.due_date]
    put("ACTIONS_ON_TIME", len(on), len(acts), [a.action_number for a in acts if a not in on],
        "actions not yet due and still open; EPC-owned actions")
    # Commercial
    ms = [m for m in db.scalars(select(Measurement).where(Measurement.subcontract_id == sid))
          if m.status in ("VERIFIED", "RETURNED") and m.verified_at and _d(m.verified_at) <= asof]
    put("MEASUREMENT_FIRST_TIME", sum(m.status == "VERIFIED" for m in ms), len(ms),
        [m.mb_number for m in ms if m.status == "RETURNED"], "measurements awaiting verification")
    from app.services.variations import notice_status
    vs = [v for v in db.scalars(select(Variation).where(Variation.subcontract_id == sid,
                                                        Variation.initiated_by.in_(("EPC", "SUBCONTRACTOR", "EMPLOYER"))))
          if v.notice_due_on and v.notice_due_on <= asof]
    on_time = [v for v in vs if v.notice_given_on and v.notice_given_on <= v.notice_due_on]
    put("NOTICES_ON_TIME", len(on_time), len(vs), [f"{v.variation_number} ({notice_status(v)['status']})"
                                                   for v in vs if v not in on_time],
        "variations with no notice requirement or whose notice is not yet due")
    # Coordination
    allobl = [o.id for o in db.scalars(select(Obligation).where(Obligation.subcontract_id == sid))]
    revs = [e for e in db.scalars(select(EvidenceLink).where(EvidenceLink.obligation_id.in_(allobl or [""])))
            if e.review_status in ("ACCEPTED", "REJECTED") and _d(e.submitted_at) <= asof]
    put("EVIDENCE_FIRST_TIME", sum(e.review_status == "ACCEPTED" for e in revs), len(revs),
        [f"rejected submission {e.id[:8]}" for e in revs if e.review_status == "REJECTED"], "submissions not yet reviewed")
    dos = {d.id: d for d in db.scalars(select(DossierItem).where(DossierItem.subcontract_id == sid))}
    rej = _rejected_ids(db, "dossier.reviewed", "DossierItem", list(dos), asof, lambda a: (a or {}).get("status") == "REJECTED")
    acc = [d for d in dos.values() if d.status == "ACCEPTED" and d.reviewed_at and _d(d.reviewed_at) <= asof]
    put("DOSSIER_FIRST_TIME", sum(d.id not in rej for d in acc), len(acc),
        [d.item_code for d in acc if d.id in rej], "records marked not applicable; records not yet accepted")
    # Closeout
    pun = [p for p in db.scalars(select(PunchItem).where(PunchItem.subcontract_id == sid)) if p.status != "VOID"]
    due = [p for p in pun if p.target_date and (p.target_date <= asof or (p.cleared_on and p.cleared_on <= asof))]
    clr = [p for p in due if p.cleared_on and p.cleared_on <= p.target_date]
    put("PUNCH_ON_TIME", len(clr), len(due), [p.punch_number for p in due if p not in clr],
        "items without a target date; items not yet due and still open; voided items")
    ret = _rejected_ids(db, "punch.returned", "PunchItem", [p.id for p in pun], asof)
    ver = [p for p in pun if p.status == "VERIFIED" and p.verified_on and p.verified_on <= asof]
    put("PUNCH_FIRST_TIME", sum(p.id not in ret for p in ver), len(ver), [p.punch_number for p in ver if p.id in ret],
        "items not yet verified")
    context = {"hse_context": {"near_misses": sum(e.event_type == "NEAR_MISS" for e in hse),
                               "observations": sum(e.event_type in ("UNSAFE_ACT", "UNSAFE_CONDITION", "GOOD_PRACTICE")
                                                   for e in hse),
                               "downward_reclassifications": sum(any(h.get("downgrade") for h in
                                                                     (e.classification_history or [])) for e in hse)},
               "man_hours": hours, "work_certified": str(work)}
    return out, context


def _rejected_ids(db, action, obj_type, ids, asof, pred=lambda after: True) -> set:
    if not ids:
        return set()
    return {e.object_id for e in db.scalars(select(AuditEvent).where(AuditEvent.action == action,
                                                                     AuditEvent.object_type == obj_type,
                                                                     AuditEvent.object_id.in_(ids)))
            if _d(e.occurred_at) <= asof and pred(e.after)}


def _thin(unit, den, minimum) -> str:
    what = {"per crore": "work certified INR", "per 200,000 h": "man-hours", "per 1,000,000 h": "man-hours"}.get(unit, "records")
    return f"not enough data: {what} {den or 0:,.0f}, minimum {minimum:,}"


def compute(db: Session, sub: Subcontract, asof: str, model: dict) -> dict:
    raw, ctx = raw_metrics(db, sub, asof)
    metrics = []
    for code, m in model["metrics"].items():
        r = raw[code]
        den = r["denominator"]
        enough = bool(den) and den >= m["minimum_sample"]
        if r["value"] is not None:
            value = r["value"]
        elif m["unit"] == "%":
            value = _r(100 * r["numerator"] / den) if den else None
        else:
            value = _r(r["numerator"] / den) if den else None
        metrics.append({"code": code, "dimension": m["dimension"], "title": m["title"], "unit": m["unit"],
                        "formula": m["formula"], "source": m["source"], "numerator": r["numerator"],
                        "denominator": den, "value": value, "good": m["good"], "poor": m["poor"],
                        "minimum_sample": m["minimum_sample"], "scored": enough and value is not None,
                        "score": score(value, m["good"], m["poor"]) if enough and value is not None else None,
                        "records": r["records"][:25], "records_total": len(r["records"]), "excluded": r["excluded"],
                        "note": "" if enough else _thin(m["unit"], den, m["minimum_sample"])})
    dims, wsum, total = [], 0, 0.0
    for d in model["dimensions"]:
        ms = [m for m in metrics if m["dimension"] == d["code"] and m["scored"]]
        s = _r(sum(m["score"] for m in ms) / len(ms)) if ms else None
        dims.append({"code": d["code"], "title": d["title"], "weight": d["weight"], "score": s,
                     "metrics_scored": len(ms), "metrics_total": sum(m["dimension"] == d["code"] for m in metrics)})
        if s is not None:
            wsum += d["weight"]
            total += s * d["weight"]
    coverage = _r(100 * wsum / sum(d["weight"] for d in model["dimensions"]))
    overall = _r(total / wsum) if wsum and coverage >= MIN_COVERAGE else None   # no headline number on thin data
    return {"metrics": metrics, "dimensions": dims, "overall_score": overall, "coverage_percent": coverage,
            "rating": rating_for(overall, coverage), "context_extra": ctx}
