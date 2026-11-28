"""Subcontractor performance scorecards (blueprint §6.2, ADR-0013)."""
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.db import get_db
from app.models import (CloseoutCertificate, PerformanceScorecard, Project, Subcontract, Subcontractor,
                        User, now)
from app.routers.common import get_or_404, load_subcontract
from app.security import (PERMISSIONS, accessible_project_ids, current_user, global_roles, project_roles, require)
from app.services import performance as PF

router = APIRouter(prefix="/api/v1", tags=["performance"])


def err(status, code, message, **extra):
    raise HTTPException(status, {"code": code, "message": message, **extra})


def _names(db):
    return {u.id: u.username for u in db.scalars(select(User))}


def _context(db, sub: Subcontract, asof: str) -> dict:
    comp = db.scalar(select(CloseoutCertificate).where(CloseoutCertificate.subcontract_id == sub.id,
                                                       CloseoutCertificate.kind == "COMPLETION",
                                                       CloseoutCertificate.status == "ISSUED"))
    return {"discipline": sub.discipline, "contract_value": str(sub.contract_value), "currency": sub.currency,
            "subcontract_status": sub.status,
            "completion_effective": comp.effective_date if comp and comp.effective_date <= asof else None}


def out(db, sc: PerformanceScorecard, names=None, user=None, brief=False) -> dict:
    names = names or _names(db)
    sub = db.get(Subcontract, sc.subcontract_id)
    o = {"id": sc.id, "number": sc.scorecard_number, "subcontract_id": sc.subcontract_id,
         "subcontract_number": sub.subcontract_number, "project_id": sc.project_id,
         "project_code": db.get(Project, sc.project_id).project_code, "subcontractor_id": sc.subcontractor_id,
         "period_end": sc.period_end, "model_version": sc.model_version,
         "provisional": sc.period_end >= sc.generated_at.date().isoformat(),
         "overall_score": float(sc.overall_score) if sc.overall_score is not None else None,
         "coverage_percent": float(sc.coverage_percent), "rating": sc.rating, "status": sc.status,
         "dimensions": sc.dimensions, "recommendation": sc.recommendation,
         "generated_by": names.get(sc.generated_by), "generated_at": sc.generated_at.isoformat(),
         "reviewed_by": names.get(sc.reviewed_by), "reviewed_at": sc.reviewed_at.isoformat() if sc.reviewed_at else None}
    if brief:
        return o
    o.update({"metrics": sc.metrics, "context": sc.context, "model": sc.model, "commentary": sc.commentary,
              "context_notes": sc.context_notes})
    if user:
        roles = project_roles(db, user, sc.project_id) or set()
        o["can"] = {"review": sc.status == "GENERATED" and bool(roles & PERMISSIONS["scorecard.review"])
                    and user.id != sc.generated_by,
                    "regenerate": sc.status == "GENERATED" and bool(roles & PERMISSIONS["scorecard.generate"])}
    return o


class GenerateIn(BaseModel):
    period_end: str | None = None


@router.post("/subcontracts/{sid}/scorecards", status_code=201)
def generate(sid: str, body: GenerateIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sub = load_subcontract(db, user, sid, "scorecard.generate")
    if sub.status not in ("EXECUTED", "ACTIVE", "CLOSED"):
        err(409, "NOT_EXECUTED", "Performance is measured on executed subcontracts only")
    try:
        asof = date.fromisoformat(body.period_end).isoformat() if body.period_end else date.today().isoformat()
    except ValueError:
        err(422, "INVALID_DATE", "period_end must be YYYY-MM-DD")
    if asof > date.today().isoformat():
        err(422, "FUTURE_DATE", "A scorecard cannot be measured as of a future date")
    sc = db.scalar(select(PerformanceScorecard).where(PerformanceScorecard.subcontract_id == sid,
                                                      PerformanceScorecard.period_end == asof))
    if sc and sc.status == "REVIEWED":
        err(409, "ALREADY_REVIEWED", f"{sc.scorecard_number} for {asof} has been reviewed; it is kept as issued")
    model = PF.model_for(sub.discipline)
    c = PF.compute(db, sub, asof, model)
    ctx = {**_context(db, sub, asof), **c["context_extra"]}
    if not sc:
        n = len(list(db.scalars(select(PerformanceScorecard.id).where(PerformanceScorecard.subcontract_id == sid)))) + 1
        sc = PerformanceScorecard(project_id=sub.project_id, subcontract_id=sid, subcontractor_id=sub.subcontractor_id,
                                  scorecard_number=f"PSC-{sub.subcontract_number}-{n:02d}", period_end=asof)
        db.add(sc)
    sc.model_version, sc.model, sc.context = PF.MODEL_VERSION, model, ctx
    sc.metrics, sc.dimensions, sc.rating = c["metrics"], c["dimensions"], c["rating"]
    sc.overall_score = Decimal(str(c["overall_score"])) if c["overall_score"] is not None else None
    sc.coverage_percent = Decimal(str(c["coverage_percent"]))
    sc.generated_by, sc.generated_at = user.id, now()
    db.flush()
    audit.record(db, user.id, "scorecard.generated", "PerformanceScorecard", sc.id, project_id=sub.project_id,
                 after={"period_end": asof, "overall": c["overall_score"], "rating": c["rating"],
                        "coverage": c["coverage_percent"], "model": PF.MODEL_VERSION})
    db.commit()
    return out(db, sc, user=user)


@router.get("/subcontracts/{sid}/scorecards")
def list_for_subcontract(sid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sub = load_subcontract(db, user, sid, "project.read")
    names = _names(db)
    rows = db.scalars(select(PerformanceScorecard).where(PerformanceScorecard.subcontract_id == sub.id)
                      .order_by(PerformanceScorecard.period_end.desc()))
    return {"scorecards": [out(db, s, names, brief=True) for s in rows]}


@router.get("/scorecards/{scid}")
def get_scorecard(scid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sc = get_or_404(db, PerformanceScorecard, scid, "Scorecard")
    if not (global_roles(db, user) & PERMISSIONS["scorecard.enterprise"] and sc.status == "REVIEWED"):
        require(db, user, "project.read", sc.project_id)
    return out(db, sc, user=user)


@router.get("/scorecards/{scid}/reproduce")
def reproduce(scid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Recompute with the stored model as of the stored date and compare, metric by metric."""
    sc = get_or_404(db, PerformanceScorecard, scid, "Scorecard")
    require(db, user, "project.read", sc.project_id)
    c = PF.compute(db, db.get(Subcontract, sc.subcontract_id), sc.period_end, sc.model)
    now_by = {m["code"]: m for m in c["metrics"]}
    diffs = [{"code": m["code"], "title": m["title"], "stored": [m["numerator"], m["denominator"], m["value"]],
              "recomputed": [now_by[m["code"]]["numerator"], now_by[m["code"]]["denominator"], now_by[m["code"]]["value"]]}
             for m in sc.metrics if (m["numerator"], m["denominator"], m["value"]) !=
             (now_by[m["code"]]["numerator"], now_by[m["code"]]["denominator"], now_by[m["code"]]["value"])]
    stored = float(sc.overall_score) if sc.overall_score is not None else None
    return {"reconciles": not diffs and stored == c["overall_score"] and sc.rating == c["rating"],
            "stored": {"overall_score": stored, "rating": sc.rating},
            "recomputed": {"overall_score": c["overall_score"], "rating": c["rating"]},
            "differences": diffs,
            "period_was_open": sc.period_end >= sc.generated_at.date().isoformat(),
            "explanation": "" if not diffs else (
                "The period had not ended when the scorecard was generated, so records added later that day are now "
                "counted. Generate scorecards for a completed period for a fixed result. The stored scorecard is kept "
                "as issued." if sc.period_end >= sc.generated_at.date().isoformat() else
                "Records dated on or before the period end were changed after the scorecard was generated (for "
                "example a late review or a corrected date). The stored scorecard is kept as issued.")}


class ReviewIn(BaseModel):
    recommendation: str
    commentary: str = Field(min_length=20)
    context_notes: dict[str, str] = {}


@router.post("/scorecards/{scid}/review")
def review(scid: str, body: ReviewIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sc = get_or_404(db, PerformanceScorecard, scid, "Scorecard")
    require(db, user, "scorecard.review", sc.project_id)
    if sc.status != "GENERATED":
        err(409, "ALREADY_REVIEWED", f"{sc.scorecard_number} is {sc.status}")
    if user.id == sc.generated_by:
        err(403, "SEGREGATION_OF_DUTIES", "The person who generated a scorecard cannot review it")
    if body.recommendation not in PF.RECOMMENDATIONS:
        err(422, "INVALID_RECOMMENDATION", f"Use one of {PF.RECOMMENDATIONS}")
    unknown = set(body.context_notes) - {d[0] for d in PF.DIMENSIONS}
    if unknown:
        err(422, "UNKNOWN_DIMENSION", f"Unknown dimension(s): {sorted(unknown)}")
    # a recommendation that departs from the measured band must say why, per dimension or overall
    expected = {"A": "PREFERRED", "B": "ACCEPTABLE", "C": "CONDITIONAL", "D": "NOT_RECOMMENDED"}.get(sc.rating)
    if expected and body.recommendation != expected and len(body.commentary.strip()) < 60:
        err(422, "JUSTIFICATION_REQUIRED", f"The measured rating {sc.rating} corresponds to {expected}; explain the "
            "departure in the commentary (at least 60 characters)")
    sc.recommendation, sc.commentary, sc.context_notes = body.recommendation, body.commentary, body.context_notes
    sc.status, sc.reviewed_by, sc.reviewed_at = "REVIEWED", user.id, now()
    audit.record(db, user.id, "scorecard.reviewed", "PerformanceScorecard", sc.id, project_id=sc.project_id,
                 after={"recommendation": body.recommendation, "rating": sc.rating,
                        "departs_from_rating": bool(expected and body.recommendation != expected)},
                 reason=body.commentary)
    db.commit()
    return out(db, sc, user=user)


@router.get("/projects/{pid}/scorecards")
def project_scorecards(pid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require(db, user, "project.read", pid)
    names, rows = _names(db), []
    roles = project_roles(db, user, pid) or set()
    for s in db.scalars(select(Subcontract).where(Subcontract.project_id == pid,
                                                  Subcontract.status.in_(("EXECUTED", "ACTIVE", "CLOSED")))
                        .order_by(Subcontract.subcontract_number)):
        latest = db.scalar(select(PerformanceScorecard).where(PerformanceScorecard.subcontract_id == s.id)
                           .order_by(PerformanceScorecard.period_end.desc()))
        rows.append({"subcontract_id": s.id, "subcontract_number": s.subcontract_number, "status": s.status,
                     "subcontractor": db.get(Subcontractor, s.subcontractor_id).legal_name,
                     "subcontractor_id": s.subcontractor_id, "discipline": s.discipline,
                     "latest": out(db, latest, names, brief=True) if latest else None})
    return {"subcontracts": rows, "model": PF.model_for(""),
            "can_generate": bool(roles & PERMISSIONS["scorecard.generate"])}


@router.get("/subcontractors/{scid}/performance")
def subcontractor_performance(scid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Across projects. Reviewed scorecards only (measurement plus judgement). Registry managers and contracts
    approvers see every project (this is what pre-qualification uses); others see the projects they work on."""
    s = get_or_404(db, Subcontractor, scid, "Subcontractor")
    enterprise = bool(global_roles(db, user) & PERMISSIONS["scorecard.enterprise"])
    visible = None if enterprise else set(accessible_project_ids(db, user))
    if visible is not None and not visible:
        err(403, "FORBIDDEN", "No project access")
    names = _names(db)
    cards = [c for c in db.scalars(select(PerformanceScorecard).where(PerformanceScorecard.subcontractor_id == scid,
                                                                      PerformanceScorecard.status == "REVIEWED")
                                   .order_by(PerformanceScorecard.period_end.desc()))
             if visible is None or c.project_id in visible]
    latest = {}
    for c in cards:
        latest.setdefault(c.subcontract_id, c)
    rated = [c for c in latest.values() if c.overall_score is not None and c.rating != "INSUFFICIENT_DATA"]
    weights = {c.id: Decimal(db.get(Subcontract, c.subcontract_id).contract_value) for c in rated}
    wt = sum(weights.values())
    overall = PF._r(sum(float(c.overall_score) * float(weights[c.id]) for c in rated) / float(wt)) if wt else None
    dims = []
    for code, title, _w in PF.DIMENSIONS:
        vals = [(d["score"], weights[c.id]) for c in rated for d in c.dimensions if d["code"] == code and d["score"] is not None]
        w = sum(v[1] for v in vals)
        dims.append({"code": code, "title": title,
                     "score": PF._r(sum(v[0] * float(v[1]) for v in vals) / float(w)) if w else None,
                     "subcontracts": len(vals)})
    return {"subcontractor": {"id": s.id, "legal_name": s.legal_name, "disciplines": s.disciplines},
            "scope": "all projects" if enterprise else "projects you have access to",
            "overall_score": overall, "rating": PF.rating_for(overall, 100) if overall is not None else "INSUFFICIENT_DATA",
            "basis": "contract-value-weighted average of the latest reviewed scorecard of each subcontract; "
                     "scorecards with insufficient data are listed but not averaged",
            "dimensions": dims, "latest": [out(db, c, names, brief=True) for c in latest.values()],
            "history": [out(db, c, names, brief=True) for c in cards],
            "recommendations": {r: sum(c.recommendation == r for c in latest.values()) for r in PF.RECOMMENDATIONS}}
