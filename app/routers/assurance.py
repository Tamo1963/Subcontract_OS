"""Quality (inspection requests, NCRs) and HSE registers with shared corrective actions (ADR-0011)."""
from datetime import date

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.db import get_db
from app.models import (AuditEvent, CorrectiveAction, Document, DocumentRevision, HseEvent, InspectionRequest,
                        ManHours, NonConformance, Subcontract, User, now)
from app.routers.common import get_or_404, load_subcontract
from app.security import PERMISSIONS, can_see_classification, current_user, project_roles, require
from app.services import assurance as A

router = APIRouter(prefix="/api/v1", tags=["quality and HSE"])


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


def _rev(db, user, rid, pid, required=True, what="evidence"):
    if not rid:
        if required:
            A.err(422, "EVIDENCE_REQUIRED", f"Attach the {what}")
        return None
    r = db.get(DocumentRevision, rid)
    d = db.get(Document, r.document_id) if r else None
    if not r or d.project_id != pid:
        A.err(422, "DOCUMENT_NOT_IN_PROJECT", "That document revision does not belong to this project")
    if not can_see_classification(user, d.security_classification):
        A.err(403, "CLASSIFICATION", "Document classification exceeds your clearance")
    return rid


def _history(db, oid, names):
    return [{"at": e.occurred_at.isoformat(), "actor": names.get(e.actor_id, e.actor_id), "action": e.action,
             "reason": e.reason} for e in db.scalars(select(AuditEvent).where(AuditEvent.object_id == oid)
                                                    .order_by(AuditEvent.id))]


def _live_sub(sub):
    if sub.status not in ("EXECUTED", "ACTIVE"):
        A.err(409, "SUBCONTRACT_NOT_EXECUTED", "Quality records are kept for executed subcontracts")


# ---------------------------------------------------------------- inspection requests
def ir_out(db, i: InspectionRequest, names, user=None) -> dict:
    out = {"id": i.id, "number": i.ir_number, "itp_reference": i.itp_reference, "inspection_point": i.inspection_point,
           "activity": i.activity, "location": i.location, "boq_ref": i.boq_ref, "requested_for": i.requested_for,
           "attempt": i.attempt, "previous_ir_id": i.previous_ir_id, "status": i.status,
           "raised_by": names.get(i.raised_by), "inspected_by": names.get(i.inspected_by),
           "inspected_on": i.inspected_on, "result_comment": i.result_comment, "report": _doc(db, i.report_revision_id),
           "ncr": next(({"id": n.id, "number": n.ncr_number} for n in db.scalars(
               select(NonConformance).where(NonConformance.source_ir_id == i.id))), None)}
    if user is not None:
        acts = []
        if i.status == "REQUESTED" and _can(db, user, i.project_id, "inspection.inspect") and user.id != i.raised_by:
            acts.append("inspect")
        if i.status == "REQUESTED" and user.id == i.raised_by:
            acts.append("cancel")
        if i.status == "REJECTED" and _can(db, user, i.project_id, "inspection.request"):
            acts.append("reinspect")
        if i.status == "REJECTED" and not out["ncr"] and _can(db, user, i.project_id, "ncr.raise"):
            acts.append("raise_ncr")
        out["actions"] = acts
    return out


class IrIn(BaseModel):
    itp_reference: str = Field(min_length=2)
    inspection_point: str
    activity: str = Field(min_length=5)
    location: str = ""
    boq_ref: str = ""
    requested_for: str
    previous_ir_id: str | None = None


@router.post("/subcontracts/{sid}/inspection-requests", status_code=201)
def request_inspection(sid: str, body: IrIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sub = load_subcontract(db, user, sid, "inspection.request")
    _live_sub(sub)
    if body.inspection_point not in A.INSPECTION_POINTS:
        A.err(422, "INVALID_POINT", f"Inspection point one of {A.INSPECTION_POINTS}")
    attempt, prev = 1, None
    if body.previous_ir_id:
        prev = get_or_404(db, InspectionRequest, body.previous_ir_id, "Inspection request")
        if prev.subcontract_id != sid or prev.status != "REJECTED":
            A.err(409, "NOT_A_REINSPECTION", "Re-inspection follows a rejected inspection of this subcontract")
        if db.scalar(select(InspectionRequest.id).where(InspectionRequest.previous_ir_id == prev.id,
                                                        InspectionRequest.status != "CANCELLED")):
            A.err(409, "ALREADY_REINSPECTED", f"{prev.ir_number} already has a re-inspection")
        attempt = prev.attempt + 1
    i = InspectionRequest(project_id=sub.project_id, subcontract_id=sid,
                          ir_number=A.next_number(db, InspectionRequest, "subcontract_id", sid, "IR", "ir_number"),
                          itp_reference=body.itp_reference, inspection_point=body.inspection_point,
                          activity=body.activity, location=body.location, boq_ref=body.boq_ref or (prev.boq_ref if prev else ""),
                          requested_for=A.iso(body.requested_for, "requested_for", allow_future=True),
                          previous_ir_id=prev.id if prev else None, attempt=attempt, raised_by=user.id)
    db.add(i)
    db.flush()
    audit.record(db, user.id, "inspection.requested", "InspectionRequest", i.id, project_id=sub.project_id,
                 after={"number": i.ir_number, "point": i.inspection_point, "attempt": attempt})
    db.commit()
    return ir_out(db, i, _names(db), user)


class IrResultIn(BaseModel):
    result: str
    inspected_on: str
    report_revision_id: str | None = None
    comment: str = ""


@router.post("/inspection-requests/{iid}/result")
def inspection_result(iid: str, body: IrResultIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    i = get_or_404(db, InspectionRequest, iid, "Inspection request")
    require(db, user, "inspection.inspect", i.project_id)
    if i.status != "REQUESTED":
        A.err(409, "NOT_REQUESTED", f"Inspection is {i.status}")
    if user.id == i.raised_by:
        A.err(403, "SEGREGATION_OF_DUTIES", "Whoever requested the inspection cannot record its result")
    if body.result not in A.IR_RESULTS:
        A.err(422, "INVALID_RESULT", f"Result one of {A.IR_RESULTS}")
    if body.result != "ACCEPTED" and len(body.comment.strip()) < 5:
        A.err(422, "REASON_REQUIRED", "Record the comments or the reason for rejection")
    i.report_revision_id = _rev(db, user, body.report_revision_id, i.project_id, what="inspection report")
    i.status, i.inspected_by, i.inspected_on, i.result_comment = (body.result, user.id,
                                                                 A.iso(body.inspected_on, "inspected_on"), body.comment)
    audit.record(db, user.id, f"inspection.{body.result.lower()}", "InspectionRequest", i.id, project_id=i.project_id,
                 after={"number": i.ir_number, "result": body.result}, reason=body.comment or None)
    db.commit()
    return ir_out(db, i, _names(db), user)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=5)


@router.post("/inspection-requests/{iid}/cancel")
def cancel_inspection(iid: str, body: ReasonIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    i = get_or_404(db, InspectionRequest, iid, "Inspection request")
    require(db, user, "inspection.request", i.project_id)
    if i.status != "REQUESTED" or user.id != i.raised_by:
        A.err(409, "CANNOT_CANCEL", "Only the requester can cancel an inspection not yet carried out")
    i.status = "CANCELLED"
    audit.record(db, user.id, "inspection.cancelled", "InspectionRequest", i.id, project_id=i.project_id,
                 reason=body.reason)
    db.commit()
    return ir_out(db, i, _names(db), user)


# ---------------------------------------------------------------- NCRs
def ncr_out(db, n: NonConformance, names, user=None, full=False) -> dict:
    acts = A.actions_for(db, "NCR", n.id)
    ir = db.get(InspectionRequest, n.source_ir_id) if n.source_ir_id else None
    age_to = date.fromisoformat(n.closed_on) if n.closed_on else date.today()
    out = {"id": n.id, "number": n.ncr_number, "subcontract_id": n.subcontract_id, "title": n.title,
           "severity": n.severity, "status": n.status, "hold_payment": n.hold_payment, "boq_ref": n.boq_ref,
           "location": n.location, "raised_on": n.raised_on, "raised_by": names.get(n.raised_by),
           "age_days": (age_to - date.fromisoformat(n.raised_on)).days,
           "source_ir": {"id": ir.id, "number": ir.ir_number} if ir else None,
           "actions_open": sum(a.status != "VERIFIED" for a in acts), "actions_total": len(acts)}
    if full:
        out.update({"description": n.description, "requirement_reference": n.requirement_reference,
                    "evidence": _doc(db, n.evidence_revision_id), "root_cause": n.root_cause,
                    "disposition": n.disposition, "disposition_note": n.disposition_note,
                    "cost_responsibility": n.cost_responsibility, "proposed_by": names.get(n.proposed_by),
                    "approved_by": names.get(n.approved_by), "closed_by": names.get(n.closed_by),
                    "closed_on": n.closed_on, "closure_evidence": _doc(db, n.closure_revision_id),
                    "void_reason": n.void_reason, "corrective_actions": [action_out(db, a, names, user) for a in acts],
                    "history": _history(db, n.id, names)})
    if user is not None:
        c = lambda a: _can(db, user, n.project_id, a)  # noqa: E731
        acts_ = []
        if n.status == "OPEN" and c("ncr.propose"):
            acts_.append("propose")
        if n.status == "DISPOSITION_PROPOSED" and c("ncr.approve") and user.id != n.proposed_by:
            acts_.append("approve_disposition")
        if n.status in A.NCR_OPEN and (c("ncr.propose") or c("ncr.approve")):
            acts_.append("add_action")
        if n.status == "IN_CORRECTION" and c("ncr.approve") and not out["actions_open"] \
                and (out["actions_total"] or n.disposition == "USE_AS_IS"):
            acts_.append("close")
        if n.status == "OPEN" and c("ncr.approve") and user.id != n.raised_by:
            acts_.append("void")
        out["actions"] = acts_
    return out


class NcrIn(BaseModel):
    title: str = Field(min_length=5)
    description: str = Field(min_length=10)
    severity: str
    location: str = ""
    boq_ref: str = ""
    requirement_reference: str = ""
    source_ir_id: str | None = None
    evidence_revision_id: str | None = None
    hold_payment: bool | None = None
    raised_on: str | None = None


@router.post("/subcontracts/{sid}/ncrs", status_code=201)
def raise_ncr(sid: str, body: NcrIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sub = load_subcontract(db, user, sid, "ncr.raise")
    _live_sub(sub)
    if body.severity not in A.SEVERITIES:
        A.err(422, "INVALID_SEVERITY", f"Severity one of {A.SEVERITIES}")
    ir = None
    if body.source_ir_id:
        ir = get_or_404(db, InspectionRequest, body.source_ir_id, "Inspection request")
        if ir.subcontract_id != sid or ir.status != "REJECTED":
            A.err(422, "NOT_A_REJECTED_INSPECTION", "An NCR from an inspection needs a rejected inspection of this subcontract")
    hold = body.hold_payment if body.hold_payment is not None else body.severity != "MINOR"
    boq = body.boq_ref or (ir.boq_ref if ir else "")
    if hold and not boq:
        A.err(422, "BOQ_REF_REQUIRED", "To hold payment, give the BOQ item the non-conforming work is paid under")
    n = NonConformance(project_id=sub.project_id, subcontract_id=sid,
                       ncr_number=A.next_number(db, NonConformance, "subcontract_id", sid, "NCR", "ncr_number"),
                       source_ir_id=ir.id if ir else None, title=body.title, description=body.description,
                       location=body.location or (ir.location if ir else ""), boq_ref=boq,
                       requirement_reference=body.requirement_reference, severity=body.severity, hold_payment=hold,
                       evidence_revision_id=_rev(db, user, body.evidence_revision_id, sub.project_id, required=False),
                       raised_by=user.id, raised_on=A.iso(body.raised_on or date.today().isoformat(), "raised_on"))
    db.add(n)
    db.flush()
    audit.record(db, user.id, "ncr.raised", "NonConformance", n.id, project_id=sub.project_id,
                 after={"number": n.ncr_number, "severity": n.severity, "hold_payment": hold, "boq_ref": boq})
    db.commit()
    return ncr_out(db, n, _names(db), user, full=True)


@router.get("/ncrs/{nid}")
def get_ncr(nid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    n = get_or_404(db, NonConformance, nid, "NCR")
    require(db, user, "project.read", n.project_id)
    return ncr_out(db, n, _names(db), user, full=True)


class ProposeIn(BaseModel):
    root_cause: str = Field(min_length=10)
    disposition: str
    cost_responsibility: str
    note: str = ""


@router.post("/ncrs/{nid}/disposition")
def propose(nid: str, body: ProposeIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    n = get_or_404(db, NonConformance, nid, "NCR")
    require(db, user, "ncr.propose", n.project_id)
    if n.status != "OPEN":
        A.err(409, "NOT_OPEN", f"NCR is {n.status}")
    if body.disposition not in A.DISPOSITIONS or body.cost_responsibility not in A.COST_PARTIES:
        A.err(422, "INVALID_DISPOSITION", f"Disposition {A.DISPOSITIONS}; cost {A.COST_PARTIES}")
    if body.disposition == "USE_AS_IS" and len(body.note.strip()) < 20:
        A.err(422, "JUSTIFICATION_REQUIRED", "Use-as-is needs the technical justification (and any concession)")
    n.root_cause, n.disposition, n.cost_responsibility, n.disposition_note = (body.root_cause, body.disposition,
                                                                            body.cost_responsibility, body.note)
    n.proposed_by, n.status = user.id, "DISPOSITION_PROPOSED"
    audit.record(db, user.id, "ncr.disposition_proposed", "NonConformance", n.id, project_id=n.project_id,
                 after={"disposition": body.disposition, "cost": body.cost_responsibility}, reason=body.root_cause)
    db.commit()
    return ncr_out(db, n, _names(db), user, full=True)


class DecisionIn(BaseModel):
    decision: str
    comment: str = ""


@router.post("/ncrs/{nid}/disposition-decision")
def approve_disposition(nid: str, body: DecisionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    n = get_or_404(db, NonConformance, nid, "NCR")
    require(db, user, "ncr.approve", n.project_id)
    if n.status != "DISPOSITION_PROPOSED":
        A.err(409, "NOT_PROPOSED", f"NCR is {n.status}")
    if user.id == n.proposed_by:
        A.err(403, "SEGREGATION_OF_DUTIES", "Whoever proposed the disposition cannot approve it")
    if body.decision not in ("APPROVE", "REJECT"):
        A.err(422, "INVALID_DECISION", "APPROVE or REJECT")
    if body.decision == "REJECT" and len(body.comment.strip()) < 5:
        A.err(422, "REASON_REQUIRED", "Say why the disposition is not acceptable")
    n.status = "IN_CORRECTION" if body.decision == "APPROVE" else "OPEN"
    n.approved_by = user.id if body.decision == "APPROVE" else None
    audit.record(db, user.id, f"ncr.disposition_{'approved' if body.decision == 'APPROVE' else 'rejected'}",
                 "NonConformance", n.id, project_id=n.project_id, after={"status": n.status}, reason=body.comment or None)
    db.commit()
    return ncr_out(db, n, _names(db), user, full=True)


class CloseIn(BaseModel):
    closure_revision_id: str | None = None
    comment: str = ""


@router.post("/ncrs/{nid}/close")
def close_ncr(nid: str, body: CloseIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    n = get_or_404(db, NonConformance, nid, "NCR")
    require(db, user, "ncr.approve", n.project_id)
    if n.status != "IN_CORRECTION":
        A.err(409, "NOT_IN_CORRECTION", f"NCR is {n.status}; the disposition must be approved first")
    pending = [a.action_number for a in A.actions_for(db, "NCR", n.id) if a.status != "VERIFIED"]
    if pending:
        A.err(409, "ACTIONS_OPEN", f"Corrective actions not verified: {', '.join(pending)}")
    if n.disposition != "USE_AS_IS" and not A.actions_for(db, "NCR", n.id):
        A.err(409, "NO_CORRECTIVE_ACTION", "Record and verify the corrective action before closing")
    n.closure_revision_id = _rev(db, user, body.closure_revision_id, n.project_id, what="closure evidence")
    n.status, n.closed_by, n.closed_on = "CLOSED", user.id, date.today().isoformat()
    audit.record(db, user.id, "ncr.closed", "NonConformance", n.id, project_id=n.project_id,
                 after={"hold_payment_released": n.hold_payment}, reason=body.comment or None)
    db.commit()
    return ncr_out(db, n, _names(db), user, full=True)


@router.post("/ncrs/{nid}/void")
def void_ncr(nid: str, body: ReasonIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    n = get_or_404(db, NonConformance, nid, "NCR")
    require(db, user, "ncr.approve", n.project_id)
    if n.status != "OPEN":
        A.err(409, "NOT_OPEN", "Only an NCR without a disposition can be voided")
    if user.id == n.raised_by:
        A.err(403, "SEGREGATION_OF_DUTIES", "Another QA person must void an NCR")
    n.status, n.void_reason = "VOID", body.reason
    audit.record(db, user.id, "ncr.voided", "NonConformance", n.id, project_id=n.project_id, reason=body.reason)
    db.commit()
    return ncr_out(db, n, _names(db), user, full=True)


# ---------------------------------------------------------------- corrective actions (NCR and HSE)
def action_out(db, a: CorrectiveAction, names, user=None) -> dict:
    out = {"id": a.id, "number": a.action_number, "source_type": a.source_type, "source_id": a.source_id,
           "description": a.description, "owner_party": a.owner_party, "owner": names.get(a.owner_id),
           "due_date": a.due_date, "status": a.status,
           "overdue": a.status != "VERIFIED" and a.due_date < date.today().isoformat(),
           "evidence": _doc(db, a.evidence_revision_id), "done_by": names.get(a.done_by), "done_on": a.done_on,
           "verified_by": names.get(a.verified_by), "verified_on": a.verified_on, "comment": a.comment}
    if user is not None:
        verifier = "ncr.approve" if a.source_type == "NCR" else "hse.manage"
        acts = []
        if a.status == "OPEN" and _can(db, user, a.project_id, "action.update"):
            acts.append("done")
        if a.status == "DONE" and _can(db, user, a.project_id, verifier) and user.id != a.done_by:
            acts.append("verify")
        out["actions"] = acts
    return out


class ActionIn(BaseModel):
    source_type: str
    source_id: str
    description: str = Field(min_length=10)
    owner_party: str = "SUBCONTRACTOR"
    owner_username: str | None = None
    due_date: str


@router.post("/corrective-actions", status_code=201)
def create_action(body: ActionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if body.source_type == "NCR":
        src = get_or_404(db, NonConformance, body.source_id, "NCR")
        if not (_can(db, user, src.project_id, "ncr.propose") or _can(db, user, src.project_id, "ncr.approve")):
            require(db, user, "ncr.approve", src.project_id)
        if src.status not in A.NCR_OPEN:
            A.err(409, "SOURCE_CLOSED", f"NCR is {src.status}")
    elif body.source_type == "HSE":
        src = get_or_404(db, HseEvent, body.source_id, "HSE event")
        require(db, user, "hse.manage", src.project_id)
        if src.status == "CLOSED":
            A.err(409, "SOURCE_CLOSED", "HSE event is closed")
    else:
        A.err(422, "INVALID_SOURCE", "NCR or HSE")
    if body.owner_party not in ("SUBCONTRACTOR", "EPC"):
        A.err(422, "INVALID_OWNER", "SUBCONTRACTOR or EPC")
    owner = None
    if body.owner_username:
        owner = db.scalar(select(User).where(User.username == body.owner_username))
        if not owner:
            A.err(422, "UNKNOWN_USER", "Owner not found")
    a = CorrectiveAction(project_id=src.project_id, subcontract_id=src.subcontract_id,
                         action_number=A.next_number(db, CorrectiveAction, "project_id", src.project_id, "CA", "x"),
                         source_type=body.source_type, source_id=src.id, description=body.description,
                         owner_party=body.owner_party, owner_id=owner.id if owner else None,
                         due_date=A.iso(body.due_date, "due_date", allow_future=True), created_by=user.id)
    db.add(a)
    db.flush()
    audit.record(db, user.id, "action.created", "CorrectiveAction", a.id, project_id=a.project_id,
                 after={"number": a.action_number, "source": body.source_type, "due": a.due_date})
    db.commit()
    return action_out(db, a, _names(db), user)


class DoneIn(BaseModel):
    evidence_revision_id: str | None = None
    comment: str = ""


@router.post("/corrective-actions/{aid}/done")
def action_done(aid: str, body: DoneIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = get_or_404(db, CorrectiveAction, aid, "Corrective action")
    require(db, user, "action.update", a.project_id)
    if a.status != "OPEN":
        A.err(409, "NOT_OPEN", f"Action is {a.status}")
    a.evidence_revision_id = _rev(db, user, body.evidence_revision_id, a.project_id, what="evidence the action was done")
    a.status, a.done_by, a.done_on, a.comment = "DONE", user.id, date.today().isoformat(), body.comment
    audit.record(db, user.id, "action.done", "CorrectiveAction", a.id, project_id=a.project_id)
    db.commit()
    return action_out(db, a, _names(db), user)


@router.post("/corrective-actions/{aid}/verify")
def action_verify(aid: str, body: DecisionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = get_or_404(db, CorrectiveAction, aid, "Corrective action")
    require(db, user, "ncr.approve" if a.source_type == "NCR" else "hse.manage", a.project_id)
    if a.status != "DONE":
        A.err(409, "NOT_DONE", f"Action is {a.status}")
    if user.id == a.done_by:
        A.err(403, "SEGREGATION_OF_DUTIES", "Whoever completed the action cannot verify it")
    if body.decision not in ("ACCEPT", "REJECT"):
        A.err(422, "INVALID_DECISION", "ACCEPT or REJECT")
    if body.decision == "REJECT" and len(body.comment.strip()) < 5:
        A.err(422, "REASON_REQUIRED", "Say what is still missing")
    if body.decision == "ACCEPT":
        a.status, a.verified_by, a.verified_on = "VERIFIED", user.id, date.today().isoformat()
    else:
        a.status, a.evidence_revision_id = "OPEN", None
    a.comment = body.comment
    audit.record(db, user.id, f"action.{'verified' if body.decision == 'ACCEPT' else 'reopened'}", "CorrectiveAction",
                 a.id, project_id=a.project_id, reason=body.comment or None)
    db.commit()
    return action_out(db, a, _names(db), user)


# ---------------------------------------------------------------- HSE events
def hse_out(db, e: HseEvent, names, subs, user=None, full=False) -> dict:
    acts = A.actions_for(db, "HSE", e.id)
    out = {"id": e.id, "number": e.event_number, "type": e.event_type, "severity": e.severity,
           "recordable": A.is_recordable(e), "occurred_on": e.occurred_on, "occurred_time": e.occurred_time,
           "location": e.location, "subcontract_id": e.subcontract_id,
           "subcontract_number": subs.get(e.subcontract_id, "project-wide"), "status": e.status,
           "reported_by": names.get(e.reported_by), "persons_affected": e.persons_affected, "lost_days": e.lost_days,
           "needs_investigation": A.needs_investigation(e),
           "reclassified": len(e.classification_history or []) > 1,
           "actions_open": sum(a.status != "VERIFIED" for a in acts), "actions_total": len(acts),
           "description": e.description}
    if full:
        out.update({"immediate_action": e.immediate_action, "root_cause": e.root_cause, "findings": e.findings,
                    "investigated_by": names.get(e.investigated_by),
                    "investigation_report": _doc(db, e.investigation_revision_id),
                    "classification_history": e.classification_history, "closed_by": names.get(e.closed_by),
                    "closed_on": e.closed_on, "corrective_actions": [action_out(db, a, names, user) for a in acts],
                    "history": _history(db, e.id, names)})
    if user is not None:
        m = _can(db, user, e.project_id, "hse.manage")
        out["actions"] = ([x for x, ok in (("investigate", e.status == "REPORTED"),
                                           ("reclassify", e.status != "CLOSED"), ("add_action", e.status != "CLOSED"),
                                           ("close", e.status != "CLOSED" and not out["actions_open"]
                                            and not (A.needs_investigation(e) and not e.investigated_by))) if ok] if m else [])
    return out


class HseIn(BaseModel):
    event_type: str
    severity: str = "NONE"
    occurred_on: str
    occurred_time: str = ""
    location: str = Field(min_length=2)
    description: str = Field(min_length=10)
    immediate_action: str = ""
    persons_affected: int = Field(default=0, ge=0, le=500)
    subcontract_id: str | None = None


@router.post("/projects/{pid}/hse-events", status_code=201)
def report_hse(pid: str, body: HseIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Anyone working on the project can report. Nothing reported is ever deleted."""
    if not (_can(db, user, pid, "hse.report") or _can(db, user, pid, "hse.manage")):
        require(db, user, "hse.report", pid)
    A.check_severity(body.event_type, body.severity)
    if body.subcontract_id:
        s = get_or_404(db, Subcontract, body.subcontract_id, "Subcontract")
        if s.project_id != pid:
            A.err(422, "SUBCONTRACT_NOT_IN_PROJECT", "Subcontract belongs to another project")
    if body.occurred_time and (len(body.occurred_time) != 5 or body.occurred_time[2] != ":"):
        A.err(422, "INVALID_TIME", "Time as HH:MM")
    e = HseEvent(project_id=pid, subcontract_id=body.subcontract_id,
                 event_number=A.next_number(db, HseEvent, "project_id", pid, "HSE", "x"),
                 event_type=body.event_type, severity=body.severity, occurred_on=A.iso(body.occurred_on, "occurred_on"),
                 occurred_time=body.occurred_time, location=body.location, description=body.description,
                 immediate_action=body.immediate_action, persons_affected=body.persons_affected, reported_by=user.id,
                 classification_history=[{"at": now().isoformat(), "by": user.username, "event_type": body.event_type,
                                          "severity": body.severity, "reason": "Initial report"}])
    db.add(e)
    db.flush()
    audit.record(db, user.id, "hse.reported", "HseEvent", e.id, project_id=pid,
                 after={"number": e.event_number, "type": e.event_type, "severity": e.severity})
    db.commit()
    return hse_out(db, e, _names(db), _subs(db, pid), user, full=True)


def _subs(db, pid):
    return {s.id: s.subcontract_number for s in db.scalars(select(Subcontract).where(Subcontract.project_id == pid))}


@router.get("/hse-events/{eid}")
def get_hse(eid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    e = get_or_404(db, HseEvent, eid, "HSE event")
    require(db, user, "project.read", e.project_id)
    return hse_out(db, e, _names(db), _subs(db, e.project_id), user, full=True)


class InvestigateIn(BaseModel):
    root_cause: str = Field(min_length=10)
    findings: str = Field(min_length=10)
    investigation_revision_id: str | None = None
    lost_days: int | None = Field(default=None, ge=0)


@router.post("/hse-events/{eid}/investigation")
def investigate(eid: str, body: InvestigateIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    e = get_or_404(db, HseEvent, eid, "HSE event")
    require(db, user, "hse.manage", e.project_id)
    if e.status == "CLOSED":
        A.err(409, "CLOSED", "Event is closed")
    if e.severity in A.RECORDABLE and not body.investigation_revision_id:
        A.err(422, "EVIDENCE_REQUIRED", "A recordable injury needs the investigation report")
    e.investigation_revision_id = _rev(db, user, body.investigation_revision_id, e.project_id, required=False)
    e.root_cause, e.findings, e.investigated_by = body.root_cause, body.findings, user.id
    if body.lost_days is not None:
        e.lost_days = body.lost_days
    e.status = "INVESTIGATED"
    audit.record(db, user.id, "hse.investigated", "HseEvent", e.id, project_id=e.project_id, reason=body.root_cause)
    db.commit()
    return hse_out(db, e, _names(db), _subs(db, e.project_id), user, full=True)


class ReclassifyIn(BaseModel):
    event_type: str
    severity: str = "NONE"
    reason: str = Field(min_length=15)


@router.post("/hse-events/{eid}/reclassify")
def reclassify(eid: str, body: ReclassifyIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """The original classification stays in the history; a downgrade is flagged and counted in the KPIs."""
    e = get_or_404(db, HseEvent, eid, "HSE event")
    require(db, user, "hse.manage", e.project_id)
    if e.status == "CLOSED":
        A.err(409, "CLOSED", "Event is closed")
    A.check_severity(body.event_type, body.severity)
    if (body.event_type, body.severity) == (e.event_type, e.severity):
        A.err(409, "NO_CHANGE", "Classification is unchanged")
    rank = lambda t, s: (2 + A.INJURY_SEVERITIES.index(s)) if t == "INCIDENT" else (1 if t in ("ENVIRONMENTAL", "PROPERTY_DAMAGE") else 0)  # noqa: E731
    downgrade = rank(body.event_type, body.severity) < rank(e.event_type, e.severity)
    if downgrade and user.id == e.reported_by:
        A.err(403, "SEGREGATION_OF_DUTIES", "A downgrade must be made by someone other than the reporter")
    hist = list(e.classification_history or [])
    hist.append({"at": now().isoformat(), "by": user.username, "event_type": body.event_type, "severity": body.severity,
                 "reason": body.reason, "from": f"{e.event_type}/{e.severity}", "downgrade": downgrade})
    e.classification_history, e.event_type, e.severity = hist, body.event_type, body.severity
    audit.record(db, user.id, "hse.reclassified", "HseEvent", e.id, project_id=e.project_id,
                 after={"to": f"{body.event_type}/{body.severity}", "downgrade": downgrade}, reason=body.reason)
    db.commit()
    return hse_out(db, e, _names(db), _subs(db, e.project_id), user, full=True)


@router.post("/hse-events/{eid}/close")
def close_hse(eid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    e = get_or_404(db, HseEvent, eid, "HSE event")
    require(db, user, "hse.manage", e.project_id)
    if e.status == "CLOSED":
        A.err(409, "CLOSED", "Already closed")
    if A.needs_investigation(e) and not e.investigated_by:
        A.err(409, "INVESTIGATION_REQUIRED", "Investigate (root cause and findings) before closing")
    pending = [a.action_number for a in A.actions_for(db, "HSE", e.id) if a.status != "VERIFIED"]
    if pending:
        A.err(409, "ACTIONS_OPEN", f"Corrective actions not verified: {', '.join(pending)}")
    e.status, e.closed_by, e.closed_on = "CLOSED", user.id, date.today().isoformat()
    audit.record(db, user.id, "hse.closed", "HseEvent", e.id, project_id=e.project_id)
    db.commit()
    return hse_out(db, e, _names(db), _subs(db, e.project_id), user, full=True)


# ---------------------------------------------------------------- man-hours and overviews
class HoursIn(BaseModel):
    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    hours: int = Field(ge=0, le=5_000_000)
    source: str = Field(min_length=3)


@router.put("/subcontracts/{sid}/manhours")
def record_hours(sid: str, body: HoursIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sub = load_subcontract(db, user, sid, "manhours.record")
    if body.month > date.today().isoformat()[:7]:
        A.err(422, "FUTURE_MONTH", "Man-hours are recorded for past or current months")
    row = db.scalar(select(ManHours).where(ManHours.subcontract_id == sid, ManHours.month == body.month))
    before = {"hours": row.hours} if row else None
    if not row:
        row = ManHours(subcontract_id=sid, month=body.month, hours=0, recorded_by=user.id)
        db.add(row)
    row.hours, row.source, row.recorded_by = body.hours, body.source, user.id
    audit.record(db, user.id, "manhours.recorded", "Subcontract", sid, project_id=sub.project_id, before=before,
                 after={"month": body.month, "hours": body.hours})
    db.commit()
    return {"month": row.month, "hours": row.hours}


@router.get("/subcontracts/{sid}/quality")
def quality_overview(sid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sub = load_subcontract(db, user, sid, "project.read")
    names = _names(db)
    irs = db.scalars(select(InspectionRequest).where(InspectionRequest.subcontract_id == sid)
                     .order_by(InspectionRequest.ir_number))
    ncrs = db.scalars(select(NonConformance).where(NonConformance.subcontract_id == sid)
                      .order_by(NonConformance.ncr_number))
    return {"subcontract_id": sid, "subcontract_number": sub.subcontract_number, "status": sub.status,
            "inspection_requests": [ir_out(db, i, names, user) for i in irs],
            "ncrs": [ncr_out(db, n, names, user) for n in ncrs],
            "payment_holds": [{"number": n.ncr_number, "boq_ref": n.boq_ref} for n in A.payment_holds(db, sid)],
            "kpis": A.kpis(db, [sid]),
            "can": {"request": _can(db, user, sub.project_id, "inspection.request") and sub.status in ("EXECUTED", "ACTIVE"),
                    "raise_ncr": _can(db, user, sub.project_id, "ncr.raise") and sub.status in ("EXECUTED", "ACTIVE")},
            "reference": {"points": A.INSPECTION_POINTS, "results": A.IR_RESULTS, "severities": A.SEVERITIES,
                          "dispositions": A.DISPOSITIONS, "cost_parties": A.COST_PARTIES}}


@router.get("/projects/{pid}/hse")
def hse_overview(pid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require(db, user, "project.read", pid)
    names, subs = _names(db), _subs(db, pid)
    events = db.scalars(select(HseEvent).where(HseEvent.project_id == pid)
                        .order_by(HseEvent.occurred_on.desc(), HseEvent.event_number.desc()))
    live = [s for s in db.scalars(select(Subcontract).where(Subcontract.project_id == pid,
                                                           Subcontract.status.in_(("EXECUTED", "ACTIVE"))))]
    hours = {s.subcontract_number: [{"month": h.month, "hours": h.hours} for h in db.scalars(
        select(ManHours).where(ManHours.subcontract_id == s.id).order_by(ManHours.month))] for s in live}
    return {"events": [hse_out(db, e, names, subs, user) for e in events],
            "kpis": A.kpis(db, [s.id for s in live], project_id=pid),
            "by_subcontract": [{"subcontract_id": s.id, "subcontract_number": s.subcontract_number,
                                "kpis": A.kpis(db, [s.id])} for s in live],
            "manhours": hours, "subcontracts": [{"id": s.id, "number": s.subcontract_number} for s in live],
            "can": {"report": _can(db, user, pid, "hse.report") or _can(db, user, pid, "hse.manage"),
                    "manage": _can(db, user, pid, "hse.manage"), "hours": _can(db, user, pid, "manhours.record")},
            "reference": {"types": A.HSE_TYPES, "severities": A.INJURY_SEVERITIES}}


@router.get("/subcontracts/{sid}/assurance-kpis")
def assurance_kpis(sid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Defined, reproducible measures for the subcontractor scorecard (blueprint 6.2)."""
    load_subcontract(db, user, sid, "project.read")
    return {"as_of": date.today().isoformat(), "kpis": A.kpis(db, [sid])}


@router.get("/ncrs/{nid}/trace")
def ncr_trace(nid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    n = get_or_404(db, NonConformance, nid, "NCR")
    require(db, user, "project.read", n.project_id)
    names = _names(db)
    nodes, edges = [{"kind": "NCR", "id": n.id, "label": f"{n.ncr_number} {n.title} ({n.severity}, {n.status})"}], []
    if n.source_ir_id:
        i = db.get(InspectionRequest, n.source_ir_id)
        nodes.append({"kind": "Inspection", "id": i.id, "label": f"{i.ir_number} {i.activity} — {i.status} by {names.get(i.inspected_by)}"})
        edges.append({"from": i.id, "type": "GAVE_RISE_TO", "to": n.id})
        if i.report_revision_id:
            d = _doc(db, i.report_revision_id)
            nodes.append({"kind": "Evidence", "id": f"r-{i.id}", "label": f"{d['document_number']} rev {d['revision']}"})
            edges.append({"from": i.id, "type": "EVIDENCED_BY", "to": f"r-{i.id}"})
    for a in A.actions_for(db, "NCR", n.id):
        nodes.append({"kind": "CorrectiveAction", "id": a.id, "label": f"{a.action_number} {a.description[:60]} ({a.status})"})
        edges.append({"from": n.id, "type": "CORRECTED_BY", "to": a.id})
    if n.hold_payment:
        state = "holding payment" if n.status in A.NCR_OPEN else "payment hold released"
        nodes.append({"kind": "PaymentHold", "id": f"h-{n.id}", "label": f"BOQ {n.boq_ref}: {state}"})
        edges.append({"from": n.id, "type": "AFFECTS", "to": f"h-{n.id}"})
    if n.closure_revision_id:
        d = _doc(db, n.closure_revision_id)
        nodes.append({"kind": "Evidence", "id": f"c-{n.id}", "label": f"Closure: {d['document_number']} rev {d['revision']}"})
        edges.append({"from": n.id, "type": "CLOSED_BY", "to": f"c-{n.id}"})
    return {"nodes": nodes, "edges": edges}
