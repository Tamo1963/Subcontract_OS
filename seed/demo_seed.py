"""Load the demo pilot through the public API, so every invariant and audit rule applies.

    python -m seed.demo_seed            # fresh demo database in ./var
All organisations, people and values are fictional.
"""
import shutil
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import select

SAMPLES = Path(__file__).parent / "sample_documents"

USERS = [  # username, full name, global roles, clearance
    ("sys.admin", "System Administrator", ["system_admin"], "INTERNAL"),
    ("priya.coord", "Priya Nair - Project Coordinator", ["project_coordinator"], "RESTRICTED"),
    ("ravi.registry", "Ravi Kumar - Registry Manager", ["registry_manager"], "CONFIDENTIAL"),
    ("anita.contracts", "Anita Desai - Contracts Manager", [], "RESTRICTED"),
    ("vikram.legal", "Vikram Rao - Legal Reviewer", [], "RESTRICTED"),
    ("meera.approver", "Meera Iyer - Contracts Approver", [], "RESTRICTED"),
    ("kabir.commercial", "Kabir Shah - Commercial Manager", [], "RESTRICTED"),
    ("rohan.site", "Rohan Iyer - Construction Manager", [], "CONFIDENTIAL"),
    ("lata.accounts", "Lata Nair - Accounts", [], "CONFIDENTIAL"),
    ("arjun.qaqc", "Arjun Mehta - QA/QC Manager", [], "CONFIDENTIAL"),
    ("sana.hse", "Sana Khan - HSE Manager", [], "CONFIDENTIAL"),
    ("dev.audit", "Dev Patel - Auditor", [], "RESTRICTED"),
    ("omar.solar", "Omar Sheikh - Solar project team", [], "CONFIDENTIAL"),
]
P101_ROLES = {"anita.contracts": ["contracts_manager"], "vikram.legal": ["legal_reviewer"],
              "meera.approver": ["contracts_approver"], "kabir.commercial": ["commercial_manager"],
              "rohan.site": ["construction_manager"], "lata.accounts": ["accounts"],
              "arjun.qaqc": ["qaqc_manager"],
              "sana.hse": ["hse_manager"], "dev.audit": ["auditor"], "ravi.registry": ["registry_manager"]}


def create_users(db, temporary_password: str | None = None):
    """Create the demo users. With a temporary password, every user must change it at first sign-in."""
    from app import auth
    from app.models import User
    hashed = auth.hash_password(temporary_password) if temporary_password else None
    for username, name, roles, clr in USERS:
        u = db.scalar(select(User).where(User.username == username))
        if not u:
            u = User(username=username, full_name=name, roles=roles, clearance=clr)
            db.add(u)
        u.password_hash, u.must_change_password = hashed, bool(hashed)
    db.commit()


def ok(r, *codes):
    if r.status_code not in (codes or (200, 201)):
        raise RuntimeError(f"{r.request.method} {r.request.url} -> {r.status_code}: {r.text}")
    return r.json()


def upload(c, who, project_id, path: Path, number, rev, dtype, **extra):
    with open(path, "rb") as f:
        return ok(c.post("/api/v1/documents", headers={"X-User": who},
                         data={"project_id": project_id, "document_number": number, "revision": rev,
                               "document_type": dtype, "title": extra.pop("title", path.stem), **extra},
                         files={"file": (path.name, f.read())}))


def decide_rows(c, rows, overrides):
    """Legal decides every flow-down row: overrides first, else the machine proposal is accepted."""
    for m in rows:
        disp, why, treat = overrides.get(m["clause_reference"], (m["proposed_disposition"],
                                                                 "Proposal reviewed and accepted.", None))
        if m["source_document"] == "EPC-101-GCC" and m["clause_reference"] == "8.4":
            disp, why, treat = "NOT_APPLICABLE", ("Amended by EPC-101-PC cl. 8.4, which takes precedence; flowed "
                                                  "down under that row."), None
        if m["source_document"] == "EPC-101-PC" and m["clause_reference"] == "8.4":
            disp, why, treat = "ADAPTED", "PC amends GCC 8.4 to 10 days; subcontract notice set at 7 days.", \
                               "Subcontractor shall notify the Contractor within 7 days of becoming aware of a delay event."
        ok(c.post(f"/api/v1/flowdown-mappings/{m['id']}/decision", headers={"X-User": "vikram.legal"},
                  json={"disposition": disp, "rationale": why, "subcontract_treatment": treat}))


def seed_enablers(c, pid, sc1):
    """Site enablers (ADR-0009). Dates are relative to today so lateness is live."""
    H = lambda u: {"X-User": u}   # noqa: E731
    day = lambda n: (date.today() + timedelta(days=n)).isoformat()  # noqa: E731
    hnd = upload(c, "rohan.site", pid, SAMPLES / "HND-EN-001_Work_Front_Handover.txt", "HND-EN-001", "0",
                 "CORRESPONDENCE", title="Work-front handover certificate PR-1/PR-2", source_party="EPC_CONTRACTOR")
    ok(c.post(f"/api/v1/revisions/{hnd['revision_id']}/approve", headers=H("vikram.legal"), json={}))
    spec = [  # number order matters: EN-001..EN-007
        ("WORK_FRONT", "Work fronts PR-1 and PR-2 (pipe rack)", "Unit 100 pipe rack", "", -60, -58, [(sc1, -55, "piping erection start")]),
        ("POWER", "Construction power 415 V, Unit 100 (DB-07)", "Unit 100", "250 kVA", -60, -57, [(sc1, -55, "welding sets and tools")]),
        ("LAYDOWN_AREA", "Laydown and pipe-spool yard LD-2", "North-east yard", "6,000 m2", -65, -62, [(sc1, -55, "spool storage")]),
        ("WORK_FRONT", "Work front PR-3 (pipe rack)", "Unit 100 pipe rack, grid 12-20", "", -45, -14, [(sc1, -45, "PR-3 piping erection")]),
        ("WATER", "Hydrotest water supply with filling pumps", "Unit 100 test point TW-3", "120 m3/h", 20, None, [(sc1, 25, "hydrotest of test packs TP-0010 onwards")]),
        ("WORK_FRONT", "Substation SS-1 building handed over for E&I", "Substation SS-1", "", -5, None, []),
        ("CRANE", "250 t crawler crane for PR-4 heavy lifts", "Unit 100", "250 t", 40, None, [(sc1, 45, "PR-4 module lifts")]),
    ]
    ids = {}
    for n, (etype, name, loc, cap, planned, ready, links) in enumerate(spec, 1):
        e = ok(c.post(f"/api/v1/projects/{pid}/enablers", headers=H("rohan.site"), json={
            "enabler_type": etype, "name": name, "location": loc, "capacity": cap, "planned_date": day(planned),
            "responsible_party": "EPC", "cost_allocation": "EPC",
            "depends_on": [ids["EN-002"]] if n == 5 else []}))
        ids[e["number"]] = e["id"]
        for sid, need, why in links:
            ok(c.post(f"/api/v1/enablers/{e['id']}/links", headers=H("rohan.site"),
                      json={"subcontract_id": sid, "need_by_date": day(need), "purpose": why}))
        if ready is not None:
            ok(c.post(f"/api/v1/enablers/{e['id']}/ready", headers=H("rohan.site"),
                      json={"actual_date": day(ready), "document_revision_id": hnd["revision_id"]}))
            ok(c.post(f"/api/v1/enablers/{e['id']}/verify", headers=H("priya.coord"), json={"decision": "ACCEPT"}))
    ok(c.patch(f"/api/v1/enablers/{ids['EN-005']}", headers=H("rohan.site"), json={"forecast_date": day(35)}))
    ok(c.patch(f"/api/v1/enablers/{ids['EN-006']}", headers=H("rohan.site"), json={"forecast_date": day(12),
              "notes": "Cable trench civil works late; building roofing incomplete."}))
    return ids


def mobilise(c, pid, sid, dossier_no, enablers, complete):
    """Submit the dossier as evidence and have the right second person verify each item."""
    H = lambda u: {"X-User": u}   # noqa: E731
    dossier = upload(c, "anita.contracts", pid, SAMPLES / f"{dossier_no}_Mobilisation_Dossier.txt", dossier_no, "0",
                     "CORRESPONDENCE", title="Mobilisation dossier", subcontract_id=sid, source_party="SUBCONTRACTOR")
    items = ok(c.get(f"/api/v1/subcontracts/{sid}/mobilisation", headers=H("anita.contracts")))["items"]
    verifier = {"commercial_manager": "kabir.commercial", "contracts_manager": "kabir.commercial",
                "hse_manager": "sana.hse", "qaqc_manager": "arjun.qaqc", "construction_manager": "rohan.site",
                "project_coordinator": "rohan.site", "project_controls": "rohan.site"}
    site_enabler = {"SITE-02": "EN-001", "SITE-03": "EN-002", "SITE-04": "EN-003"} if complete else \
                   {"SITE-02": "EN-006", "SITE-03": "EN-002"}
    plan = ({} if complete else {"DOC-01": "verify", "DOC-02": "verify", "DOC-03": "verify", "DOC-05": "verify",
                                 "RES-01": "verify", "ELE-02": "submit", "DOC-04": "submit", "RES-02": "submit"})
    for it in items:
        code = it["code"]
        if code in site_enabler:
            ok(c.post(f"/api/v1/mobilisation-items/{it['id']}/enabler", headers=H("anita.contracts"),
                      json={"enabler_id": enablers[site_enabler[code]]}))
        action = "verify" if complete else plan.get(code)
        if code == "SITE-05" and complete:
            ok(c.post(f"/api/v1/mobilisation-items/{it['id']}/exception", headers=H("meera.approver"), json={
                "reason": "Shared EPC site office used until the subcontractor's cabins arrive; welfare checked by HSE."}))
            continue
        if not action:
            continue
        if code in site_enabler:
            r = c.post(f"/api/v1/mobilisation-items/{it['id']}/submit", headers=H("rohan.site"), json={})
            if r.status_code != 200:
                continue          # enabler not ready yet: the item stays open
        else:
            ok(c.post(f"/api/v1/mobilisation-items/{it['id']}/submit", headers=H("anita.contracts"),
                      json={"document_revision_id": dossier["revision_id"], "note": f"Dossier section for {code}"}))
        if action == "verify":
            who = verifier[it["verifier_roles"][0]]
            if code in site_enabler:
                who = "priya.coord"
            ok(c.post(f"/api/v1/mobilisation-items/{it['id']}/verify", headers=H(who), json={"decision": "ACCEPT"}))


def seed_sc3(c, pid, mcid, konkan_id, enablers):
    """SC-101-03 (E&I): executed, still mobilising; held by the late substation handover (EN-006)."""
    H = lambda u: {"X-User": u}   # noqa: E731
    sc3 = ok(c.post("/api/v1/subcontracts", headers={**H("anita.contracts"), "Idempotency-Key": "seed-sc-101-03"}, json={
        "project_id": pid, "main_contract_id": mcid, "subcontractor_id": konkan_id, "subcontract_number": "SC-101-03",
        "scope_summary": "Electrical and instrumentation installation, Unit 100", "discipline": "ELECTRICAL",
        "currency": "INR", "contract_value": "48000000.00"}))
    rows = ok(c.post(f"/api/v1/subcontracts/{sc3['id']}/flowdown-mappings/generate", headers=H("anita.contracts")))
    decide_rows(c, rows, {
        "8.7": ("COMMERCIAL_DEVIATION", "LDs flowed down at 0.5%/week capped at 5% (approved deviation).",
                "Subcontract LDs 0.5% per week, cap 5% of Subcontract Price, mapped to E&I mechanical completion."),
        "17.1": ("PROJECT_SPECIFIC", "Indemnity limited to subcontract scope; cap 100% of subcontract value.",
                 "Special Condition SC-7: indemnity and cap."),
        "18.1": ("PROJECT_SPECIFIC", "Insurances sized to subcontract value.",
                 "Special Condition SC-8: insurances within 14 days of Commencement Date."),
        "15.2": ("ADAPTED", "Termination for default with 7-day cure period.", "7-day cure notice."),
        "20.1": ("ADAPTED", "Arbitration flows down with joinder.", "Arbitration, seat New Delhi, joinder."),
    })
    for target, who in (("TECHNICAL_REVIEW", "anita.contracts"), ("COMMERCIAL_REVIEW", "anita.contracts"),
                        ("LEGAL_REVIEW", "anita.contracts"), ("APPROVAL_PENDING", "vikram.legal"),
                        ("APPROVED_FOR_EXECUTION", "meera.approver")):
        ok(c.post(f"/api/v1/subcontracts/{sc3['id']}/transitions", headers=H(who), json={"target": target}))
    signed = upload(c, "anita.contracts", pid, SAMPLES / "SC-101-03-Agreement_signed.txt", "SC-101-03-AGR", "0",
                    "SUBCONTRACT", title="Subcontract Agreement (signed)", subcontract_id=sc3["id"],
                    source_party="EPC_CONTRACTOR")
    ok(c.post(f"/api/v1/revisions/{signed['revision_id']}/approve", headers=H("vikram.legal"), json={}))
    ok(c.post(f"/api/v1/subcontracts/{sc3['id']}/transitions", headers=H("anita.contracts"), json={"target": "EXECUTED"}))
    for code, need, why in (("EN-006", 3, "E&I installation start in SS-1"), ("EN-002", 5, "temporary power for SS-1")):
        ok(c.post(f"/api/v1/enablers/{enablers[code]}/links", headers=H("rohan.site"),
                  json={"subcontract_id": sc3["id"], "need_by_date": (date.today() + timedelta(days=need)).isoformat(),
                        "purpose": why}))
    mobilise(c, pid, sc3["id"], "MOB-SC-101-03", enablers, complete=False)
    return sc3


CLOSEOUT_REVIEWERS = {"qaqc_manager": "arjun.qaqc", "construction_manager": "rohan.site",
                      "project_coordinator": "priya.coord", "contracts_manager": "anita.contracts",
                      "hse_manager": "sana.hse"}


def _registered(c, pid, who, file, number, title, sub, doc_type="CORRESPONDENCE", party="SUBCONTRACTOR"):
    rid = upload(c, who, pid, SAMPLES / file, number, "0", doc_type, title=title, subcontract_id=sub,
                 source_party=party)["revision_id"]
    ok(c.post(f"/api/v1/revisions/{rid}/approve", headers={"X-User": "vikram.legal"}, json={}))
    return rid


def _review_dossier(c, sid, rid, plan):
    """plan: code -> 'accept' | 'submit' | 'na' (codes not listed are left missing)."""
    H = lambda u: {"X-User": u}   # noqa: E731
    for it in ok(c.get(f"/api/v1/subcontracts/{sid}/closeout", headers=H("priya.coord")))["dossier"]["items"]:
        act = plan.get(it["code"], plan.get("*"))
        if act == "na" and not it["mandatory"]:
            ok(c.post(f"/api/v1/dossier-items/{it['id']}/review", headers=H("priya.coord"), json={
                "decision": "NOT_APPLICABLE", "comment": "Not in this subcontract's scope (no equipment supplied)."}))
            continue
        if act not in ("accept", "submit"):
            continue
        ok(c.post(f"/api/v1/dossier-items/{it['id']}/submit", headers=H("priya.coord"),
                  json={"evidence_revision_id": rid}))
        if act == "accept":
            who = next(CLOSEOUT_REVIEWERS[r] for r in it["reviewer_roles"] if CLOSEOUT_REVIEWERS[r] != "priya.coord")
            ok(c.post(f"/api/v1/dossier-items/{it['id']}/review", headers=H(who),
                      json={"decision": "ACCEPT", "comment": "Checked against the handover requirements."}))


def seed_closeout_sc1(c, pid, sc):
    """SC-101-01 is nearing completion: punch walk-down done, handover dossier part-assembled (ADR-0012)."""
    H = lambda u: {"X-User": u}   # noqa: E731
    day = lambda n: (date.today() + timedelta(days=n)).isoformat()  # noqa: E731
    wd = _registered(c, pid, "rohan.site", "WD-SC-101-01-001_Punch_Walkdown.txt", "WD-SC-101-01-001",
                     "Punch walk-down record, test packs TP-0001 to TP-0012", sc, party="EPC_CONTRACTOR")
    items = {}
    for key, cat, desc, loc, ref, tgt in (
            ("p1", "A", "Missing pipe support PS-114 at line 6-P-1207 (load-bearing)", "Rack PR-2, grid C/4", "TP-0007", 7),
            ("p2", "A", "Flange bolting not torqued to procedure at spool 6-P-1203-S04", "Rack PR-2", "TP-0003", 5),
            ("p3", "B", "Permanent line identification tags not fitted", "Rack PR-1", "TP-0001", 21),
            ("p4", "C", "Touch-up painting at weld joints after repair", "Rack PR-2", "TP-0005", 30)):
        items[key] = ok(c.post(f"/api/v1/subcontracts/{sc}/punch-items", headers=H("arjun.qaqc"), json={
            "category": cat, "description": desc, "location": loc, "system_reference": ref, "target_date": day(tgt)}))
    ok(c.post(f"/api/v1/punch-items/{items['p2']['id']}/clear", headers=H("rohan.site"),
              json={"evidence_revision_id": wd, "comment": "Re-torqued; torque record attached to the walk-down copy."}))
    ok(c.post(f"/api/v1/punch-items/{items['p3']['id']}/clear", headers=H("rohan.site"),
              json={"evidence_revision_id": wd, "comment": "Tags fitted on all PR-1 lines."}))
    ok(c.post(f"/api/v1/punch-items/{items['p3']['id']}/verify", headers=H("arjun.qaqc"),
              json={"decision": "ACCEPT", "comment": "Checked on site."}))
    ok(c.post(f"/api/v1/subcontracts/{sc}/dossier/generate", headers=H("priya.coord")))
    asb = _registered(c, pid, "priya.coord", "HD-SC-101-01-ASB_As_Built_Index.txt", "HD-SC-101-01-ASB",
                      "As-built drawing index", sc)
    tp = _registered(c, pid, "priya.coord", "HD-SC-101-01-TP_Test_Pack_Register.txt", "HD-SC-101-01-TP",
                     "Test pack register", sc)
    _review_dossier(c, sc, asb, {"HD-01": "submit", "HD-08": "na", "HD-09": "na"})
    _review_dossier(c, sc, tp, {"PIP-H1": "accept", "HD-02": "accept"})


def seed_sc4(c, pid, mcid, deccan_id, enablers):
    """SC-101-04 (temporary site facilities): completed, defects period over, final account agreed; the balance
    of retention is with accounts. Paying it lets the final account (and the subcontract) close (ADR-0012)."""
    H = lambda u: {"X-User": u}   # noqa: E731
    day = lambda n: (date.today() + timedelta(days=n)).isoformat()  # noqa: E731
    sc = ok(c.post("/api/v1/subcontracts", headers={**H("anita.contracts"), "Idempotency-Key": "seed-sc-101-04"}, json={
        "project_id": pid, "main_contract_id": mcid, "subcontractor_id": deccan_id, "subcontract_number": "SC-101-04",
        "scope_summary": "Temporary site facilities: perimeter fencing, site office cabins, laydown yard",
        "discipline": "CIVIL", "currency": "INR", "contract_value": "6000000.00"}))
    sid = sc["id"]
    rows = ok(c.post(f"/api/v1/subcontracts/{sid}/flowdown-mappings/generate", headers=H("anita.contracts")))
    decide_rows(c, rows, {
        "8.7": ("COMMERCIAL_DEVIATION", "LDs at 0.5%/week capped at 5% (approved deviation).", "Subcontract LDs 0.5%/week, cap 5%."),
        "17.1": ("PROJECT_SPECIFIC", "Indemnity limited to subcontract scope.", "Special Condition SC-7."),
        "18.1": ("PROJECT_SPECIFIC", "Insurances sized to subcontract value.", "Special Condition SC-8."),
        "15.2": ("ADAPTED", "Termination for default with 7-day cure period.", "7-day cure notice."),
        "20.1": ("ADAPTED", "Arbitration flows down with joinder.", "Arbitration, seat New Delhi, joinder."),
    })
    for target, who in (("TECHNICAL_REVIEW", "anita.contracts"), ("COMMERCIAL_REVIEW", "anita.contracts"),
                        ("LEGAL_REVIEW", "anita.contracts"), ("APPROVAL_PENDING", "vikram.legal"),
                        ("APPROVED_FOR_EXECUTION", "meera.approver")):
        ok(c.post(f"/api/v1/subcontracts/{sid}/transitions", headers=H(who), json={"target": target}))
    signed = upload(c, "anita.contracts", pid, SAMPLES / "SC-101-04-Agreement_signed.txt", "SC-101-04-AGR", "0",
                    "SUBCONTRACT", title="Subcontract Agreement (signed)", subcontract_id=sid, source_party="EPC_CONTRACTOR")
    ok(c.post(f"/api/v1/revisions/{signed['revision_id']}/approve", headers=H("vikram.legal"), json={}))
    ok(c.post(f"/api/v1/subcontracts/{sid}/transitions", headers=H("anita.contracts"), json={"target": "EXECUTED"}))
    mobilise(c, pid, sid, "MOB-SC-101-04", enablers, complete=True)
    ok(c.post(f"/api/v1/subcontracts/{sid}/transitions", headers=H("anita.contracts"), json={"target": "ACTIVE"}))
    m0 = date.today().replace(day=1)
    for back in range(5, 1, -1):                                    # four months of work, ~64,000 man-hours
        mm = m0
        for _ in range(back):
            mm = (mm - timedelta(days=1)).replace(day=1)
        ok(c.put(f"/api/v1/subcontracts/{sid}/manhours", headers=H("rohan.site"),
                 json={"month": mm.isoformat()[:7], "hours": 16000, "source": "Gate attendance system"}))
    irr = _registered(c, pid, "arjun.qaqc", "IRR-SC-101-04_Inspection_Reports.txt", "IRR-SC-101-04",
                      "Inspection reports: fencing, cabin plinths, yard compaction", sid, party="EPC_CONTRACTOR")
    for n, (act, ref) in enumerate((("Fence post foundations and alignment", "1.01"),
                                    ("Cabin plinth concrete and levels", "2.01"),
                                    ("Laydown yard compaction test", "3.01"))):
        ir = ok(c.post(f"/api/v1/subcontracts/{sid}/inspection-requests", headers=H("rohan.site"), json={
            "itp_reference": f"ITP-CIV-004 step {n + 3}", "inspection_point": "WITNESS", "activity": act,
            "location": "Site facilities area", "boq_ref": ref, "requested_for": day(-140 + 10 * n)}))
        ok(c.post(f"/api/v1/inspection-requests/{ir['id']}/result", headers=H("arjun.qaqc"), json={
            "result": "ACCEPTED", "inspected_on": day(-140 + 10 * n), "report_revision_id": irr}))

    ok(c.put(f"/api/v1/subcontracts/{sid}/payment-terms", headers=H("kabir.commercial"), json={
        "retention_percent": "5", "advance_amount": "0", "gst_percent": "18", "tds_percent": "2",
        "payment_due_days": 30, "retention_release_on_completion_percent": "50", "defects_liability_months": 3,
        "source_reference": "SC-101-04 cl. 12 (Payment, Retention) and Schedule 2"}))

    def advise(key, **body):
        a = ok(c.post(f"/api/v1/subcontracts/{sid}/payment-advices",
                      headers={**H("kabir.commercial"), "Idempotency-Key": key}, json=body))
        ok(c.post(f"/api/v1/payment-advices/{a['id']}/decision", headers=H("kabir.commercial"), json={"action": "SUBMIT"}))
        return ok(c.post(f"/api/v1/payment-advices/{a['id']}/decision", headers=H("meera.approver"),
                         json={"action": "APPROVE", "comment": "Checked against MB, terms and certificate."}))

    def pay(a, file, ref):
        with open(SAMPLES / file, "rb") as fh:
            ok(c.post(f"/api/v1/payment-advices/{a['id']}/payments", headers=H("lata.accounts"),
                      files={"receipt": (file, fh.read(), "text/plain")},
                      data={"paid_on": day(0), "amount": a["net_payable"], "mode": "RTGS", "payment_reference": ref}))

    mb = _registered(c, pid, "kabir.commercial", "MB-SC-101-04-001_Measurement.txt", "MB-SC-101-04-001",
                     "Measurement sheet MB-SC-101-04-001 (final)", sid)
    m = ok(c.post(f"/api/v1/subcontracts/{sid}/measurements", headers=H("kabir.commercial"), json={
        "period_from": day(-150), "period_to": day(-110), "evidence_revision_id": mb, "lines": [
            {"boq_ref": "1.01", "description": "Perimeter chain-link fencing with posts", "unit": "m", "quantity": "1200", "rate": "1850.00"},
            {"boq_ref": "2.01", "description": "Site office cabins, supplied and installed", "unit": "nos", "quantity": "8", "rate": "285000.00"},
            {"boq_ref": "3.01", "description": "Laydown yard, graded and gravelled", "unit": "LS", "quantity": "1", "rate": "1500000.00"}]}))
    ok(c.post(f"/api/v1/measurements/{m['id']}/verify", headers=H("rohan.site"),
              json={"decision": "VERIFY", "comment": "Final joint measurement."}))
    pa1 = advise("seed-sc4-pa-001", measurement_ids=[m["id"]], period_from=day(-150), period_to=day(-110))
    pay(pa1, "BANK-ADV-UTR004_Receipt.txt", "HDFCR52026080900771")

    wd = _registered(c, pid, "rohan.site", "WD-SC-101-04-001_Punch_Walkdown.txt", "WD-SC-101-04-001",
                     "Punch walk-down and close-out record", sid, party="EPC_CONTRACTOR")
    for cat, desc in (("A", "Fence gate G2 latch and padlock hasp missing"), ("B", "Cabin 4 door closer defective"),
                      ("C", "Touch-up painting of fence posts at the north boundary")):
        p = ok(c.post(f"/api/v1/subcontracts/{sid}/punch-items", headers=H("arjun.qaqc"), json={
            "category": cat, "description": desc, "location": "Site perimeter / office area", "target_date": day(0)}))
        ok(c.post(f"/api/v1/punch-items/{p['id']}/clear", headers=H("rohan.site"), json={"evidence_revision_id": wd}))
        ok(c.post(f"/api/v1/punch-items/{p['id']}/verify", headers=H("arjun.qaqc"), json={"decision": "ACCEPT"}))
    ok(c.post(f"/api/v1/subcontracts/{sid}/dossier/generate", headers=H("priya.coord")))
    hd = _registered(c, pid, "priya.coord", "HD-SC-101-04_Handover_Dossier.txt", "HD-SC-101-04",
                     "Handover dossier", sid)
    _review_dossier(c, sid, hd, {"*": "accept", "HD-08": "na", "HD-09": "na"})

    toc = _registered(c, pid, "anita.contracts", "TOC-SC-101-04_Completion_Certificate.txt", "TOC-SC-101-04",
                      "Completion certificate (signed)", sid, party="EPC_CONTRACTOR")
    comp = ok(c.post(f"/api/v1/subcontracts/{sid}/certificates", headers=H("anita.contracts"), json={
        "kind": "COMPLETION", "certificate_number": "TOC-SC-101-04", "effective_date": day(-105),
        "evidence_revision_id": toc}))
    ok(c.post(f"/api/v1/certificates/{comp['id']}/decide", headers=H("meera.approver"),
              json={"decision": "ISSUE", "comment": "Gate checks met; walk-down closed."}))
    pa2 = advise("seed-sc4-pa-002", retention_release_certificate_id=comp["id"])
    pay(pa2, "BANK-ADV-UTR005_Receipt.txt", "HDFCN52026090200812")
    fc = _registered(c, pid, "anita.contracts", "FC-SC-101-04_Final_Certificate.txt", "FC-SC-101-04",
                     "Final certificate (signed)", sid, party="EPC_CONTRACTOR")
    fin = ok(c.post(f"/api/v1/subcontracts/{sid}/certificates", headers=H("anita.contracts"), json={
        "kind": "FINAL", "certificate_number": "FC-SC-101-04", "effective_date": day(-5), "evidence_revision_id": fc}))
    ok(c.post(f"/api/v1/certificates/{fin['id']}/decide", headers=H("meera.approver"),
              json={"decision": "ISSUE", "comment": "Defects period expired; no defects outstanding."}))
    advise("seed-sc4-pa-003", retention_release_certificate_id=fin["id"])         # with accounts
    fa = ok(c.post(f"/api/v1/subcontracts/{sid}/final-account", headers=H("kabir.commercial")))
    ok(c.post(f"/api/v1/final-accounts/{fa['id']}/submit", headers=H("kabir.commercial")))
    acc = _registered(c, pid, "kabir.commercial", "FA-SC-101-04_Final_Account_Acceptance.txt", "FA-SC-101-04",
                      "Final account acceptance and no-claim certificate (signed)", sid)
    ok(c.post(f"/api/v1/final-accounts/{fa['id']}/agree", headers=H("meera.approver"), json={
        "decision": "AGREE", "acceptance_revision_id": acc, "comment": "Agreed with the subcontractor."}))
    return sc


def seed_performance(c, pid, sc1, sc3, sc4):
    """Scorecards (ADR-0013): SC-101-01 a month ago (reviewed) and today (awaiting review); SC-101-04 reviewed;
    SC-101-03 has too little data to be rated."""
    H = lambda u: {"X-User": u}   # noqa: E731
    day = lambda n: (date.today() + timedelta(days=n)).isoformat()  # noqa: E731
    gen = lambda sid, asof: ok(c.post(f"/api/v1/subcontracts/{sid}/scorecards", headers=H("priya.coord"),  # noqa: E731
                                      json={"period_end": asof}))
    old = gen(sc1, day(-30))
    ok(c.post(f"/api/v1/scorecards/{old['id']}/review", headers=H("meera.approver"), json={
        "recommendation": "CONDITIONAL",
        "commentary": "Too little recorded by this date to rate the subcontract: only the HSE dimension has enough "
                      "exposure. Kept as the baseline; review again at the next month end.",
        "context_notes": {"QUALITY": "Piping targets applied (radiography-heavy scope)."}}))
    gen(sc1, day(0))
    gen(sc3, day(0))
    s4 = gen(sc4, day(0))
    ok(c.post(f"/api/v1/scorecards/{s4['id']}/review", headers=H("meera.approver"), json={
        "recommendation": {"A": "PREFERRED", "B": "ACCEPTABLE"}.get(s4["rating"], "CONDITIONAL"),
        "commentary": "Temporary facilities delivered, inspected first time and handed over with a complete dossier. "
                      "Small scope: schedule and commercial dimensions have too few records to score, as shown.",
        "context_notes": {"HSE": "No recordable injuries over about 64,000 man-hours."}}))


def run(c):
    H = lambda u: {"X-User": u}   # noqa: E731
    # Registry ---------------------------------------------------------------
    shakti = ok(c.post("/api/v1/subcontractors", headers=H("ravi.registry"), json={
        "legal_name": "Shakti Piping Works Pvt Ltd", "registration_number": "U28100GJ2011PTC066123",
        "country_code": "IN", "disciplines": ["PIPING", "MECHANICAL"]}))
    deccan = ok(c.post("/api/v1/subcontractors", headers=H("ravi.registry"), json={
        "legal_name": "Deccan Civil Constructions Ltd", "registration_number": "U45200TG2009PLC064871",
        "country_code": "IN", "disciplines": ["CIVIL"]}))
    konkan = ok(c.post("/api/v1/subcontractors", headers=H("ravi.registry"), json={
        "legal_name": "Konkan Electricals LLP", "registration_number": "AAK-4471", "country_code": "IN",
        "disciplines": ["ELECTRICAL"]}))

    # Projects, memberships, main contracts ---------------------------------
    p101 = ok(c.post("/api/v1/projects", headers=H("priya.coord"), json={
        "project_code": "P-101", "name": "Green Hydrogen & Ammonia Plant - Phase 1 (demo)",
        "sector_code": "PROCESS", "location": "Kakinada, Andhra Pradesh"}))
    p202 = ok(c.post("/api/v1/projects", headers=H("priya.coord"), json={
        "project_code": "P-202", "name": "Solar BOP Package (demo)", "sector_code": "POWER",
        "location": "Bhadla, Rajasthan"}))
    for u, roles in P101_ROLES.items():
        ok(c.post(f"/api/v1/projects/{p101['id']}/members", headers=H("priya.coord"), json={"username": u, "roles": roles}))
    ok(c.post(f"/api/v1/projects/{p202['id']}/members", headers=H("priya.coord"),
              json={"username": "omar.solar", "roles": ["contracts_manager"]}))
    mc101 = ok(c.post(f"/api/v1/projects/{p101['id']}/main-contracts", headers=H("priya.coord"), json={
        "contract_reference": "EPC-101", "employer_name": "Demo Green Energy Ltd", "effective_date": "2026-06-01"}))
    ok(c.post(f"/api/v1/projects/{p202['id']}/main-contracts", headers=H("priya.coord"), json={
        "contract_reference": "EPC-202", "employer_name": "Demo Solar Parks Ltd", "effective_date": "2026-07-15"}))
    # One enterprise identity, two project relationships (REG-02)
    ok(c.post(f"/api/v1/projects/{p101['id']}/subcontractors", headers=H("priya.coord"),
              json={"subcontractor_id": shakti["id"], "package": "Unit 100 process piping"}))
    ok(c.post(f"/api/v1/projects/{p101['id']}/subcontractors", headers=H("priya.coord"),
              json={"subcontractor_id": deccan["id"], "package": "Pipe-rack foundations"}))
    ok(c.post(f"/api/v1/projects/{p202['id']}/subcontractors", headers=H("priya.coord"),
              json={"subcontractor_id": shakti["id"], "package": "Inverter-station mechanical works"}))
    ok(c.post(f"/api/v1/projects/{p101['id']}/subcontractors", headers=H("priya.coord"),
              json={"subcontractor_id": konkan["id"], "package": "Unit 100 electrical & instrumentation"}))

    # Main-contract documents -> governing revisions -------------------------
    pid, mcid = p101["id"], mc101["id"]
    gcc = upload(c, "anita.contracts", pid, SAMPLES / "EPC-101-GCC_revA.docx", "EPC-101-GCC", "A", "GCC",
                 title="General Conditions of Contract", main_contract_id=mcid)
    pc = upload(c, "anita.contracts", pid, SAMPLES / "EPC-101-PC_rev0.txt", "EPC-101-PC", "0", "SPECIAL_CONDITIONS",
                title="Particular Conditions of Contract", main_contract_id=mcid)
    for d in (gcc, pc):
        ok(c.post(f"/api/v1/revisions/{d['revision_id']}/approve", headers=H("vikram.legal"), json={}))

    # Subcontract SC-101-01 (piping): full vertical slice --------------------
    sc1 = ok(c.post("/api/v1/subcontracts", headers={**H("anita.contracts"), "Idempotency-Key": "seed-sc-101-01"}, json={
        "project_id": pid, "main_contract_id": mcid, "subcontractor_id": shakti["id"],
        "subcontract_number": "SC-101-01", "scope_summary": "Fabrication, erection and testing of Unit 100 process piping",
        "discipline": "PIPING", "currency": "INR", "contract_value": "125000000.00"}))
    boq = upload(c, "anita.contracts", pid, SAMPLES / "SC-101-01-BOQ_rev0.xlsx", "SC-101-01-BOQ", "0", "BOQ",
                 title="Bill of Quantities - Piping", subcontract_id=sc1["id"], source_party="EPC_CONTRACTOR")
    ok(c.post(f"/api/v1/revisions/{boq['revision_id']}/approve", headers=H("vikram.legal"), json={}))
    rows = ok(c.post(f"/api/v1/subcontracts/{sc1['id']}/flowdown-mappings/generate", headers=H("anita.contracts")))
    overrides = {
        "8.7": ("COMMERCIAL_DEVIATION", "LDs flowed down at 0.5%/week capped at 7.5% of subcontract value (approved deviation).",
                "Subcontract LDs 0.5% per week, cap 7.5% of Subcontract Price, mapped to piping mechanical-completion milestone."),
        "15.2": ("ADAPTED", "Termination for default flows down with subcontract cure period of 7 days.",
                 "Contractor may terminate after 7-day cure notice for abandonment or persistent default."),
        "20.1": ("ADAPTED", "Arbitration flows down; joinder with main-contract disputes permitted.",
                 "Arbitration under the 1996 Act, seat New Delhi, with joinder provision."),
        "17.1": ("PROJECT_SPECIFIC", "Indemnity limited to subcontract scope; liability cap 100% of subcontract value.",
                 "Special Condition SC-7: indemnity and cap."),
        "18.1": ("PROJECT_SPECIFIC", "CAR and third-party insurance sized to subcontract value.",
                 "Special Condition SC-8: insurances and certificates within 14 days of Commencement Date."),
    }
    decide_rows(c, rows, overrides)
    for target, who in (("TECHNICAL_REVIEW", "anita.contracts"), ("COMMERCIAL_REVIEW", "anita.contracts"),
                        ("LEGAL_REVIEW", "anita.contracts"), ("APPROVAL_PENDING", "vikram.legal"),
                        ("APPROVED_FOR_EXECUTION", "meera.approver")):
        ok(c.post(f"/api/v1/subcontracts/{sc1['id']}/transitions", headers=H(who), json={"target": target}))
    signed = upload(c, "anita.contracts", pid, SAMPLES / "SC-101-01-Agreement_signed.docx", "SC-101-01-AGR", "0",
                    "SUBCONTRACT", title="Subcontract Agreement (signed)", subcontract_id=sc1["id"],
                    source_party="EPC_CONTRACTOR")
    ok(c.post(f"/api/v1/revisions/{signed['revision_id']}/approve", headers=H("vikram.legal"), json={}))
    ok(c.post(f"/api/v1/subcontracts/{sc1['id']}/transitions", headers=H("anita.contracts"), json={"target": "EXECUTED"}))
    enablers = seed_enablers(c, pid, sc1["id"])
    mobilise(c, pid, sc1["id"], "MOB-SC-101-01", enablers, complete=True)
    ok(c.post(f"/api/v1/subcontracts/{sc1['id']}/transitions", headers=H("anita.contracts"), json={"target": "ACTIVE"}))
    obligations = ok(c.get(f"/api/v1/subcontracts/{sc1['id']}/obligations", headers=H("anita.contracts")))
    by_type = {}
    for o in obligations:
        by_type.setdefault(o["type"], o)
    # A delay event 20 days ago starts the notice clock -> overdue on the dashboard
    if "NOTICE" in by_type:
        ok(c.post(f"/api/v1/obligations/{by_type['NOTICE']['id']}/trigger", headers=H("anita.contracts"),
                  json={"occurred_on": (date.today() - timedelta(days=20)).isoformat(),
                        "note": "Work front PR-3 not released (see LTR-SC-0042)"}))
    # Evidence closure: hydrotest report accepted; HSE plan awaiting review
    ht = upload(c, "arjun.qaqc", pid, SAMPLES / "QA-HT-0007_Hydrotest_Report.pdf", "QA-HT-0007", "0", "TEST_REPORT",
                title="Hydrostatic test report TP-0007", subcontract_id=sc1["id"], source_party="SUBCONTRACTOR")
    if "TESTING" in by_type:
        ev = ok(c.post(f"/api/v1/obligations/{by_type['TESTING']['id']}/evidence", headers=H("arjun.qaqc"),
                       json={"document_revision_id": ht["revision_id"], "note": "Test pack TP-0007"}))
        ok(c.post(f"/api/v1/evidence/{ev['id']}/review", headers=H("anita.contracts"),
                  json={"decision": "ACCEPT", "comment": "Test pressure 1.5x design, calibrated gauges, witnessed."}))
    hse = upload(c, "sana.hse", pid, SAMPLES / "HSE-PLAN-SC-101-01_rev0.txt", "HSE-PLAN-SC-101-01", "0", "HSE_PLAN",
                 title="Site-specific HSE plan", subcontract_id=sc1["id"], source_party="SUBCONTRACTOR")
    if "HSE" in by_type:
        ok(c.post(f"/api/v1/obligations/{by_type['HSE']['id']}/evidence", headers=H("sana.hse"),
                  json={"document_revision_id": hse["revision_id"], "note": "HSE plan rev 0 submitted"}))
    ltr = upload(c, "anita.contracts", pid, SAMPLES / "LTR-SC-0042_Correspondence.txt", "LTR-SC-0042", "0", "CORRESPONDENCE",
           title="Letter: delayed work front PR-3", subcontract_id=sc1["id"], source_party="SUBCONTRACTOR")
    ok(c.post(f"/api/v1/subcontracts/{sc1['id']}/obligations", headers=H("anita.contracts"), json={
        "statement": "Internal review of monthly payment application within 5 days of receipt",
        "internal_control_origin": "Commercial procedure CP-04 (internal target, not a contractual deadline)"}))
    am = ok(c.post(f"/api/v1/subcontracts/{sc1['id']}/amendments", headers=H("anita.contracts"), json={
        "field": "contract_value", "new_value": "126850000.00", "reason": "Amendment 1: added supports scope (VO-001)"}))
    ok(c.post(f"/api/v1/amendments/{am['id']}/approve", headers=H("meera.approver")))
    seed_variations(c, pid, sc1["id"], ltr["revision_id"], enablers)
    sc3 = seed_sc3(c, pid, mcid, konkan["id"], enablers)
    seed_payments(c, pid, sc1["id"])
    seed_assurance(c, pid, sc1["id"], sc3["id"])
    seed_closeout_sc1(c, pid, sc1["id"])
    sc4 = seed_sc4(c, pid, mcid, deccan["id"], enablers)
    seed_performance(c, pid, sc1["id"], sc3["id"], sc4["id"])

    # Subcontract SC-101-02 (civil): stuck at the release gate --------------
    sc2 = ok(c.post("/api/v1/subcontracts", headers=H("anita.contracts"), json={
        "project_id": pid, "main_contract_id": mcid, "subcontractor_id": deccan["id"],
        "subcontract_number": "SC-101-02", "scope_summary": "Pipe-rack foundations and civil works",
        "discipline": "CIVIL", "contract_value": "48000000.00"}))
    rows2 = ok(c.post(f"/api/v1/subcontracts/{sc2['id']}/flowdown-mappings/generate", headers=H("anita.contracts")))
    for m in rows2:
        if m["risk_level"] != "HIGH" and m["proposed_disposition"] != "UNRESOLVED":
            ok(c.post(f"/api/v1/flowdown-mappings/{m['id']}/decision", headers=H("vikram.legal"),
                      json={"disposition": m["proposed_disposition"], "rationale": "Proposal accepted."}))
    for target in ("TECHNICAL_REVIEW", "COMMERCIAL_REVIEW", "LEGAL_REVIEW", "APPROVAL_PENDING"):
        ok(c.post(f"/api/v1/subcontracts/{sc2['id']}/transitions", headers=H("anita.contracts"), json={"target": target}))
    return {"project_id": pid, "main_contract_id": mcid, "sc1": sc1["id"], "sc2": sc2["id"], "sc3": sc3["id"],
            "sc4": sc4["id"], "enablers": enablers, "p202": p202["id"],
            "shakti": shakti["id"]}


def seed_assurance(c, pid, sc, sc3):
    """Quality and HSE registers (ADR-0011)."""
    H = lambda u: {"X-User": u}   # noqa: E731
    day = lambda n: (date.today() + timedelta(days=n)).isoformat()  # noqa: E731
    post = lambda who, url, body, code=None: ok(c.post(f"/api/v1{url}", headers=H(who), json=body))  # noqa: E731

    def doc(who, file, number, title, sub=sc, cls=None):
        kw = {"subcontract_id": sub} if sub else {}
        rid = upload(c, who, pid, SAMPLES / file, number, "0", "CORRESPONDENCE", title=title,
                     source_party="EPC_CONTRACTOR", **kw)["revision_id"]
        ok(c.post(f"/api/v1/revisions/{rid}/approve", headers=H("vikram.legal"), json={}))   # registered record
        return rid

    # Inspections and NCRs on SC-101-01
    ir1 = post("rohan.site", f"/subcontracts/{sc}/inspection-requests", {
        "itp_reference": "ITP-PIP-001 step 12", "inspection_point": "HOLD", "activity": "Hydrotest of test pack TP-0003",
        "location": "Line 6-P-1201", "boq_ref": "5.02", "requested_for": day(-12)})
    post("arjun.qaqc", f"/inspection-requests/{ir1['id']}/result", {"result": "ACCEPTED", "inspected_on": day(-12),
         "report_revision_id": doc("arjun.qaqc", "IRR-SC-101-01-001_Hydrotest_TP-0003.txt", "IRR-SC-101-01-001", "Inspection report: hydrotest TP-0003")})
    ir2 = post("rohan.site", f"/subcontracts/{sc}/inspection-requests", {
        "itp_reference": "ITP-PIP-001 step 8", "inspection_point": "WITNESS", "activity": "Radiography of butt welds, line 6-P-1203",
        "location": "Rack PR-2", "boq_ref": "2.01", "requested_for": day(-9)})
    rt = doc("arjun.qaqc", "IRR-SC-101-01-002_RT_Report_PR2.txt", "IRR-SC-101-01-002", "Radiography report: line 6-P-1203")
    post("arjun.qaqc", f"/inspection-requests/{ir2['id']}/result", {"result": "REJECTED", "inspected_on": day(-8),
         "report_revision_id": rt, "comment": "Repair rate 7.8% exceeds the 5% limit of PS-301 cl. 9.4"})
    n1 = post("arjun.qaqc", f"/subcontracts/{sc}/ncrs", {
        "title": "Weld repair rate above specification limit, line 6-P-1203", "severity": "MAJOR", "source_ir_id": ir2["id"],
        "description": "14 of 180 joints rejected on radiography (7.8%) against the 5% limit; porosity and lack of fusion.",
        "requirement_reference": "Piping specification PS-301 cl. 9.4", "evidence_revision_id": rt, "raised_on": day(-8)})
    post("rohan.site", f"/ncrs/{n1['id']}/disposition", {"disposition": "REPAIR", "cost_responsibility": "SUBCONTRACTOR",
         "root_cause": "Two welders working outside qualified parameters; preheat not checked on night shift.",
         "note": "Repair to WPS-R-02, re-radiograph 100% of the line, retrain welders."})
    post("arjun.qaqc", f"/ncrs/{n1['id']}/disposition-decision", {"decision": "APPROVE", "comment": "Repair accepted"})
    a1 = post("arjun.qaqc", "/corrective-actions", {"source_type": "NCR", "source_id": n1["id"], "owner_party": "SUBCONTRACTOR",
         "description": "Repair the 14 rejected joints, re-radiograph line 6-P-1203 and requalify welders W-17 and W-22",
         "due_date": day(3)})
    post("rohan.site", f"/corrective-actions/{a1['id']}/done", {"evidence_revision_id": doc(
        "rohan.site", "WRR-SC-101-01-014_Weld_Repair_Record.txt", "WRR-SC-101-01-014", "Weld repair record, line 6-P-1203"),
        "comment": "Repairs re-radiographed; all accepted"})
    post("rohan.site", f"/subcontracts/{sc}/inspection-requests", {
        "itp_reference": "ITP-PIP-001 step 8", "inspection_point": "WITNESS", "activity": "Re-radiography after repair, line 6-P-1203",
        "location": "Rack PR-2", "requested_for": day(1), "previous_ir_id": ir2["id"]})
    n2 = post("arjun.qaqc", f"/subcontracts/{sc}/ncrs", {
        "title": "Pipe supports painted before dimensional inspection", "severity": "MINOR", "boq_ref": "3.01",
        "description": "36 supports on PR-1 painted before the dimensional check required by the ITP.",
        "requirement_reference": "ITP-PIP-001 step 5", "raised_on": day(-24)})
    post("rohan.site", f"/ncrs/{n2['id']}/disposition", {"disposition": "REWORK", "cost_responsibility": "SUBCONTRACTOR",
         "root_cause": "ITP step 5 not shown on the painting crew's work pack."})
    post("arjun.qaqc", f"/ncrs/{n2['id']}/disposition-decision", {"decision": "APPROVE"})
    a2 = post("arjun.qaqc", "/corrective-actions", {"source_type": "NCR", "source_id": n2["id"], "owner_party": "SUBCONTRACTOR",
         "description": "Strip paint, inspect, repaint; add a hold point before painting to the work packs", "due_date": day(-14)})
    closure = doc("rohan.site", "NCR-002-CLOSURE_Supports_Inspection.txt", "NCR-SC-101-01-002-CL", "NCR-002 closure record")
    post("rohan.site", f"/corrective-actions/{a2['id']}/done", {"evidence_revision_id": closure})
    post("arjun.qaqc", f"/corrective-actions/{a2['id']}/verify", {"decision": "ACCEPT"})
    post("arjun.qaqc", f"/ncrs/{n2['id']}/close", {"closure_revision_id": closure})

    # HSE register
    tbt = doc("rohan.site", "TBT-SC-101-01-031_Toolbox_Talk.txt", "TBT-SC-101-01-031", "Toolbox talk: tool lanyards")
    e1 = post("rohan.site", f"/projects/{pid}/hse-events", {"event_type": "NEAR_MISS", "occurred_on": day(-25),
         "occurred_time": "10:40", "location": "Rack PR-2, level +9 m", "subcontract_id": sc,
         "description": "Spanner dropped from the rack landed 2 m from a worker; area was not barricaded below.",
         "immediate_action": "Work stopped, area below barricaded, toolbox talk held."})
    a3 = post("sana.hse", "/corrective-actions", {"source_type": "HSE", "source_id": e1["id"], "owner_party": "SUBCONTRACTOR",
         "description": "Tool lanyards mandatory at height; drop-zone barricading in the permit checklist", "due_date": day(-18)})
    post("rohan.site", f"/corrective-actions/{a3['id']}/done", {"evidence_revision_id": tbt})
    post("sana.hse", f"/corrective-actions/{a3['id']}/verify", {"decision": "ACCEPT"})
    post("sana.hse", f"/hse-events/{e1['id']}/close", {})
    e2 = post("rohan.site", f"/projects/{pid}/hse-events", {"event_type": "INCIDENT", "severity": "FIRST_AID",
         "occurred_on": day(-18), "occurred_time": "15:05", "location": "Spool yard LD-2", "subcontract_id": sc,
         "persons_affected": 1, "description": "Minor cut to hand while handling a bevelled pipe end without cut-resistant gloves.",
         "immediate_action": "First aid at site clinic; gloves issued."})
    post("sana.hse", f"/hse-events/{e2['id']}/close", {})
    e3 = post("rohan.site", f"/projects/{pid}/hse-events", {"event_type": "INCIDENT", "severity": "FIRST_AID",
         "occurred_on": day(-6), "occurred_time": "11:20", "location": "Fabrication yard bay 2", "subcontract_id": sc,
         "persons_affected": 1, "description": "Grinding spark entered a worker's eye; treated at the site clinic and referred to hospital.",
         "immediate_action": "Grinding stopped at bay 2; eye wash; worker taken to hospital."})
    post("sana.hse", f"/hse-events/{e3['id']}/reclassify", {"event_type": "INCIDENT", "severity": "MEDICAL_TREATMENT",
         "reason": "Hospital removed the particle and prescribed treatment: beyond first aid, so recordable."})
    post("sana.hse", f"/hse-events/{e3['id']}/investigation", {
        "root_cause": "Face shields were not specified in the job hazard analysis for grinding; no screen at the station.",
        "findings": "Safety glasses alone are insufficient for grinding; three other stations have the same gap.",
        "investigation_revision_id": doc("sana.hse", "HSE-INV-003_Investigation_Report.txt", "HSE-INV-003", "Investigation report HSE-003")})
    post("sana.hse", "/corrective-actions", {"source_type": "HSE", "source_id": e3["id"], "owner_party": "SUBCONTRACTOR",
         "description": "Face shields and spark screens at all grinding stations; revise the grinding JHA", "due_date": day(5)})
    e4 = post("anita.contracts", f"/projects/{pid}/hse-events", {"event_type": "UNSAFE_CONDITION", "occurred_on": day(-1),
         "location": "Cable trench near substation SS-1", "description": "Open cable trench about 1.2 m deep without barricade or lighting.",
         "immediate_action": "Reported to the construction manager."})
    post("sana.hse", "/corrective-actions", {"source_type": "HSE", "source_id": e4["id"], "owner_party": "EPC",
         "owner_username": "rohan.site", "description": "Barricade and light the SS-1 cable trench; daily check until backfilled",
         "due_date": day(1)})
    for months_back, hours in ((2, 38000), (1, 52000), (0, 41000)):
        first = date.today().replace(day=1)
        m = first
        for _ in range(months_back):
            m = (m - timedelta(days=1)).replace(day=1)
        ok(c.put(f"/api/v1/subcontracts/{sc}/manhours", headers=H("rohan.site"),
                 json={"month": m.isoformat()[:7], "hours": hours, "source": "Gate attendance system"}))
    ok(c.put(f"/api/v1/subcontracts/{sc3}/manhours", headers=H("rohan.site"),
             json={"month": date.today().isoformat()[:7], "hours": 6000, "source": "Gate attendance system"}))


def seed_payments(c, pid, sc):
    """Payment terms, measurements and three advices (ADR-0010): PA-001 advance paid, PA-002 RA bill 1 paid,
    PA-003 RA bill 2 + VAR-001 - debit note approved and with accounts; MB-003 awaiting verification."""
    H = lambda u: {"X-User": u}   # noqa: E731
    day = lambda n: (date.today() + timedelta(days=n)).isoformat()  # noqa: E731
    ok(c.put(f"/api/v1/subcontracts/{sc}/payment-terms", headers=H("kabir.commercial"), json={
        "retention_percent": "5", "retention_cap_percent": "5", "advance_amount": "12500000.00",
        "advance_recovery_percent": "10", "gst_percent": "18", "tds_percent": "2", "payment_due_days": 30,
        "source_reference": "SC-101-01 cl. 14 (Payment) and Schedule 3"}))

    def doc(file, number, title, doc_type="CORRESPONDENCE"):
        r = upload(c, "kabir.commercial", pid, SAMPLES / file, number, "0", doc_type, title=title, subcontract_id=sc,
                   source_party="SUBCONTRACTOR")
        return r["revision_id"]

    def measure(file, number, period, lines, verify=True):
        rev = doc(file, number, f"Measurement sheet {number}")
        m = ok(c.post(f"/api/v1/subcontracts/{sc}/measurements", headers=H("kabir.commercial"), json={
            "period_from": period[0], "period_to": period[1], "evidence_revision_id": rev, "lines": [
                {"boq_ref": b, "description": d, "unit": u, "quantity": qy, "rate": r} for b, d, u, qy, r in lines]}))
        if verify:
            ok(c.post(f"/api/v1/measurements/{m['id']}/verify", headers=H("rohan.site"),
                      json={"decision": "VERIFY", "comment": "Checked against site records and test-pack register."}))
        return m

    def advise(key, **body):
        a = ok(c.post(f"/api/v1/subcontracts/{sc}/payment-advices",
                      headers={**H("kabir.commercial"), "Idempotency-Key": key}, json=body))
        ok(c.post(f"/api/v1/payment-advices/{a['id']}/decision", headers=H("kabir.commercial"), json={"action": "SUBMIT"}))
        ok(c.post(f"/api/v1/payment-advices/{a['id']}/decision", headers=H("meera.approver"),
                  json={"action": "APPROVE", "comment": "Checked against MB and terms."}))
        return a

    def pay(a, file, ref, mode, paid_on):
        with open(SAMPLES / file, "rb") as fh:
            ok(c.post(f"/api/v1/payment-advices/{a['id']}/payments", headers=H("lata.accounts"),
                      files={"receipt": (file, fh.read(), "text/plain")},
                      data={"paid_on": paid_on, "amount": a["net_payable"], "mode": mode, "payment_reference": ref}))

    pa1 = advise("seed-pa-001", advance_amount="12500000.00", period_from=day(-62), period_to=day(-62))
    pay(pa1, "BANK-ADV-UTR001_Receipt.txt", "HDFCN52026091100123", "NEFT", day(0))
    m1 = measure("MB-SC-101-01-001_Measurement.txt", "MB-SC-101-01-001", (day(-60), day(-31)), [
        ("2.01", "Spool fabrication, carbon steel", "dia-inch", "4200", "950.00"),
        ("3.01", "Pipe erection, rack PR-1/PR-2", "m", "2800", "640.50")])
    pa2 = advise("seed-pa-002", measurement_ids=[m1["id"]], period_from=day(-60), period_to=day(-31))
    pay(pa2, "BANK-ADV-UTR002_Receipt.txt", "HDFCR52026101800456", "RTGS", day(0))
    m2 = measure("MB-SC-101-01-002_Measurement.txt", "MB-SC-101-01-002", (day(-30), day(-1)), [
        ("2.01", "Spool fabrication, carbon steel", "dia-inch", "5100", "950.00"),
        ("3.01", "Pipe erection, rack PR-1/PR-2/PR-3", "m", "3600", "640.50"),
        ("5.02", "Hydrotest of test packs", "pack", "12", "18500.00")])
    var1 = next(v for v in ok(c.get(f"/api/v1/projects/{pid}/variations", headers=H("kabir.commercial")))["variations"]
                if v["number"] == "VAR-001")
    dn = doc("DN-SC-101-01-007_Debit_Note.txt", "DN-SC-101-01-007", "Debit note: scaffolding at PR-3")
    advise("seed-pa-003", measurement_ids=[m2["id"]], variation_ids=[var1["id"]], period_from=day(-30), period_to=day(-1),
           deductions=[{"kind": "DEBIT_NOTE", "description": "Scaffolding provided by EPC at PR-3 (DN-007)",
                        "amount": "85000.00", "evidence_revision_id": dn}])
    measure("MB-SC-101-01-003_Measurement.txt", "MB-SC-101-01-003", (day(-1), day(0)), [
        ("3.01", "Pipe erection, rack PR-3", "m", "1450", "640.50")], verify=False)


def seed_variations(c, pid, sc, ltr_rev, enablers):
    """Three variations at different stages (ADR-0008). Dates are relative to today so the notice clocks live."""
    H = lambda u: {"X-User": u}   # noqa: E731
    day = lambda n: (date.today() - timedelta(days=n)).isoformat()  # noqa: E731
    V = lambda vid, who, path, **kw: ok(c.post(f"/api/v1/variations/{vid}/{path}", headers=H(who), **kw))  # noqa: E731
    to = lambda vid, who, target: V(vid, who, "transitions", json={"target": target})  # noqa: E731

    # VAR-001: design change, notice on time, valued, approved and incorporated (Amendment 2)
    ev1 = ok(c.post(f"/api/v1/projects/{pid}/events", headers=H("arjun.qaqc"), json={
        "event_type": "DESIGN_CHANGE", "occurred_on": day(40), "location": "Pipe rack PR-2", "subcontract_id": sc,
        "description": "IFC revision C of the PR-2 pipe-rack drawings adds 42 type-B pipe supports."}))
    v1 = ok(c.post(f"/api/v1/subcontracts/{sc}/variations", headers={**H("anita.contracts"), "Idempotency-Key": "seed-var-001"},
                   json={"title": "Additional pipe supports on rack PR-2", "origin_event_id": ev1["id"],
                         "category": "DESIGN_CHANGE", "instruction_reference": "IFC rev C, DWG PR2-ST-004",
                         "description": "42 type-B supports added by IFC revision C; not in the tender drawings.",
                         "claimed_amount": "720000.00", "claimed_days": 6}))
    ntc = upload(c, "anita.contracts", pid, SAMPLES / "NTC-SC-0051_Variation_Notice.txt", "NTC-SC-0051", "0",
                 "CORRESPONDENCE", title="Notice of variation: PR-2 supports", subcontract_id=sc,
                 source_party="SUBCONTRACTOR")
    ok(c.post(f"/api/v1/revisions/{ntc['revision_id']}/approve", headers=H("vikram.legal"), json={}))
    to(v1["id"], "anita.contracts", "CLASSIFIED")
    ok(c.patch(f"/api/v1/variations/{v1['id']}", headers=H("anita.contracts"),
               json={"notice_given_on": day(34), "notice_revision_id": ntc["revision_id"]}))
    for t in ("NOTICE_REVIEW", "ENTITLEMENT_ASSESSMENT"):
        to(v1["id"], "anita.contracts", t)
    V(v1["id"], "anita.contracts", "entitlement", json={
        "status": "ENTITLED", "clause_references": ["13.1"],
        "basis": "Change to the issued-for-construction drawings is a variation instructed by the Contractor."})
    to(v1["id"], "anita.contracts", "COST_AND_TIME_ASSESSMENT")
    c.put(f"/api/v1/variations/{v1['id']}/valuation", headers=H("anita.contracts"), json={"assessed_days": 4, "items": [
        {"description": "Fabricate and erect type-B pipe supports", "cost_type": "SUBCONTRACT",
         "pricing_basis": "CONTRACT_RATE", "quantity": "42", "unit": "nos", "rate": "14250.50", "rate_reference": "BOQ 3.12"},
        {"description": "Scaffolding at height for support erection", "cost_type": "PRELIMINARIES",
         "pricing_basis": "QUOTATION", "quantity": "1", "unit": "LS", "rate": "55000.00",
         "rate_reference": "Quotation Q-778"}]}).raise_for_status()
    to(v1["id"], "anita.contracts", "COMMERCIAL_REVIEW")
    V(v1["id"], "kabir.commercial", "recommend", json={
        "amount": "640000.00", "days": 4, "comment": "Scaffolding quotation above market; reduced to the schedule-of-rates level."})
    V(v1["id"], "meera.approver", "decision", json={"decision": "APPROVE", "reason": "As recommended."})
    V(v1["id"], "anita.contracts", "incorporate")

    # VAR-002: standing time at PR-3, notice given LATE -> held at notice review for legal
    ev2 = ok(c.post(f"/api/v1/projects/{pid}/events", headers=H("anita.contracts"), json={
        "event_type": "ACCESS_DELAY", "occurred_on": day(45), "location": "Pipe rack PR-3", "subcontract_id": sc,
        "source_revision_id": ltr_rev, "enabler_id": enablers["EN-004"],
        "description": "Work front PR-3 not released on the planned date; civil foundations incomplete."}))
    v2 = ok(c.post(f"/api/v1/subcontracts/{sc}/variations", headers=H("anita.contracts"), json={
        "title": "Standing time - work front PR-3 not released", "origin_event_id": ev2["id"],
        "initiated_by": "SUBCONTRACTOR", "category": "ACCESS_DELAY",
        "description": "Subcontractor claims crew and equipment standing time while PR-3 was unavailable.",
        "claimed_amount": "1240000.00", "claimed_days": 12}))
    to(v2["id"], "anita.contracts", "CLASSIFIED")
    ok(c.patch(f"/api/v1/variations/{v2['id']}", headers=H("anita.contracts"),
               json={"notice_given_on": day(14), "notice_revision_id": ltr_rev}))
    to(v2["id"], "anita.contracts", "NOTICE_REVIEW")

    # VAR-003: EPC-instructed omission; notice not applicable (legal), priced, awaiting commercial recommendation
    v3 = ok(c.post(f"/api/v1/subcontracts/{sc}/variations", headers=H("anita.contracts"), json={
        "title": "Omit insulation on line 6-P-1104", "category": "SCOPE_OMISSION", "event_date": day(10),
        "instruction_reference": "Site instruction SI-017",
        "description": "Process change: line 6-P-1104 no longer needs hot insulation; scope omitted by SI-017."}))
    to(v3["id"], "anita.contracts", "CLASSIFIED")
    to(v3["id"], "anita.contracts", "NOTICE_REVIEW")
    V(v3["id"], "vikram.legal", "notice-risk", json={
        "decision": "NOTICE_NOT_REQUIRED", "reason": "EPC-instructed omission; no subcontractor claim notice applies."})
    to(v3["id"], "anita.contracts", "ENTITLEMENT_ASSESSMENT")
    V(v3["id"], "anita.contracts", "entitlement", json={
        "status": "ENTITLED", "clause_references": ["13.1"],
        "basis": "The Contractor may omit work by instruction; valued at contract rates."})
    to(v3["id"], "anita.contracts", "COST_AND_TIME_ASSESSMENT")
    c.put(f"/api/v1/variations/{v3['id']}/valuation", headers=H("anita.contracts"), json={"items": [
        {"description": "Hot insulation, 6-inch line, omitted", "cost_type": "SUBCONTRACT", "pricing_basis": "CONTRACT_RATE",
         "quantity": "-180", "unit": "m", "rate": "1850.00", "rate_reference": "BOQ 7.04"}]}).raise_for_status()
    to(v3["id"], "anita.contracts", "COMMERCIAL_REVIEW")


def main():
    from fastapi.testclient import TestClient

    from app import auth, config, db as dbmod
    from app.main import create_app
    if config.is_sqlite() and config.DATA_DIR.exists():
        shutil.rmtree(config.DATA_DIR)
    app = create_app(config.DATABASE_URL)
    dbmod.reset_database()
    shutil.rmtree(config.OBJECT_STORE_DIR, ignore_errors=True)
    config.OBJECT_STORE_DIR.mkdir(parents=True, exist_ok=True)
    with dbmod.SessionLocal() as db:
        create_users(db)                       # passwords are set after loading (see below)
    config.ALLOW_DEV_AUTH = True               # in-process only: the loader drives the API as each user
    ids = run(TestClient(app))
    config.ALLOW_DEV_AUTH = False
    temp = auth.temporary_password()
    with dbmod.SessionLocal() as db:
        create_users(db, temp)
    creds = config.DATA_DIR / "INITIAL_CREDENTIALS.txt"
    creds.write_text("Subcontract OS demo - temporary credentials (change at first sign-in)\n"
                     f"Password for every demo user: {temp}\n\nUsers:\n" +
                     "".join(f"  {u[0]:<18} {u[1]}\n" for u in USERS), encoding="utf-8")
    db_kind = "SQLite" if config.is_sqlite() else "PostgreSQL"
    print(f"Demo loaded into {db_kind}: {ids}")
    print(f"\nTemporary password for ALL demo users: {temp}")
    print(f"Saved to {creds}. Each user must change it at first sign-in.")


if __name__ == "__main__":
    main()
