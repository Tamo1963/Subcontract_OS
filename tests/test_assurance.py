"""Quality (inspections, NCRs) and HSE registers with corrective actions (ADR-0011)."""
from datetime import date, timedelta

from tests.conftest import H

ROHAN, ARJUN, SANA, ANITA, KABIR, MEERA = ("rohan.site", "arjun.qaqc", "sana.hse", "anita.contracts",
                                           "kabir.commercial", "meera.approver")


def day(n):
    return (date.today() + timedelta(days=n)).isoformat()


def call(client, method, who, url, **kw):
    return getattr(client, method)(f"/api/v1{url}", headers=H(who), **kw)


def ok(r, code=200):
    assert r.status_code == code, r.text
    return r.json()


def err(r):
    return r.json()["error"]["code"]


def doc(client, world, number="IRR-SC-101-01-002"):
    docs = ok(call(client, "get", ANITA, f"/projects/{world['project_id']}/documents"))
    return next(d for d in docs if d["document_number"] == number)["revisions"][0]["id"]


def quality(client, world, who=ARJUN):
    return ok(call(client, "get", who, f"/subcontracts/{world['sc1']}/quality"))


def by_number(rows, number):
    return next(r for r in rows if r["number"] == number)


def new_ir(client, world, **kw):
    body = {"itp_reference": "ITP-PIP-001 step 3", "inspection_point": "HOLD", "activity": "Fit-up check before welding",
            "location": "PR-3", "boq_ref": "3.01", "requested_for": day(1), **kw}
    return ok(call(client, "post", ROHAN, f"/subcontracts/{world['sc1']}/inspection-requests", json=body), 201)


def kpi(rows, name):
    return next(k for k in rows if k["name"] == name)


# ---------------------------------------------------------------- inspections
def test_inspection_result_needs_report_and_a_second_person(client, world):
    ir = new_ir(client, world)
    url = f"/inspection-requests/{ir['id']}/result"
    assert call(client, "post", ROHAN, url, json={"result": "ACCEPTED", "inspected_on": day(0)}).status_code == 403
    assert err(call(client, "post", ARJUN, url, json={"result": "ACCEPTED", "inspected_on": day(0)})) == "EVIDENCE_REQUIRED"
    assert err(call(client, "post", ARJUN, url, json={"result": "REJECTED", "inspected_on": day(0),
                                                       "report_revision_id": doc(client, world)})) == "REASON_REQUIRED"
    assert err(call(client, "post", ARJUN, url, json={"result": "ACCEPTED", "inspected_on": day(2),
                                                       "report_revision_id": doc(client, world)})) == "FUTURE_DATE"
    out = ok(call(client, "post", ARJUN, url, json={"result": "ACCEPTED", "inspected_on": day(0),
                                                     "report_revision_id": doc(client, world)}))
    assert out["status"] == "ACCEPTED" and out["inspected_by"] == ARJUN and out["report"]["document_number"]
    # QA cannot inspect what QA requested
    own = ok(call(client, "post", ARJUN, f"/subcontracts/{world['sc1']}/inspection-requests", json={
        "itp_reference": "ITP-PIP-001", "inspection_point": "REVIEW", "activity": "Review of NDT records",
        "requested_for": day(0)}), 201)
    assert err(call(client, "post", ARJUN, f"/inspection-requests/{own['id']}/result",
                    json={"result": "ACCEPTED", "inspected_on": day(0), "report_revision_id": doc(client, world)})) \
        == "SEGREGATION_OF_DUTIES"


def test_reinspection_chain_and_first_pass_kpi(client, world):
    q = quality(client, world)
    assert kpi(q["kpis"], "First-pass inspection acceptance")["value"] == 50.0       # IR-001 passed, IR-002 failed
    ir2 = by_number(q["inspection_requests"], "IR-002")
    r = call(client, "post", ROHAN, f"/subcontracts/{world['sc1']}/inspection-requests", json={
        "itp_reference": "ITP-PIP-001", "inspection_point": "WITNESS", "activity": "Another re-inspection", "requested_for": day(1),
        "previous_ir_id": ir2["id"]})
    assert err(r) == "ALREADY_REINSPECTED"                                       # IR-003 already follows IR-002
    ir3 = by_number(q["inspection_requests"], "IR-003")
    assert ir3["attempt"] == 2 and ir3["previous_ir_id"] == ir2["id"]
    ok(call(client, "post", ARJUN, f"/inspection-requests/{ir3['id']}/result", json={
        "result": "ACCEPTED", "inspected_on": day(0), "report_revision_id": doc(client, world)}))
    k = kpi(quality(client, world)["kpis"], "First-pass inspection acceptance")
    assert (k["value"], k["numerator"], k["denominator"]) == (50.0, 1, 2)       # re-inspections never count
    acc = by_number(q["inspection_requests"], "IR-001")
    assert err(call(client, "post", ROHAN, f"/subcontracts/{world['sc1']}/inspection-requests", json={
        "itp_reference": "ITP-PIP-001", "inspection_point": "HOLD", "activity": "Re-inspection of an accepted item",
        "requested_for": day(1), "previous_ir_id": acc["id"]})) == "NOT_A_REINSPECTION"


# ---------------------------------------------------------------- NCRs
def test_ncr_lifecycle_and_segregation(client, world):
    sid = world["sc1"]
    assert call(client, "post", KABIR, f"/subcontracts/{sid}/ncrs", json={
        "title": "Wrong gasket", "description": "Spiral-wound gasket of wrong rating", "severity": "MAJOR",
        "boq_ref": "3.01"}).status_code == 403
    assert err(call(client, "post", ARJUN, f"/subcontracts/{sid}/ncrs", json={
        "title": "Wrong gasket fitted", "description": "Spiral-wound gasket of wrong rating", "severity": "MAJOR"})) \
        == "BOQ_REF_REQUIRED"                                                        # a hold needs its BOQ item
    n = ok(call(client, "post", ARJUN, f"/subcontracts/{sid}/ncrs", json={
        "title": "Wrong gasket rating fitted", "description": "Spiral-wound gaskets of class 150 fitted on class 300 flanges",
        "severity": "MINOR", "boq_ref": "3.01"}), 201)
    assert n["hold_payment"] is False and n["status"] == "OPEN"
    url = f"/ncrs/{n['id']}"
    assert err(call(client, "post", ROHAN, f"{url}/disposition", json={
        "root_cause": "Gasket store mix-up at issue", "disposition": "USE_AS_IS", "cost_responsibility": "SUBCONTRACTOR",
        "note": "short"})) == "JUSTIFICATION_REQUIRED"
    ok(call(client, "post", ROHAN, f"{url}/disposition", json={
        "root_cause": "Gasket store mix-up at issue", "disposition": "REWORK", "cost_responsibility": "SUBCONTRACTOR"}))
    # the proposer cannot approve: give Rohan QA rights too
    ok(call(client, "post", "priya.coord", f"/projects/{world['project_id']}/members",
            json={"username": ROHAN, "roles": ["construction_manager", "qaqc_manager"]}), 201)
    assert err(call(client, "post", ROHAN, f"{url}/disposition-decision", json={"decision": "APPROVE"})) == "SEGREGATION_OF_DUTIES"
    ok(call(client, "post", ARJUN, f"{url}/disposition-decision", json={"decision": "APPROVE"}))
    assert err(call(client, "post", ARJUN, f"{url}/close", json={"closure_revision_id": doc(client, world)})) == "NO_CORRECTIVE_ACTION"
    a = ok(call(client, "post", ARJUN, "/corrective-actions", json={
        "source_type": "NCR", "source_id": n["id"], "description": "Replace gaskets with class 300 and re-torque",
        "due_date": day(2)}), 201)
    assert err(call(client, "post", ARJUN, f"{url}/close", json={"closure_revision_id": doc(client, world)})) == "ACTIONS_OPEN"
    assert err(call(client, "post", ANITA, f"/corrective-actions/{a['id']}/done", json={})) == "EVIDENCE_REQUIRED"
    ok(call(client, "post", ANITA, f"/corrective-actions/{a['id']}/done", json={"evidence_revision_id": doc(client, world)}))
    assert call(client, "post", SANA, f"/corrective-actions/{a['id']}/verify", json={"decision": "ACCEPT"}).status_code == 403
    ok(call(client, "post", ARJUN, f"/corrective-actions/{a['id']}/verify", json={"decision": "ACCEPT"}))
    assert err(call(client, "post", ARJUN, f"{url}/close", json={})) == "EVIDENCE_REQUIRED"
    out = ok(call(client, "post", ARJUN, f"{url}/close", json={"closure_revision_id": doc(client, world)}))
    assert out["status"] == "CLOSED" and out["closed_by"] == ARJUN
    assert [h["action"] for h in out["history"]][:3] == ["ncr.raised", "ncr.disposition_proposed", "ncr.disposition_approved"]


def test_major_ncr_holds_payment_until_closed(client, world):
    sid = world["sc1"]
    m = ok(call(client, "post", KABIR, f"/subcontracts/{sid}/measurements", json={
        "period_from": day(-1), "period_to": day(0), "evidence_revision_id": doc(client, world, "MB-SC-101-01-003"),
        "lines": [{"boq_ref": "2.01", "description": "Spool fabrication", "unit": "dia-inch", "quantity": "100", "rate": "950"}]}), 201)
    ok(call(client, "post", ROHAN, f"/measurements/{m['id']}/verify", json={"decision": "VERIFY"}))
    r = call(client, "post", KABIR, f"/subcontracts/{sid}/payment-advices", json={"measurement_ids": [m["id"]]})
    assert err(r) == "NCR_PAYMENT_HOLD" and "NCR-001" in r.json()["error"]["message"]
    q = quality(client, world)
    n1 = by_number(q["ncrs"], "NCR-001")
    assert q["payment_holds"] == [{"number": "NCR-001", "boq_ref": "2.01"}] and "close" not in n1["actions"]
    ca = ok(call(client, "get", ARJUN, f"/ncrs/{n1['id']}"))["corrective_actions"][0]
    assert ca["status"] == "DONE" and "verify" in ca["actions"]
    ok(call(client, "post", ARJUN, f"/corrective-actions/{ca['id']}/verify", json={"decision": "ACCEPT"}))
    ok(call(client, "post", ARJUN, f"/ncrs/{n1['id']}/close", json={"closure_revision_id": doc(client, world, "WRR-SC-101-01-014")}))
    assert ok(call(client, "post", KABIR, f"/subcontracts/{sid}/payment-advices", json={"measurement_ids": [m["id"]]}), 201)
    t = ok(call(client, "get", "dev.audit", f"/ncrs/{n1['id']}/trace"))
    assert {"Inspection", "CorrectiveAction", "PaymentHold", "Evidence"} <= {x["kind"] for x in t["nodes"]}
    assert any("released" in x["label"] for x in t["nodes"] if x["kind"] == "PaymentHold")


def test_void_needs_another_qa_person(client, world):
    n = ok(call(client, "post", ARJUN, f"/subcontracts/{world['sc1']}/ncrs", json={
        "title": "Duplicate of NCR-001", "description": "Raised twice by mistake for line 6-P-1203", "severity": "MINOR"}), 201)
    assert err(call(client, "post", ARJUN, f"/ncrs/{n['id']}/void", json={"reason": "Duplicate"})) == "SEGREGATION_OF_DUTIES"
    ok(call(client, "post", "priya.coord", f"/projects/{world['project_id']}/members",
            json={"username": ROHAN, "roles": ["construction_manager", "qaqc_manager"]}), 201)
    assert ok(call(client, "post", ROHAN, f"/ncrs/{n['id']}/void", json={"reason": "Duplicate of NCR-001"}))["status"] == "VOID"


# ---------------------------------------------------------------- HSE
def test_anyone_can_report_and_severity_rules(client, world):
    pid = world["project_id"]
    body = {"event_type": "INCIDENT", "occurred_on": day(0), "location": "PR-1", "description": "Twisted ankle on cable"}
    assert err(call(client, "post", KABIR, f"/projects/{pid}/hse-events", json=body)) == "SEVERITY_REQUIRED"
    assert err(call(client, "post", KABIR, f"/projects/{pid}/hse-events",
                    json={**body, "event_type": "NEAR_MISS", "severity": "LOST_TIME"})) == "SEVERITY_NOT_APPLICABLE"
    assert err(call(client, "post", KABIR, f"/projects/{pid}/hse-events",
                    json={**body, "severity": "FIRST_AID", "occurred_on": day(1)})) == "FUTURE_DATE"
    e = ok(call(client, "post", KABIR, f"/projects/{pid}/hse-events", json={**body, "severity": "FIRST_AID"}), 201)
    assert e["number"] == "HSE-005" and e["classification_history"][0]["reason"] == "Initial report"
    assert call(client, "post", "dev.audit", f"/projects/{pid}/hse-events",
                json={**body, "severity": "FIRST_AID"}).status_code == 403        # auditors read only
    assert call(client, "delete", SANA, f"/hse-events/{e['id']}").status_code in (404, 405)  # never deleted


def test_reclassification_keeps_history_and_downgrades_are_counted(client, world):
    pid = world["project_id"]
    h = ok(call(client, "get", SANA, f"/projects/{pid}/hse"))
    e3 = by_number(h["events"], "HSE-003")
    full = ok(call(client, "get", SANA, f"/hse-events/{e3['id']}"))
    assert [x["severity"] for x in full["classification_history"]] == ["FIRST_AID", "MEDICAL_TREATMENT"]
    assert full["recordable"] is True and full["investigation_report"]["document_number"] == "HSE-INV-003"
    before = kpi(h["kpis"], "Recordable injury rate (TRIR)")
    assert before["numerator"] == 1 and before["denominator"] == 201000   # SC-101-01 131,000 + SC-101-03 6,000 + SC-101-04 64,000
    assert call(client, "post", SANA, f"/hse-events/{e3['id']}/reclassify",
                json={"event_type": "INCIDENT", "severity": "FIRST_AID", "reason": "short"}).status_code == 422
    ok(call(client, "post", "priya.coord", f"/projects/{pid}/members",
            json={"username": ROHAN, "roles": ["construction_manager", "hse_manager"]}), 201)
    r = call(client, "post", ROHAN, f"/hse-events/{e3['id']}/reclassify", json={
        "event_type": "INCIDENT", "severity": "FIRST_AID", "reason": "Treatment was only an eye wash after all."})
    assert err(r) == "SEGREGATION_OF_DUTIES"                                   # the reporter cannot downgrade
    out = ok(call(client, "post", SANA, f"/hse-events/{e3['id']}/reclassify", json={
        "event_type": "INCIDENT", "severity": "FIRST_AID", "reason": "Hospital note confirms only irrigation was needed."}))
    assert out["classification_history"][-1]["downgrade"] is True and len(out["classification_history"]) == 3
    after = ok(call(client, "get", SANA, f"/projects/{pid}/hse"))["kpis"]
    assert kpi(after, "Recordable injury rate (TRIR)")["numerator"] == 0
    assert kpi(after, "Events reclassified downward")["value"] == 1                # visible, not hidden


def test_closing_hse_events_needs_investigation_and_verified_actions(client, world):
    pid = world["project_id"]
    e = ok(call(client, "post", ROHAN, f"/projects/{pid}/hse-events", json={
        "event_type": "INCIDENT", "severity": "LOST_TIME", "occurred_on": day(0), "location": "PR-4",
        "description": "Fall from a mobile scaffold platform", "persons_affected": 1, "subcontract_id": world["sc1"]}), 201)
    url = f"/hse-events/{e['id']}"
    assert call(client, "post", ROHAN, f"{url}/close").status_code == 403
    assert err(call(client, "post", SANA, f"{url}/close")) == "INVESTIGATION_REQUIRED"
    assert err(call(client, "post", SANA, f"{url}/investigation", json={
        "root_cause": "Outrigger not deployed on the scaffold", "findings": "Scaffold tag not checked"})) == "EVIDENCE_REQUIRED"
    ok(call(client, "post", SANA, f"{url}/investigation", json={
        "root_cause": "Outrigger not deployed on the scaffold", "findings": "Scaffold tag not checked before use",
        "investigation_revision_id": doc(client, world, "HSE-INV-003"), "lost_days": 4}))
    a = ok(call(client, "post", SANA, "/corrective-actions", json={
        "source_type": "HSE", "source_id": e["id"], "description": "Scaffold inspection tags checked at every permit",
        "due_date": day(3)}), 201)
    assert err(call(client, "post", SANA, f"{url}/close")) == "ACTIONS_OPEN"
    ok(call(client, "post", ROHAN, f"/corrective-actions/{a['id']}/done", json={"evidence_revision_id": doc(client, world, "TBT-SC-101-01-031")}))
    assert err(call(client, "post", SANA, f"/corrective-actions/{a['id']}/verify", json={"decision": "REJECT"})) == "REASON_REQUIRED"
    ok(call(client, "post", SANA, f"/corrective-actions/{a['id']}/verify", json={"decision": "ACCEPT"}))
    assert ok(call(client, "post", SANA, f"{url}/close"))["status"] == "CLOSED"
    k = ok(call(client, "get", SANA, f"/subcontracts/{world['sc1']}/assurance-kpis"))["kpis"]
    lt = kpi(k, "Lost-time injury frequency (LTIFR)")
    assert lt["numerator"] == 1 and lt["value"] == round(1_000_000 / 131000, 2)


def test_manhours_kpi_definitions_and_access(client, world):
    sid = world["sc1"]
    assert call(client, "put", KABIR, f"/subcontracts/{sid}/manhours",
                json={"month": day(0)[:7], "hours": 1, "source": "x" * 3}).status_code == 403
    nxt = (date.today().replace(day=28) + timedelta(days=5)).isoformat()[:7]
    assert err(call(client, "put", ROHAN, f"/subcontracts/{sid}/manhours",
                    json={"month": nxt, "hours": 1000, "source": "Gate system"})) == "FUTURE_MONTH"
    ok(call(client, "put", ROHAN, f"/subcontracts/{sid}/manhours", json={"month": day(0)[:7], "hours": 69000, "source": "Gate system"}))
    k = ok(call(client, "get", ANITA, f"/subcontracts/{sid}/assurance-kpis"))["kpis"]
    trir = kpi(k, "Recordable injury rate (TRIR)")
    assert trir["denominator"] == 38000 + 52000 + 69000 and trir["value"] == round(1 * 200000 / 159000, 2)
    assert all({"formula", "numerator", "denominator", "source"} <= set(x) for x in k)
    assert call(client, "get", "omar.solar", f"/subcontracts/{sid}/quality").status_code == 403
    assert call(client, "get", "omar.solar", f"/projects/{world['project_id']}/hse").status_code == 403
    dash = ok(call(client, "get", ANITA, f"/projects/{world['project_id']}/dashboard"))["assurance"]
    assert dash["ncrs_open"] == 1 and [h["number"] for h in dash["payment_holds"]] == ["NCR-001"] and dash["recordables"] == 1
