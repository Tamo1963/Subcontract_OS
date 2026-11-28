"""Closeout: punch list, handover dossier, completion / final certificates, retention release and final account
(blueprint 5.2 and 5.4; ADR-0012). Retention itself is released on a normal payment advice (payments router)."""
from datetime import date

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.db import get_db
from app.models import (CloseoutCertificate, Document, DocumentRevision, DossierItem, FinalAccount, PaymentAdvice,
                        PaymentTerms, PunchItem, Subcontract, User, now)
from app.routers.common import get_or_404, load_subcontract
from app.security import PERMISSIONS, can_see_classification, current_user, project_roles, require
from app.services import closeout as C

router = APIRouter(prefix="/api/v1", tags=["closeout"])


def _names(db):
    return {u.id: u.username for u in db.scalars(select(User))}


def _roles(db, user, pid):
    return project_roles(db, user, pid) or set()


def _can(db, user, pid, action):
    return bool(_roles(db, user, pid) & PERMISSIONS[action])


def _doc(db, rid):
    if not rid:
        return None
    r = db.get(DocumentRevision, rid)
    d = db.get(Document, r.document_id) if r else None
    return {"revision_id": rid, "document_number": d.document_number if d else "?",
            "revision": r.revision_label if r else "?", "title": d.title if d else ""}


def _rev(db, user, rid, pid):
    r = db.get(DocumentRevision, rid) if rid else None
    d = db.get(Document, r.document_id) if r else None
    if not r or d.project_id != pid:
        C.err(422, "DOCUMENT_NOT_IN_PROJECT", "Attach a document revision that belongs to this project")
    if not can_see_classification(user, d.security_classification):
        C.err(403, "CLASSIFICATION", "Document classification exceeds your clearance")
    return r


def _iso(d, field, allow_future=True):
    try:
        v = date.fromisoformat(d).isoformat()
    except (TypeError, ValueError):
        C.err(422, "INVALID_DATE", f"{field} must be YYYY-MM-DD")
    if not allow_future and v > date.today().isoformat():
        C.err(422, "FUTURE_DATE", f"{field} cannot be in the future")
    return v


def _open_sub(db, user, sid, action):
    sub = load_subcontract(db, user, sid, action)
    if sub.status not in ("EXECUTED", "ACTIVE"):
        C.err(409, "SUBCONTRACT_NOT_IN_EXECUTION", f"Subcontract is {sub.status}")
    return sub


# ---------------------------------------------------------------- read model
def punch_out(db, p: PunchItem, names, user=None) -> dict:
    o = {"id": p.id, "number": p.punch_number, "category": p.category, "description": p.description,
         "location": p.location, "system_reference": p.system_reference, "status": p.status,
         "raised_by": names.get(p.raised_by), "raised_on": p.raised_on, "target_date": p.target_date,
         "overdue": bool(p.target_date and p.status == "OPEN" and p.target_date < date.today().isoformat()),
         "cleared_by": names.get(p.cleared_by), "cleared_on": p.cleared_on, "evidence": _doc(db, p.evidence_revision_id),
         "verified_by": names.get(p.verified_by), "verified_on": p.verified_on, "comment": p.comment}
    if user:
        o["can"] = {"clear": p.status == "OPEN" and _can(db, user, p.project_id, "punch.clear"),
                    "verify": p.status == "CLEARED" and _can(db, user, p.project_id, "punch.verify")
                    and user.id != p.cleared_by,
                    "void": p.status in ("OPEN", "CLEARED") and _can(db, user, p.project_id, "punch.verify")}
    return o


def dossier_out(db, d: DossierItem, names, roles=None, user=None) -> dict:
    o = {"id": d.id, "code": d.item_code, "title": d.title, "required_for": d.required_for, "mandatory": d.mandatory,
         "reviewer_roles": d.reviewer_roles, "status": d.status, "evidence": _doc(db, d.evidence_revision_id),
         "submitted_by": names.get(d.submitted_by), "reviewed_by": names.get(d.reviewed_by), "comment": d.comment}
    if user is not None:
        o["can"] = {"submit": d.status in ("MISSING", "REJECTED") and bool(roles & PERMISSIONS["dossier.manage"]),
                    "review": d.status == "SUBMITTED" and bool(roles & set(d.reviewer_roles))
                    and user.id != d.submitted_by}
    return o


def cert_out(db, c: CloseoutCertificate | None, names, user=None) -> dict | None:
    if not c:
        return None
    o = {"id": c.id, "kind": c.kind, "number": c.certificate_number, "effective_date": c.effective_date,
         "defects_period_ends": c.defects_period_ends, "status": c.status, "evidence": _doc(db, c.evidence_revision_id),
         "remarks": c.remarks, "gate_snapshot": c.gate_snapshot, "proposed_by": names.get(c.proposed_by),
         "decided_by": names.get(c.decided_by), "decided_at": c.decided_at.isoformat() if c.decided_at else None,
         "decision_comment": c.decision_comment}
    if user:
        o["can"] = {"decide": c.status == "PROPOSED" and _can(db, user, c.project_id, "closeout.issue")
                    and user.id != c.proposed_by}
    return o


def fa_out(db, sub, f: FinalAccount | None, names, user=None) -> dict:
    live = C.statement(db, sub)
    if not f:
        o = {"status": "NOT_STARTED", "statement": live, "frozen": False}
    else:
        o = {"id": f.id, "status": f.status, "statement": f.statement or live, "frozen": bool(f.statement),
             "live_statement": live, "acceptance": _doc(db, f.acceptance_revision_id),
             "prepared_by": names.get(f.prepared_by), "agreed_by": names.get(f.agreed_by),
             "agreed_at": f.agreed_at.isoformat() if f.agreed_at else None, "closed_by": names.get(f.closed_by),
             "closed_at": f.closed_at.isoformat() if f.closed_at else None, "comment": f.comment}
    o["agree_checks"] = C.final_account_blockers(db, sub, "AGREE")
    o["close_checks"] = C.final_account_blockers(db, sub, "CLOSE")
    if user:
        pid = sub.project_id
        st = o["status"]
        o["can"] = {"prepare": st in ("NOT_STARTED", "DRAFT") and _can(db, user, pid, "final_account.prepare")
                    and sub.status != "CLOSED",
                    "submit": st == "DRAFT" and _can(db, user, pid, "final_account.prepare"),
                    "agree": st == "SUBMITTED" and _can(db, user, pid, "final_account.agree")
                    and f is not None and user.id != f.prepared_by,
                    "return": st == "SUBMITTED" and _can(db, user, pid, "final_account.agree"),
                    "close": st == "AGREED" and _can(db, user, pid, "final_account.close")}
    return o


def stage_of(sub, comp, fin, fa) -> str:
    if sub.status == "CLOSED":
        return "CLOSED"
    if fa and fa.status == "AGREED":
        return "FINAL_ACCOUNT_AGREED"
    if fin and fin.status == "ISSUED":
        return "FINAL_CERTIFIED"
    if comp and comp.status == "ISSUED":
        return "DEFECTS_PERIOD"
    return "EXECUTION"


@router.get("/subcontracts/{sid}/closeout")
def closeout(sid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sub = load_subcontract(db, user, sid, "project.read")
    names, roles = _names(db), _roles(db, user, sub.project_id)
    punches = list(db.scalars(select(PunchItem).where(PunchItem.subcontract_id == sid).order_by(PunchItem.punch_number)))
    dossier = list(db.scalars(select(DossierItem).where(DossierItem.subcontract_id == sid).order_by(DossierItem.line_no)))
    comp = C.certificate(db, sid, "COMPLETION", issued_only=False)
    fin = C.certificate(db, sid, "FINAL", issued_only=False)
    fa = db.scalar(select(FinalAccount).where(FinalAccount.subcontract_id == sid))
    t = db.get(PaymentTerms, sid)
    ret = {k: str(v) for k, v in C.retention_figures(db, sid).items()}
    released_for = C.P.advised_sources(db, sid, "RETENTION_RELEASE")
    live = sub.status in ("EXECUTED", "ACTIVE")
    return {
        "subcontract": {"id": sub.id, "number": sub.subcontract_number, "status": sub.status,
                        "discipline": sub.discipline, "currency": sub.currency},
        "stage": stage_of(sub, comp, fin, fa),
        "punch": {"items": [punch_out(db, p, names, user) for p in punches],
                  "summary": {c: {"open": sum(p.category == c and p.status not in C.PUNCH_DONE for p in punches),
                                  "total": sum(p.category == c for p in punches)} for c in "ABC"},
                  "categories": C.PUNCH_CATEGORIES},
        "dossier": {"items": [dossier_out(db, d, names, roles, user) for d in dossier],
                    "accepted": sum(d.status in C.DOSSIER_DONE for d in dossier), "total": len(dossier)},
        "certificates": {"COMPLETION": cert_out(db, comp, names, user), "FINAL": cert_out(db, fin, names, user)},
        "gates": {"COMPLETION": C.gates(db, sub, "COMPLETION"), "FINAL": C.gates(db, sub, "FINAL")},
        "retention": {**ret, "terms": None if not t else {
            "retention_percent": str(t.retention_percent),
            "release_on_completion_percent": str(t.retention_release_on_completion_percent),
            "defects_liability_months": t.defects_liability_months, "source_reference": t.source_reference},
            "released_against": [k for k, c in (("COMPLETION", comp), ("FINAL", fin)) if c and c.id in released_for]},
        "final_account": fa_out(db, sub, fa, names, user),
        "can": {"raise_punch": live and bool(roles & PERMISSIONS["punch.raise"]),
                "generate_dossier": live and bool(roles & PERMISSIONS["dossier.manage"]),
                "propose": live and bool(roles & PERMISSIONS["closeout.propose"]),
                "release": live and bool(roles & PERMISSIONS["payment.prepare"])},
    }


@router.get("/projects/{pid}/closeout")
def project_closeout(pid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require(db, user, "project.read", pid)
    rows = []
    for s in db.scalars(select(Subcontract).where(Subcontract.project_id == pid,
                                                  Subcontract.status.in_(("EXECUTED", "ACTIVE", "CLOSED")))
                        .order_by(Subcontract.subcontract_number)):
        punches = list(db.scalars(select(PunchItem).where(PunchItem.subcontract_id == s.id)))
        dossier = list(db.scalars(select(DossierItem).where(DossierItem.subcontract_id == s.id)))
        comp = C.certificate(db, s.id, "COMPLETION", issued_only=False)
        fin = C.certificate(db, s.id, "FINAL", issued_only=False)
        fa = db.scalar(select(FinalAccount).where(FinalAccount.subcontract_id == s.id))
        rows.append({"id": s.id, "number": s.subcontract_number, "status": s.status,
                     "stage": stage_of(s, comp, fin, fa),
                     "punch_open": sum(p.status not in C.PUNCH_DONE for p in punches),
                     "punch_a_open": sum(p.category == "A" and p.status not in C.PUNCH_DONE for p in punches),
                     "dossier": f"{sum(d.status in C.DOSSIER_DONE for d in dossier)}/{len(dossier)}",
                     "defects_period_ends": comp.defects_period_ends if comp and comp.status == "ISSUED" else None,
                     "retention_balance": str(C.retention_figures(db, s.id)["balance"]),
                     "final_account": fa.status if fa else "NOT_STARTED"})
    return {"subcontracts": rows}


# ---------------------------------------------------------------- punch list
class PunchIn(BaseModel):
    category: str
    description: str = Field(min_length=5)
    location: str = ""
    system_reference: str = ""
    target_date: str | None = None


@router.post("/subcontracts/{sid}/punch-items", status_code=201)
def raise_punch(sid: str, body: PunchIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sub = _open_sub(db, user, sid, "punch.raise")
    if body.category not in C.PUNCH_CATEGORIES:
        C.err(422, "INVALID_CATEGORY", "Category is A, B or C")
    n = len(list(db.scalars(select(PunchItem.id).where(PunchItem.subcontract_id == sid)))) + 1
    p = PunchItem(project_id=sub.project_id, subcontract_id=sid, punch_number=f"PL-{n:03d}", category=body.category,
                  description=body.description, location=body.location, system_reference=body.system_reference,
                  raised_by=user.id, raised_on=date.today().isoformat(),
                  target_date=_iso(body.target_date, "target_date") if body.target_date else None)
    db.add(p)
    db.flush()
    audit.record(db, user.id, "punch.raised", "PunchItem", p.id, project_id=sub.project_id,
                 after={"number": p.punch_number, "category": p.category})
    db.commit()
    return punch_out(db, p, _names(db), user)


class ClearIn(BaseModel):
    evidence_revision_id: str
    comment: str = ""


def _punch(db, user, pid_, action):
    p = get_or_404(db, PunchItem, pid_, "Punch item")
    require(db, user, action, p.project_id)
    return p


@router.post("/punch-items/{pid_}/clear")
def clear_punch(pid_: str, body: ClearIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = _punch(db, user, pid_, "punch.clear")
    if p.status != "OPEN":
        C.err(409, "NOT_OPEN", f"{p.punch_number} is {p.status}")
    _rev(db, user, body.evidence_revision_id, p.project_id)
    p.status, p.cleared_by, p.cleared_on = "CLEARED", user.id, date.today().isoformat()
    p.evidence_revision_id, p.comment = body.evidence_revision_id, body.comment
    audit.record(db, user.id, "punch.cleared", "PunchItem", p.id, project_id=p.project_id,
                 after={"evidence": body.evidence_revision_id})
    db.commit()
    return punch_out(db, p, _names(db), user)


class DecisionIn(BaseModel):
    decision: str
    comment: str = ""


@router.post("/punch-items/{pid_}/verify")
def verify_punch(pid_: str, body: DecisionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = _punch(db, user, pid_, "punch.verify")
    if p.status != "CLEARED":
        C.err(409, "NOT_CLEARED", f"{p.punch_number} is {p.status}")
    if user.id == p.cleared_by:
        C.err(403, "SEGREGATION_OF_DUTIES", "The person who cleared a punch item cannot verify it")
    if body.decision not in ("ACCEPT", "REJECT"):
        C.err(422, "INVALID_DECISION", "ACCEPT or REJECT")
    if body.decision == "REJECT" and len(body.comment.strip()) < 5:
        C.err(422, "COMMENT_REQUIRED", "Say what is still outstanding")
    before = p.status
    if body.decision == "ACCEPT":
        p.status, p.verified_by, p.verified_on = "VERIFIED", user.id, date.today().isoformat()
    else:
        p.status, p.cleared_by, p.cleared_on = "OPEN", None, None
    p.comment = body.comment or p.comment
    audit.record(db, user.id, f"punch.{'verified' if body.decision == 'ACCEPT' else 'returned'}", "PunchItem", p.id,
                 project_id=p.project_id, before={"status": before}, after={"status": p.status}, reason=body.comment or None)
    db.commit()
    return punch_out(db, p, _names(db), user)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=10)


@router.post("/punch-items/{pid_}/void")
def void_punch(pid_: str, body: ReasonIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Raised in error or transferred to another package. Never deleted; the reason is kept."""
    p = _punch(db, user, pid_, "punch.verify")
    if p.status not in ("OPEN", "CLEARED"):
        C.err(409, "NOT_OPEN", f"{p.punch_number} is {p.status}")
    before = p.status
    p.status, p.comment = "VOID", body.reason
    audit.record(db, user.id, "punch.voided", "PunchItem", p.id, project_id=p.project_id, before={"status": before},
                 after={"status": "VOID"}, reason=body.reason)
    db.commit()
    return punch_out(db, p, _names(db), user)


# ---------------------------------------------------------------- handover dossier
@router.post("/subcontracts/{sid}/dossier/generate", status_code=201)
def generate_dossier(sid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sub = _open_sub(db, user, sid, "dossier.manage")
    made = C.generate_dossier(db, sub)
    db.flush()
    audit.record(db, user.id, "dossier.generated", "Subcontract", sid, project_id=sub.project_id,
                 after={"items": [m.item_code for m in made], "discipline": sub.discipline})
    db.commit()
    return {"created": len(made)}


class SubmitIn(BaseModel):
    evidence_revision_id: str


def _dossier(db, user, did):
    d = get_or_404(db, DossierItem, did, "Dossier item")
    sub = db.get(Subcontract, d.subcontract_id)
    require(db, user, "project.read", sub.project_id)
    return d, sub


@router.post("/dossier-items/{did}/submit")
def submit_dossier(did: str, body: SubmitIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d, sub = _dossier(db, user, did)
    require(db, user, "dossier.manage", sub.project_id)
    if d.status not in ("MISSING", "REJECTED"):
        C.err(409, "ALREADY_SUBMITTED", f"{d.item_code} is {d.status}")
    _rev(db, user, body.evidence_revision_id, sub.project_id)
    d.status, d.evidence_revision_id, d.submitted_by, d.submitted_at = "SUBMITTED", body.evidence_revision_id, user.id, now()
    audit.record(db, user.id, "dossier.submitted", "DossierItem", d.id, project_id=sub.project_id,
                 after={"code": d.item_code, "evidence": body.evidence_revision_id})
    db.commit()
    return dossier_out(db, d, _names(db), _roles(db, user, sub.project_id), user)


@router.post("/dossier-items/{did}/review")
def review_dossier(did: str, body: DecisionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d, sub = _dossier(db, user, did)
    roles = _roles(db, user, sub.project_id)
    if body.decision == "NOT_APPLICABLE":
        if d.mandatory:
            C.err(409, "MANDATORY", f"{d.item_code} is mandatory; it must be submitted and accepted")
        if not roles & (set(d.reviewer_roles) | PERMISSIONS["dossier.manage"]) or len(body.comment.strip()) < 10:
            C.err(422, "REASON_REQUIRED", "Give the reason the record does not apply (at least 10 characters)")
        before, d.status = d.status, "NOT_APPLICABLE"
    else:
        if not roles & set(d.reviewer_roles):
            C.err(403, "FORBIDDEN", f"{d.item_code} is reviewed by {', '.join(d.reviewer_roles)}")
        if d.status != "SUBMITTED":
            C.err(409, "NOT_SUBMITTED", f"{d.item_code} is {d.status}")
        if user.id == d.submitted_by:
            C.err(403, "SEGREGATION_OF_DUTIES", "The person who submitted a record cannot accept it")
        if body.decision not in ("ACCEPT", "REJECT"):
            C.err(422, "INVALID_DECISION", "ACCEPT, REJECT or NOT_APPLICABLE")
        if body.decision == "REJECT" and len(body.comment.strip()) < 5:
            C.err(422, "COMMENT_REQUIRED", "Say what is wrong with the record")
        before, d.status = d.status, "ACCEPTED" if body.decision == "ACCEPT" else "REJECTED"
    d.reviewed_by, d.reviewed_at, d.comment = user.id, now(), body.comment
    audit.record(db, user.id, "dossier.reviewed", "DossierItem", d.id, project_id=sub.project_id,
                 before={"status": before}, after={"status": d.status}, reason=body.comment or None)
    db.commit()
    return dossier_out(db, d, _names(db), roles, user)


# ---------------------------------------------------------------- certificates
class CertIn(BaseModel):
    kind: str
    certificate_number: str = Field(min_length=3)
    effective_date: str
    evidence_revision_id: str
    remarks: str = ""


def _gate_or_409(db, sub, kind):
    g = C.gates(db, sub, kind)
    failing = [x for x in g if not x["ok"]]
    if failing:
        C.err(409, "GATE_NOT_MET", f"{kind.title()} certificate gate not met: "
              + "; ".join(f"{x['label']} ({x['detail']}{': ' + ', '.join(x['items'][:6]) if x['items'] else ''})"
                          for x in failing), checks=g)
    return g


@router.post("/subcontracts/{sid}/certificates", status_code=201)
def propose_certificate(sid: str, body: CertIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sub = _open_sub(db, user, sid, "closeout.propose")
    if body.kind not in C.CERT_KINDS:
        C.err(422, "INVALID_KIND", f"kind one of {C.CERT_KINDS}")
    eff = _iso(body.effective_date, "effective_date", allow_future=False)
    _rev(db, user, body.evidence_revision_id, sub.project_id)
    c = C.certificate(db, sid, body.kind, issued_only=False)
    if c and c.status != "REJECTED":
        C.err(409, "ALREADY_PROPOSED", f"A {body.kind.lower()} certificate is already {c.status}")
    if body.kind == "FINAL":
        comp = C.certificate(db, sid, "COMPLETION")
        if comp and eff < comp.effective_date:
            C.err(422, "BEFORE_COMPLETION", "The final certificate cannot be effective before completion")
    _gate_or_409(db, sub, body.kind)
    if not c:
        c = CloseoutCertificate(project_id=sub.project_id, subcontract_id=sid, kind=body.kind,
                                certificate_number=body.certificate_number, effective_date=eff,
                                evidence_revision_id=body.evidence_revision_id, proposed_by=user.id)
        db.add(c)
    else:
        c.certificate_number, c.effective_date, c.evidence_revision_id = body.certificate_number, eff, body.evidence_revision_id
        c.proposed_by, c.proposed_at, c.decided_by, c.decided_at, c.decision_comment = user.id, now(), None, None, ""
    c.status, c.remarks = "PROPOSED", body.remarks
    db.flush()
    audit.record(db, user.id, "closeout.certificate_proposed", "CloseoutCertificate", c.id, project_id=sub.project_id,
                 after={"kind": c.kind, "number": c.certificate_number, "effective_date": eff})
    db.commit()
    return cert_out(db, c, _names(db), user)


@router.post("/certificates/{cid}/decide")
def decide_certificate(cid: str, body: DecisionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = get_or_404(db, CloseoutCertificate, cid, "Certificate")
    require(db, user, "closeout.issue", c.project_id)
    sub = db.get(Subcontract, c.subcontract_id)
    if c.status != "PROPOSED":
        C.err(409, "NOT_PROPOSED", f"Certificate is {c.status}")
    if user.id == c.proposed_by:
        C.err(403, "SEGREGATION_OF_DUTIES", "The person who proposed a certificate cannot issue it")
    if body.decision not in ("ISSUE", "REJECT"):
        C.err(422, "INVALID_DECISION", "ISSUE or REJECT")
    if body.decision == "REJECT":
        if len(body.comment.strip()) < 10:
            C.err(422, "REASON_REQUIRED", "Give the reason for rejecting the certificate")
        c.status = "REJECTED"
    else:
        c.gate_snapshot = {"checked_at": now().isoformat(), "checks": _gate_or_409(db, sub, c.kind)}
        c.status = "ISSUED"
        if c.kind == "COMPLETION":
            t = db.get(PaymentTerms, sub.id)
            months = t.defects_liability_months if t else 12
            c.defects_period_ends = C.add_months(date.fromisoformat(c.effective_date), months).isoformat()
    c.decided_by, c.decided_at, c.decision_comment = user.id, now(), body.comment
    audit.record(db, user.id, f"closeout.certificate_{'issued' if c.status == 'ISSUED' else 'rejected'}",
                 "CloseoutCertificate", c.id, project_id=c.project_id, before={"status": "PROPOSED"},
                 after={"status": c.status, "defects_period_ends": c.defects_period_ends}, reason=body.comment or None)
    db.commit()
    return cert_out(db, c, _names(db), user)


# ---------------------------------------------------------------- final account
def _fa(db, user, fid, action):
    f = get_or_404(db, FinalAccount, fid, "Final account")
    require(db, user, action, f.project_id)
    return f, db.get(Subcontract, f.subcontract_id)


def _blocked(checks, what):
    failing = [x for x in checks if not x["ok"]]
    if failing:
        C.err(409, "FINAL_ACCOUNT_BLOCKED", f"Cannot {what} the final account: "
              + "; ".join(f"{x['label']} ({x['detail']}{': ' + ', '.join(x['items'][:6]) if x['items'] else ''})"
                          for x in failing), checks=checks)


@router.post("/subcontracts/{sid}/final-account", status_code=201)
def prepare_final_account(sid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sub = _open_sub(db, user, sid, "final_account.prepare")
    f = db.scalar(select(FinalAccount).where(FinalAccount.subcontract_id == sid))
    if f and f.status != "DRAFT":
        C.err(409, "ALREADY_SUBMITTED", f"The final account is {f.status}")
    if not f:
        f = FinalAccount(project_id=sub.project_id, subcontract_id=sid, prepared_by=user.id)
        db.add(f)
        db.flush()
        audit.record(db, user.id, "final_account.prepared", "FinalAccount", f.id, project_id=sub.project_id)
    db.commit()
    return fa_out(db, sub, f, _names(db), user)


@router.post("/final-accounts/{fid}/submit")
def submit_final_account(fid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    f, sub = _fa(db, user, fid, "final_account.prepare")
    if f.status != "DRAFT":
        C.err(409, "NOT_DRAFT", f"The final account is {f.status}")
    _blocked(C.final_account_blockers(db, sub, "AGREE"), "submit")
    f.status, f.submitted_at, f.prepared_by = "SUBMITTED", now(), user.id
    audit.record(db, user.id, "final_account.submitted", "FinalAccount", f.id, project_id=f.project_id,
                 after={"statement": C.statement(db, sub)})
    db.commit()
    return fa_out(db, sub, f, _names(db), user)


class AgreeIn(BaseModel):
    decision: str = "AGREE"
    acceptance_revision_id: str | None = None
    comment: str = ""


@router.post("/final-accounts/{fid}/agree")
def agree_final_account(fid: str, body: AgreeIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    f, sub = _fa(db, user, fid, "final_account.agree")
    if f.status != "SUBMITTED":
        C.err(409, "NOT_SUBMITTED", f"The final account is {f.status}")
    if body.decision == "RETURN":
        if len(body.comment.strip()) < 10:
            C.err(422, "REASON_REQUIRED", "Say what needs to change")
        f.status, f.comment = "DRAFT", body.comment
        audit.record(db, user.id, "final_account.returned", "FinalAccount", f.id, project_id=f.project_id,
                     reason=body.comment)
        db.commit()
        return fa_out(db, sub, f, _names(db), user)
    if body.decision != "AGREE":
        C.err(422, "INVALID_DECISION", "AGREE or RETURN")
    if user.id == f.prepared_by:
        C.err(403, "SEGREGATION_OF_DUTIES", "The person who prepared the final account cannot agree it")
    if not body.acceptance_revision_id:
        C.err(422, "EVIDENCE_REQUIRED", "Attach the subcontractor's signed acceptance of the final account "
              "(final account / no-claim certificate)")
    _rev(db, user, body.acceptance_revision_id, f.project_id)
    _blocked(C.final_account_blockers(db, sub, "AGREE"), "agree")
    f.statement = {**C.statement(db, sub), "frozen_at": now().isoformat()}
    f.status, f.acceptance_revision_id, f.agreed_by, f.agreed_at, f.comment = (
        "AGREED", body.acceptance_revision_id, user.id, now(), body.comment)
    audit.record(db, user.id, "final_account.agreed", "FinalAccount", f.id, project_id=f.project_id,
                 after={"statement": f.statement}, reason=body.comment or None)
    db.commit()
    return fa_out(db, sub, f, _names(db), user)


@router.post("/final-accounts/{fid}/close")
def close_final_account(fid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    f, sub = _fa(db, user, fid, "final_account.close")
    if f.status != "AGREED":
        C.err(409, "NOT_AGREED", f"The final account is {f.status}")
    _blocked(C.final_account_blockers(db, sub, "CLOSE"), "close")
    f.status, f.closed_by, f.closed_at = "CLOSED", user.id, now()
    before, sub.status = sub.status, "CLOSED"
    audit.record(db, user.id, "final_account.closed", "FinalAccount", f.id, project_id=f.project_id,
                 after={"paid": C.statement(db, sub)["paid"]})
    audit.record(db, user.id, "subcontract.closed", "Subcontract", sub.id, project_id=sub.project_id,
                 before={"status": before}, after={"status": "CLOSED"}, reason="Final account closed")
    db.commit()
    return fa_out(db, sub, f, _names(db), user)


# ---------------------------------------------------------------- trace
@router.get("/subcontracts/{sid}/closeout/trace")
def closeout_trace(sid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Certificates -> their gate records; retention releases -> advices -> certificates; final account -> advices."""
    sub = load_subcontract(db, user, sid, "project.read")
    nodes, edges = [{"id": sub.id, "type": "Subcontract", "label": sub.subcontract_number}], []
    for c in db.scalars(select(CloseoutCertificate).where(CloseoutCertificate.subcontract_id == sid)):
        nodes.append({"id": c.id, "type": "Certificate", "label": f"{c.certificate_number} ({c.kind}, {c.status})"})
        edges.append({"from": c.id, "to": sub.id, "type": "CERTIFIES"})
        if c.evidence_revision_id:
            nodes.append({"id": c.evidence_revision_id, "type": "DocumentRevision", "label": (_doc(db, c.evidence_revision_id) or {}).get("document_number")})
            edges.append({"from": c.id, "to": c.evidence_revision_id, "type": "EVIDENCED_BY"})
    for a in db.scalars(select(PaymentAdvice).where(PaymentAdvice.subcontract_id == sid)):
        for l in a.lines:
            if l.source_type == "RETENTION_RELEASE" and l.active:
                nodes.append({"id": a.id, "type": "PaymentAdvice", "label": f"{a.advice_number} ({a.status})"})
                edges.append({"from": a.id, "to": l.source_id, "type": "RELEASES_RETENTION_AGAINST"})
    f = db.scalar(select(FinalAccount).where(FinalAccount.subcontract_id == sid))
    if f:
        nodes.append({"id": f.id, "type": "FinalAccount", "label": f.status})
        edges.append({"from": f.id, "to": sub.id, "type": "SETTLES"})
        if f.acceptance_revision_id:
            nodes.append({"id": f.acceptance_revision_id, "type": "DocumentRevision", "label": (_doc(db, f.acceptance_revision_id) or {}).get("document_number")})
            edges.append({"from": f.id, "to": f.acceptance_revision_id, "type": "ACCEPTED_BY"})
    seen, uniq = set(), []
    for n in nodes:
        if n["id"] not in seen:
            seen.add(n["id"])
            uniq.append(n)
    return {"nodes": uniq, "edges": edges}
