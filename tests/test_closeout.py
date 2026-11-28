"""Closeout: punch list, handover dossier, certificates, retention release and final account (ADR-0012)."""
from datetime import date, timedelta
from decimal import Decimal

from tests.conftest import H

ANITA, MEERA, KABIR, ROHAN, ARJUN, PRIYA, LATA = ("anita.contracts", "meera.approver", "kabir.commercial",
                                                  "rohan.site", "arjun.qaqc", "priya.coord", "lata.accounts")
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def call(client, method, who, url, **kw):
    return getattr(client, method)(f"/api/v1{url}", headers=H(who), **kw)


def ok(r, code=200):
    assert r.status_code == code, r.text
    return r.json()


def code(r):
    return r.json()["error"]["code"]


def view(client, sid, who=ANITA):
    return ok(call(client, "get", who, f"/subcontracts/{sid}/closeout"))


def rev(client, world, number):
    docs = ok(call(client, "get", ANITA, f"/projects/{world['project_id']}/documents"))
    return next(d for d in docs if d["document_number"] == number)["revisions"][0]["id"]


def punch(client, sid, cat="A", who=ARJUN):
    return ok(call(client, "post", who, f"/subcontracts/{sid}/punch-items",
                   json={"category": cat, "description": "Test punch item", "location": "PR-3"}), 201)


# ---------------------------------------------------------------- CLO-01 punch list
def test_CLO01_punch_item_closes_only_on_independent_verification(client, world):
    sid = world["sc1"]
    wd = rev(client, world, "WD-SC-101-01-001")
    p = punch(client, sid)
    assert code(call(client, "post", ROHAN, f"/punch-items/{p['id']}/verify", json={"decision": "ACCEPT"})) == "NOT_CLEARED"
    assert call(client, "post", ROHAN, f"/punch-items/{p['id']}/clear", json={"evidence_revision_id": "nope"}
                ).status_code == 422                                                      # evidence required
    ok(call(client, "post", ROHAN, f"/punch-items/{p['id']}/clear", json={"evidence_revision_id": wd}))
    # rohan (construction manager) may verify punch items in general, but not one he cleared himself
    assert code(call(client, "post", ROHAN, f"/punch-items/{p['id']}/verify", json={"decision": "ACCEPT"})) == \
        "SEGREGATION_OF_DUTIES"
    r = ok(call(client, "post", ARJUN, f"/punch-items/{p['id']}/verify", json={"decision": "REJECT",
                                                                              "comment": "Support still missing"}))
    assert r["status"] == "OPEN" and r["cleared_by"] is None                             # back to the subcontractor
    assert call(client, "post", ARJUN, f"/punch-items/{p['id']}/void", json={"reason": "short"}).status_code == 422
    v = ok(call(client, "post", ARJUN, f"/punch-items/{p['id']}/void",
                json={"reason": "Raised in error: support belongs to the civil package"}))
    assert v["status"] == "VOID"
    assert any(x["number"] == p["number"] for x in view(client, sid)["punch"]["items"])  # never deleted
    assert call(client, "post", "dev.audit", f"/subcontracts/{sid}/punch-items",
                json={"category": "A", "description": "Auditor try"}).status_code == 403
    assert code(call(client, "post", ARJUN, f"/subcontracts/{sid}/punch-items",
                     json={"category": "Z", "description": "Bad category"})) == "INVALID_CATEGORY"


# ---------------------------------------------------------------- CLO-02 handover dossier
def test_CLO02_dossier_from_template_with_independent_review(client, world):
    sid = world["sc1"]
    items = {i["code"]: i for i in view(client, sid)["dossier"]["items"]}
    assert {"HD-01", "HD-10", "HD-12", "PIP-H1", "PIP-H2"} <= set(items) and not any(c.startswith("CIV") for c in items)
    assert ok(call(client, "post", PRIYA, f"/subcontracts/{sid}/dossier/generate"), 201)["created"] == 0   # idempotent
    hd03 = items["HD-03"]
    tp = rev(client, world, "HD-SC-101-01-TP")
    ok(call(client, "post", ARJUN, f"/dossier-items/{hd03['id']}/submit", json={"evidence_revision_id": tp}))
    assert code(call(client, "post", ARJUN, f"/dossier-items/{hd03['id']}/review", json={"decision": "ACCEPT"})) == \
        "SEGREGATION_OF_DUTIES"
    assert code(call(client, "post", ROHAN, f"/dossier-items/{hd03['id']}/review", json={"decision": "ACCEPT"})) == \
        "FORBIDDEN"                                                   # material certificates are QA/QC's call
    assert code(call(client, "post", PRIYA, f"/dossier-items/{items['HD-07']['id']}/review",
                     json={"decision": "NOT_APPLICABLE", "comment": "We do not want warranties"})) == "MANDATORY"
    assert items["HD-08"]["status"] == "NOT_APPLICABLE" and items["HD-02"]["status"] == "ACCEPTED"


# ---------------------------------------------------------------- CLO-03 completion gate
def test_CLO03_completion_gate_lists_blocking_records_and_cannot_be_self_issued(client, world):
    sid = world["sc1"]
    g = {x["code"]: x for x in view(client, sid)["gates"]["COMPLETION"]}
    assert g["WORK_STARTED"]["ok"] and not g["PUNCH_A"]["ok"] and len(g["PUNCH_A"]["items"]) == 2
    assert not g["DOSSIER"]["ok"] and "HD-01" in g["DOSSIER"]["items"]
    assert not g["INSPECTIONS"]["ok"] or not g["NCR_MAJOR"]["ok"]        # the seeded RT rejection / NCR show here
    toc = rev(client, world, "WD-SC-101-01-001")
    r = call(client, "post", ANITA, f"/subcontracts/{sid}/certificates", json={
        "kind": "COMPLETION", "certificate_number": "TOC-SC-101-01", "effective_date": date.today().isoformat(),
        "evidence_revision_id": toc})
    assert code(r) == "GATE_NOT_MET" and "category A" in r.json()["error"]["message"]
    assert any(not c["ok"] for c in r.json()["error"]["checks"])
    # SC-101-04 completion certificate was issued by someone other than its proposer, with a frozen gate snapshot
    c = view(client, world["sc4"])["certificates"]["COMPLETION"]
    assert c["status"] == "ISSUED" and c["proposed_by"] == ANITA and c["decided_by"] == MEERA
    assert all(x["ok"] for x in c["gate_snapshot"]["checks"])
    eff = date.fromisoformat(c["effective_date"])
    assert c["defects_period_ends"] == (eff.replace(month=eff.month + 3) if eff.month <= 9 else
                                        eff.replace(year=eff.year + 1, month=eff.month - 9)).isoformat()


def test_CLO03_proposer_cannot_issue_and_future_or_duplicate_certificates_refused(client, world):
    sid = world["sc4"]
    v = view(client, sid)
    assert code(call(client, "post", ANITA, f"/subcontracts/{sid}/certificates", json={
        "kind": "COMPLETION", "certificate_number": "TOC-2", "effective_date": date.today().isoformat(),
        "evidence_revision_id": v["certificates"]["COMPLETION"]["evidence"]["revision_id"]})) == "ALREADY_PROPOSED"
    future = (date.today() + timedelta(days=3)).isoformat()
    assert code(call(client, "post", ANITA, f"/subcontracts/{sid}/certificates", json={
        "kind": "FINAL", "certificate_number": "FC-2", "effective_date": future,
        "evidence_revision_id": v["certificates"]["FINAL"]["evidence"]["revision_id"]})) == "FUTURE_DATE"


# ---------------------------------------------------------------- CLO-04 retention release
def test_CLO04_retention_released_once_per_certificate_and_reconciles(client, world):
    sid = world["sc4"]
    v = view(client, sid)
    pays = ok(call(client, "get", KABIR, f"/subcontracts/{sid}/payments"))
    adv = {a["number"]: a for a in pays["advices"]}
    pa2 = ok(call(client, "get", KABIR, f"/payment-advices/{adv['PA-002']['id']}"))
    assert Decimal(v["retention"]["held"]) == Decimal("300000.00")                  # 5% of 60,00,000
    assert Decimal(pa2["net_payable"]) == Decimal("150000.00")                      # 50% at completion
    assert Decimal(pa2["gst_amount"]) == 0 and Decimal(pa2["tds_amount"]) == 0 and Decimal(pa2["retention_amount"]) == 0
    assert ok(call(client, "get", "dev.audit", f"/payment-advices/{pa2['id']}/recalculate"))["reconciles"] is True
    pa3 = ok(call(client, "get", KABIR, f"/payment-advices/{adv['PA-003']['id']}"))
    assert Decimal(pa3["net_payable"]) == Decimal("150000.00")                      # balance at the final certificate
    for kind in ("COMPLETION", "FINAL"):
        r = call(client, "post", KABIR, f"/subcontracts/{sid}/payment-advices",
                 json={"retention_release_certificate_id": v["certificates"][kind]["id"]})
        assert code(r) == "ALREADY_RELEASED"
    assert set(v["retention"]["released_against"]) == {"COMPLETION", "FINAL"}
    # a certificate of another subcontract, or one not issued, releases nothing
    assert code(call(client, "post", KABIR, f"/subcontracts/{world['sc1']}/payment-advices",
                     json={"retention_release_certificate_id": v["certificates"]["FINAL"]["id"]})) == "NOT_THIS_SUBCONTRACT"


def test_CLO04_release_needs_an_issued_certificate(client, world):
    sid = world["sc1"]
    from app.db import SessionLocal
    from app.models import CloseoutCertificate
    toc = rev(client, world, "WD-SC-101-01-001")
    with SessionLocal() as db:                    # a proposed (not issued) certificate, inserted directly
        c = CloseoutCertificate(project_id=world["project_id"], subcontract_id=sid, kind="COMPLETION",
                                certificate_number="TOC-TEST", effective_date=date.today().isoformat(),
                                evidence_revision_id=toc, proposed_by="x")
        db.add(c)
        db.commit()
        cid = c.id
    assert code(call(client, "post", KABIR, f"/subcontracts/{sid}/payment-advices",
                     json={"retention_release_certificate_id": cid})) == "CERTIFICATE_NOT_ISSUED"


# ---------------------------------------------------------------- CLO-05 final certificate
def test_CLO05_final_certificate_waits_for_the_defects_period_and_every_record(client, world):
    sid = world["sc1"]
    g = {x["code"]: x for x in view(client, sid)["gates"]["FINAL"]}
    assert not g["COMPLETION_ISSUED"]["ok"] and not g["DEFECTS_PERIOD"]["ok"]
    assert not g["PUNCH_ALL"]["ok"] and len(g["PUNCH_ALL"]["items"]) == 3            # A, A, C open (B verified)
    g4 = {x["code"]: x for x in view(client, world["sc4"])["certificates"]["FINAL"]["gate_snapshot"]["checks"]}
    assert g4["DEFECTS_PERIOD"]["ok"] and g4["HSE"]["ok"] and g4["DOSSIER"]["ok"]


# ---------------------------------------------------------------- CLO-06 final account
def test_CLO06_final_account_agreed_with_evidence_and_closes_only_when_everything_is_paid(client, world):
    sid = world["sc4"]
    fa = view(client, sid)["final_account"]
    assert fa["status"] == "AGREED" and fa["frozen"] and fa["prepared_by"] == KABIR and fa["agreed_by"] == MEERA
    st = fa["statement"]
    assert st["original_value"] == st["current_value"] == st["work_certified"] == "6000000.00"
    assert st["retention_held"] == "300000.00" and st["retention_balance"] == "0.00"
    close = {x["code"]: x for x in fa["close_checks"]}
    assert close["RETENTION"]["ok"] and not close["PAID"]["ok"] and close["PAID"]["items"] == ["PA-003"]
    assert code(call(client, "post", KABIR, f"/final-accounts/{fa['id']}/close")) == "FINAL_ACCOUNT_BLOCKED"
    pa3 = next(a for a in ok(call(client, "get", LATA, f"/subcontracts/{sid}/payments"))["advices"] if a["number"] == "PA-003")
    ok(call(client, "post", LATA, f"/payment-advices/{pa3['id']}/payments",
            files={"receipt": ("receipt.png", PNG, "image/png")},
            data={"paid_on": date.today().isoformat(), "amount": "150000.00", "mode": "NEFT",
                  "payment_reference": "TEST-UTR-006"}), 201)
    assert call(client, "post", "dev.audit", f"/final-accounts/{fa['id']}/close").status_code == 403
    closed = ok(call(client, "post", KABIR, f"/final-accounts/{fa['id']}/close"))
    assert closed["status"] == "CLOSED"
    v = view(client, sid)
    assert v["subcontract"]["status"] == "CLOSED" and v["stage"] == "CLOSED"
    assert code(call(client, "post", ARJUN, f"/subcontracts/{sid}/punch-items",
                     json={"category": "C", "description": "After closure"})) == "SUBCONTRACT_NOT_IN_EXECUTION"


def test_CLO06_final_account_blocked_while_work_is_unsettled_and_needs_independent_agreement(client, world):
    sid = world["sc1"]
    fa = ok(call(client, "post", KABIR, f"/subcontracts/{sid}/final-account"), 201)
    checks = {x["code"]: x for x in fa["agree_checks"]}
    assert not checks["FINAL_ISSUED"]["ok"] and not checks["MEASUREMENTS"]["ok"]        # MB-003 awaiting verification
    assert not checks["ADVANCE"]["ok"] and not checks["VARIATIONS"]["ok"]
    r = call(client, "post", KABIR, f"/final-accounts/{fa['id']}/submit")
    assert code(r) == "FINAL_ACCOUNT_BLOCKED" and "Final certificate issued" in r.json()["error"]["message"]
    assert call(client, "post", MEERA, f"/subcontracts/{sid}/final-account").status_code == 403   # approver cannot prepare


def test_CLO06_agreement_requires_acceptance_evidence_and_a_different_person(client, world):
    sid = world["sc4"]
    from app.db import SessionLocal
    from app.models import FinalAccount
    with SessionLocal() as db:                    # reopen the seeded account to exercise the agree step again
        f = db.get(FinalAccount, view(client, sid)["final_account"]["id"])
        f.status, f.statement, f.agreed_by = "SUBMITTED", None, None
        db.commit()
        fid = f.id
    assert code(call(client, "post", MEERA, f"/final-accounts/{fid}/agree", json={"decision": "AGREE"})) == \
        "EVIDENCE_REQUIRED"
    assert code(call(client, "post", MEERA, f"/final-accounts/{fid}/agree",
                     json={"decision": "RETURN", "comment": "short"})) == "REASON_REQUIRED"
    r = ok(call(client, "post", MEERA, f"/final-accounts/{fid}/agree",
                json={"decision": "RETURN", "comment": "Show the retention release advices separately"}))
    assert r["status"] == "DRAFT" and r["frozen"] is False


def test_portfolio_closeout_list(client, world):
    rows = {r["number"]: r for r in ok(call(client, "get", PRIYA, f"/projects/{world['project_id']}/closeout"))["subcontracts"]}
    assert rows["SC-101-04"]["stage"] == "FINAL_ACCOUNT_AGREED" and rows["SC-101-04"]["final_account"] == "AGREED"
    assert rows["SC-101-01"]["punch_a_open"] == 2 and rows["SC-101-01"]["stage"] == "EXECUTION"
    assert "SC-101-02" not in rows                                                     # not executed
    assert call(client, "get", "omar.solar", f"/projects/{world['project_id']}/closeout").status_code == 403
    t = ok(call(client, "get", "dev.audit", f"/subcontracts/{world['sc4']}/closeout/trace"))
    assert {e["type"] for e in t["edges"]} >= {"CERTIFIES", "RELEASES_RETENTION_AGAINST", "SETTLES", "ACCEPTED_BY"}
