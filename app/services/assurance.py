"""Quality (inspections, NCRs) and HSE (incidents, near misses, observations) registers - ADR-0011.

Principles from the blueprint (6.2): performance is measured from defined, auditable records, not impressions;
every KPI states its calculation, numerator, denominator and source; safety indicators must not reward
under-reporting (events are never deleted, reclassification keeps history and downgrades are counted);
rates are exposure-adjusted (man-hours).
"""
from datetime import date

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CorrectiveAction, HseEvent, InspectionRequest, ManHours, NonConformance

INSPECTION_POINTS = ["HOLD", "WITNESS", "REVIEW", "SURVEILLANCE"]
IR_RESULTS = ["ACCEPTED", "ACCEPTED_WITH_COMMENTS", "REJECTED"]
SEVERITIES = ["MINOR", "MAJOR", "CRITICAL"]
DISPOSITIONS = ["REWORK", "REPAIR", "USE_AS_IS", "REJECT_REPLACE"]
COST_PARTIES = ["SUBCONTRACTOR", "EPC", "SHARED", "OTHER"]
NCR_OPEN = ("OPEN", "DISPOSITION_PROPOSED", "IN_CORRECTION")
HSE_TYPES = ["INCIDENT", "NEAR_MISS", "UNSAFE_ACT", "UNSAFE_CONDITION", "ENVIRONMENTAL", "PROPERTY_DAMAGE",
             "GOOD_PRACTICE"]
INJURY_SEVERITIES = ["FIRST_AID", "MEDICAL_TREATMENT", "RESTRICTED_WORK", "LOST_TIME", "FATALITY"]
RECORDABLE = {"MEDICAL_TREATMENT", "RESTRICTED_WORK", "LOST_TIME", "FATALITY"}
INVESTIGATION_REQUIRED = RECORDABLE | {"ENVIRONMENTAL", "PROPERTY_DAMAGE"}


def err(status, code, message, **extra):
    raise HTTPException(status, {"code": code, "message": message, **extra})


def iso(d, field, allow_future=False):
    try:
        v = date.fromisoformat(d).isoformat()
    except (TypeError, ValueError):
        err(422, "INVALID_DATE", f"{field} must be YYYY-MM-DD")
    if not allow_future and v > date.today().isoformat():
        err(422, "FUTURE_DATE", f"{field} cannot be in the future")
    return v


def check_severity(event_type: str, severity: str) -> None:
    if event_type not in HSE_TYPES:
        err(422, "INVALID_TYPE", f"Use one of {HSE_TYPES}")
    if event_type == "INCIDENT" and severity not in INJURY_SEVERITIES:
        err(422, "SEVERITY_REQUIRED", f"An injury incident needs a severity: {INJURY_SEVERITIES}")
    if event_type != "INCIDENT" and severity != "NONE":
        err(422, "SEVERITY_NOT_APPLICABLE", "Severity classes apply to injury incidents only (use NONE)")


def needs_investigation(e: HseEvent) -> bool:
    return e.severity in INVESTIGATION_REQUIRED or e.event_type in INVESTIGATION_REQUIRED


def is_recordable(e: HseEvent) -> bool:
    return e.event_type == "INCIDENT" and e.severity in RECORDABLE


def payment_holds(db: Session, subcontract_id: str) -> list[NonConformance]:
    return list(db.scalars(select(NonConformance).where(NonConformance.subcontract_id == subcontract_id,
                                                        NonConformance.status.in_(NCR_OPEN),
                                                        NonConformance.hold_payment.is_(True))))


def actions_for(db: Session, source_type: str, source_id: str) -> list[CorrectiveAction]:
    return list(db.scalars(select(CorrectiveAction).where(CorrectiveAction.source_type == source_type,
                                                          CorrectiveAction.source_id == source_id)
                           .order_by(CorrectiveAction.action_number)))


def next_number(db: Session, model, scope_col, scope_val, prefix: str, field: str) -> str:
    n = len(list(db.scalars(select(getattr(model, "id")).where(getattr(model, scope_col) == scope_val)))) + 1
    return f"{prefix}-{n:03d}"


# ---------------------------------------------------------------- KPIs with definitions
def _kpi(name, value, formula, numerator, denominator, source, unit="", note=""):
    return {"name": name, "value": value, "unit": unit, "formula": formula, "numerator": numerator,
            "denominator": denominator, "source": source, "note": note}


def kpis(db: Session, subcontract_ids: list[str], today: date | None = None, project_id: str | None = None) -> list[dict]:
    """project_id given: HSE events include project-wide ones (no subcontract)."""
    today = today or date.today()
    t = today.isoformat()
    irs = list(db.scalars(select(InspectionRequest).where(InspectionRequest.subcontract_id.in_(subcontract_ids))))
    first = [i for i in irs if i.attempt == 1 and i.status in IR_RESULTS]
    passed = [i for i in first if i.status != "REJECTED"]
    ncrs = list(db.scalars(select(NonConformance).where(NonConformance.subcontract_id.in_(subcontract_ids))))
    open_ncrs = [n for n in ncrs if n.status in NCR_OPEN]
    closed = [n for n in ncrs if n.status == "CLOSED" and n.closed_on]
    ages = [(today - date.fromisoformat(n.raised_on)).days for n in open_ncrs]
    to_close = [(date.fromisoformat(n.closed_on) - date.fromisoformat(n.raised_on)).days for n in closed]
    acts = list(db.scalars(select(CorrectiveAction).where(CorrectiveAction.project_id == project_id) if project_id else
                           select(CorrectiveAction).where(CorrectiveAction.subcontract_id.in_(subcontract_ids))))
    overdue = [a for a in acts if a.status != "VERIFIED" and a.due_date < t]
    ev = list(db.scalars(select(HseEvent).where(HseEvent.project_id == project_id) if project_id else
                         select(HseEvent).where(HseEvent.subcontract_id.in_(subcontract_ids))))
    rec = [e for e in ev if is_recordable(e)]
    lti = [e for e in ev if e.event_type == "INCIDENT" and e.severity in ("LOST_TIME", "FATALITY")]
    near = [e for e in ev if e.event_type == "NEAR_MISS"]
    obs = [e for e in ev if e.event_type in ("UNSAFE_ACT", "UNSAFE_CONDITION", "GOOD_PRACTICE")]
    downgraded = [e for e in ev if any(h.get("downgrade") for h in (e.classification_history or []))]
    hours = sum(h.hours for h in db.scalars(select(ManHours).where(ManHours.subcontract_id.in_(subcontract_ids))))
    rate = lambda n, base: round(n * base / hours, 2) if hours else None  # noqa: E731
    pct = lambda a, b: round(100 * a / b, 1) if b else None  # noqa: E731
    return [
        _kpi("First-pass inspection acceptance", pct(len(passed), len(first)), "accepted first inspections / first inspections",
             len(passed), len(first), "Inspection requests (attempt 1, inspected)", "%",
             "Re-inspections after a rejection are excluded from both numerator and denominator."),
        _kpi("Open NCRs", len(open_ncrs), "count of NCRs not closed or void", len(open_ncrs), None, "NCR register",
             note=f"{sum(n.severity != 'MINOR' for n in open_ncrs)} major/critical; "
                  f"{sum(n.hold_payment for n in open_ncrs)} holding payment"),
        _kpi("Average age of open NCRs", round(sum(ages) / len(ages), 1) if ages else None,
             "sum(today - raised) / open NCRs", sum(ages), len(ages), "NCR register", "days"),
        _kpi("Average days to close an NCR", round(sum(to_close) / len(to_close), 1) if to_close else None,
             "sum(closed - raised) / closed NCRs", sum(to_close), len(to_close), "NCR register", "days"),
        _kpi("Corrective-action closure", pct(sum(a.status == "VERIFIED" for a in acts), len(acts)),
             "verified actions / all actions", sum(a.status == "VERIFIED" for a in acts), len(acts),
             "Corrective actions (quality and HSE)", "%", f"{len(overdue)} overdue"),
        _kpi("Recordable injury rate (TRIR)", rate(len(rec), 200000), "recordable injuries x 200,000 / man-hours",
             len(rec), hours, "HSE register + man-hours", "per 200,000 h",
             "Recordable = medical treatment, restricted work, lost time or fatality."),
        _kpi("Lost-time injury frequency (LTIFR)", rate(len(lti), 1000000), "lost-time injuries x 1,000,000 / man-hours",
             len(lti), hours, "HSE register + man-hours", "per 1,000,000 h"),
        _kpi("Near misses reported", len(near), "count", len(near), None, "HSE register",
             note="Reporting is encouraged: more near-miss reports is not a worse score."),
        _kpi("Safety observations", len(obs), "count of unsafe acts/conditions and good practice", len(obs), None,
             "HSE register"),
        _kpi("Events reclassified downward", len(downgraded), "count with a recorded downgrade", len(downgraded), None,
             "HSE classification history", note="Shown so that downgrading cannot quietly improve the rates."),
    ]
