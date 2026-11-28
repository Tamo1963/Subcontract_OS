"""Subcontractor performance scorecard (ADR-0013): measurement separate from judgement, reproducible."""
from datetime import date, timedelta

from tests.conftest import H

PRIYA, MEERA, ANITA, RAVI = "priya.coord", "meera.approver", "anita.contracts", "ravi.registry"


def call(client, method, who, url, **kw):
    return getattr(client, method)(f"/api/v1{url}", headers=H(who), **kw)


def ok(r, code=200):
    assert r.status_code == code, r.text
    return r.json()


def code(r):
    return r.json()["error"]["code"]


def cards(client, sid, who=PRIYA):
    return ok(call(client, "get", who, f"/subcontracts/{sid}/scorecards"))["scorecards"]


def card(client, sid, period_end=None, who=PRIYA):
    pe = period_end or date.today().isoformat()
    c = next(c for c in cards(client, sid, who) if c["period_end"] == pe)
    return ok(call(client, "get", who, f"/scorecards/{c['id']}"))


# ---------------------------------------------------------------- PF-01 every number is explained
def test_PF01_metrics_state_formula_sample_records_and_exclusions(client, world):
    sc = card(client, world["sc1"])
    m = {x["code"]: x for x in sc["metrics"]}
    for x in sc["metrics"]:
        assert x["formula"] and x["source"] and "excluded" in x and "records" in x
    assert m["MAJOR_NCR_RATE"]["records"] == ["NCR-001"] and m["MAJOR_NCR_RATE"]["scored"]
    assert m["NOTICES_ON_TIME"]["records"] == ["VAR-002 (GIVEN_LATE)"] and m["NOTICES_ON_TIME"]["score"] == 0
    assert m["TRIR"]["records"] == ["HSE-003"] and m["TRIR"]["denominator"] == sc["context"]["man_hours"]
    assert not m["FIRST_PASS_INSPECTION"]["scored"] and "minimum 3" in m["FIRST_PASS_INSPECTION"]["note"]
    # piping targets come from configuration and are recorded with the scorecard
    assert sc["model"]["metrics"]["FIRST_PASS_INSPECTION"]["good"] == 90
    assert sc["model"]["metrics"]["FIRST_PASS_INSPECTION"]["discipline_override"] is True
    # near misses / observations are context only: never a metric, so reporting more cannot lower a score
    assert not any("near miss" in x["title"].lower() for x in sc["metrics"])
    assert "near_misses" in sc["context"]["hse_context"] and "near misses reported" in sc["model"]["not_scored"]
    assert sc["rating"] == "C" and sc["coverage_percent"] == 80.0
    d = {x["code"]: x for x in sc["dimensions"]}
    assert d["SCHEDULE"]["metrics_scored"] == 1 and d["QUALITY"]["metrics_scored"] == 2
    # work finished before its due date counts at once (mobilisation items closed early earn credit)
    assert m["MOBILISATION_ON_TIME"]["denominator"] == 11 and m["MOBILISATION_ON_TIME"]["score"] == 100


def test_PF01_score_function_and_rating_bands():
    from app.services.performance import rating_for, score
    assert score(95, 95, 60) == 100 and score(60, 95, 60) == 0 and score(77.5, 95, 60) == 50.0
    assert score(0, 0, 2.0) == 100 and score(3, 0, 2.0) == 0 and score(0.5, 0, 2.0) == 75.0   # lower is better
    assert rating_for(85, 100) == "A" and rating_for(84.9, 100) == "B" and rating_for(54.9, 60) == "D"
    assert rating_for(99, 40) == "INSUFFICIENT_DATA" and rating_for(None, 100) == "INSUFFICIENT_DATA"


# ---------------------------------------------------------------- PF-02 reproducible and as-of
def test_PF02_reproduce_reconciles_and_reports_later_changes(client, world):
    sc = card(client, world["sc1"])
    r = ok(call(client, "get", "dev.audit", f"/scorecards/{sc['id']}/reproduce"))
    assert r["reconciles"] is True and r["differences"] == []
    from app.db import SessionLocal
    from app.models import NonConformance
    with SessionLocal() as db:            # a record dated before the period end is changed afterwards
        n = db.query(NonConformance).filter_by(subcontract_id=world["sc1"], ncr_number="NCR-001").one()
        n.severity = "MINOR"
        db.commit()
    try:
        r = ok(call(client, "get", "dev.audit", f"/scorecards/{sc['id']}/reproduce"))
        assert r["reconciles"] is False and [d["code"] for d in r["differences"]] == ["MAJOR_NCR_RATE"]
        assert "kept as issued" in r["explanation"] and r["period_was_open"] is True   # generated today
    finally:                              # the shared demo world relies on NCR-001 being major (payment hold)
        with SessionLocal() as db:
            db.query(NonConformance).filter_by(subcontract_id=world["sc1"], ncr_number="NCR-001").one().severity = "MAJOR"
            db.commit()
    assert card(client, world["sc1"])["overall_score"] == sc["overall_score"]           # stored card unchanged


def test_PF02_scorecard_as_of_a_past_date_ignores_later_records(client, world):
    old = card(client, world["sc1"], (date.today() - timedelta(days=30)).isoformat())
    m = {x["code"]: x for x in old["metrics"]}
    assert m["MAJOR_NCR_RATE"]["numerator"] == 0 and m["NOTICES_ON_TIME"]["denominator"] == 0
    assert old["rating"] == "INSUFFICIENT_DATA" and old["overall_score"] is None and old["coverage_percent"] == 25.0


# ---------------------------------------------------------------- PF-03 thin data is not rated
def test_PF03_insufficient_data_gives_no_rating_or_headline(client, world):
    sc = card(client, world["sc3"])
    assert sc["rating"] == "INSUFFICIENT_DATA" and sc["overall_score"] is None and sc["coverage_percent"] == 20.0
    tr = next(x for x in sc["metrics"] if x["code"] == "TRIR")
    assert not tr["scored"] and "man-hours 6,000, minimum 50,000" in tr["note"]


# ---------------------------------------------------------------- PF-04 judgement is separate and controlled
def test_PF04_review_is_independent_justified_and_never_changes_the_score(client, world):
    sc = card(client, world["sc1"])
    assert code(call(client, "post", PRIYA, f"/scorecards/{sc['id']}/review", json={
        "recommendation": "NOT_RECOMMENDED", "commentary": "Generated it myself, now reviewing it."})) == \
        "SEGREGATION_OF_DUTIES"
    assert code(call(client, "post", MEERA, f"/scorecards/{sc['id']}/review", json={
        "recommendation": "ACCEPTABLE", "commentary": "Looks fine to me overall really."})) == "JUSTIFICATION_REQUIRED"
    assert code(call(client, "post", MEERA, f"/scorecards/{sc['id']}/review", json={
        "recommendation": "CONDITIONAL", "commentary": "x" * 70, "context_notes": {"MOOD": "x"}})) == "UNKNOWN_DIMENSION"
    r = ok(call(client, "post", MEERA, f"/scorecards/{sc['id']}/review", json={
        "recommendation": "ACCEPTABLE",
        "commentary": "Measured C, but the TRIR rests on one case and the NCR-001 repair is complete; acceptable "
                      "for the next package with a quality surveillance plan and notice training.",
        "context_notes": {"HSE": "Single medical-treatment case over 1.3 lakh man-hours."}}))
    assert r["status"] == "REVIEWED" and r["rating"] == "C" and r["overall_score"] == sc["overall_score"]
    assert code(call(client, "post", PRIYA, f"/subcontracts/{world['sc1']}/scorecards", json={})) == "ALREADY_REVIEWED"
    ev = ok(call(client, "get", "dev.audit", f"/audit-events?project_id={world['project_id']}&limit=1000"))
    rows = ev["events"] if isinstance(ev, dict) else ev
    rev = [e for e in rows if e["action"] == "scorecard.reviewed" and e["object_id"] == sc["id"]]
    assert rev and rev[0]["after"]["departs_from_rating"] is True


def test_PF04_generation_rules_and_permissions(client, world):
    sid = world["sc3"]
    before = card(client, sid)
    again = ok(call(client, "post", ANITA, f"/subcontracts/{sid}/scorecards", json={}), 201)   # same date: replaced
    assert again["id"] == before["id"] and again["number"] == before["number"] and again["generated_by"] == ANITA
    future = (date.today() + timedelta(days=1)).isoformat()
    assert code(call(client, "post", PRIYA, f"/subcontracts/{sid}/scorecards", json={"period_end": future})) == "FUTURE_DATE"
    assert call(client, "post", "dev.audit", f"/subcontracts/{sid}/scorecards", json={}).status_code == 403
    assert code(call(client, "post", PRIYA, f"/subcontracts/{world['sc2']}/scorecards", json={})) == "NOT_EXECUTED"


# ---------------------------------------------------------------- PF-05 across projects, access-controlled
def test_PF05_enterprise_view_uses_reviewed_cards_weighted_by_value(client, world):
    sid4 = world["sc4"]
    reviewed4 = card(client, sid4)
    assert reviewed4["status"] == "REVIEWED" and reviewed4["rating"] == "A"
    deccan = reviewed4["subcontractor_id"]
    v = ok(call(client, "get", RAVI, f"/subcontractors/{deccan}/performance"))
    assert v["scope"] == "all projects" and v["overall_score"] == reviewed4["overall_score"]
    assert [c["number"] for c in v["latest"]] == [reviewed4["number"]] and v["recommendations"]["PREFERRED"] == 1
    shakti = world["shakti"]
    s = ok(call(client, "get", RAVI, f"/subcontractors/{shakti}/performance"))
    assert all(c["status"] == "REVIEWED" for c in s["history"])                # the unreviewed current card is not shown
    assert s["overall_score"] is None                                          # its only reviewed card is unrated
    o = call(client, "get", "omar.solar", f"/subcontractors/{deccan}/performance")
    assert o.status_code == 200 and o.json()["latest"] == [] and o.json()["scope"] == "projects you have access to"
    assert call(client, "get", "omar.solar", f"/scorecards/{reviewed4['id']}").status_code == 403
    assert ok(call(client, "get", RAVI, f"/scorecards/{reviewed4['id']}"))["number"] == reviewed4["number"]


def test_project_scorecard_list(client, world):
    p = ok(call(client, "get", PRIYA, f"/projects/{world['project_id']}/scorecards"))
    rows = {r["subcontract_number"]: r for r in p["subcontracts"]}
    assert set(rows) == {"SC-101-01", "SC-101-03", "SC-101-04"} and p["can_generate"] is True
    assert rows["SC-101-04"]["latest"]["rating"] == "A" and rows["SC-101-03"]["latest"]["rating"] == "INSUFFICIENT_DATA"
    assert sum(d["weight"] for d in p["model"]["dimensions"]) == 100
    assert call(client, "get", "omar.solar", f"/projects/{world['project_id']}/scorecards").status_code == 403
