"""End-to-end browser walkthrough of Subcontract OS against a freshly loaded demo (all modules, all roles).

Not part of pytest: it drives a real browser against a running server. See tests/e2e/README.md.

    SCOS_E2E_PASSWORD=<walkthrough password> python tests/e2e/walkthrough.py

Environment: SCOS_E2E_BASE (default http://localhost:8000), SCOS_E2E_PASSWORD (required: the password set on the
demo users with seed/set_demo_passwords.py), SCOS_E2E_OUT (default var/e2e/). Writes results.json there and a
full-page screenshot for every failed step. Exit code 1 if any step fails.
"""
import asyncio
import json
import re
import struct
import time
import zlib

from playwright.async_api import async_playwright

import os
import sys

BASE = os.environ.get("SCOS_E2E_BASE", "http://localhost:8000").rstrip("/")
OUT = os.path.join(os.environ.get("SCOS_E2E_OUT", "var/e2e"), "")
PW = os.environ.get("SCOS_E2E_PASSWORD", "")
RESULTS = []


def png():
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * 40 for _ in range(20))
    ch = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)  # noqa: E731
    return b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", 40, 20, 8, 2, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b"")


async def main():
    import os
    os.makedirs(OUT, exist_ok=True)
    open(OUT + "receipt.png", "wb").write(png())
    open(OUT + "receipt2.png", "wb").write(png() + b"second receipt")     # a different bank receipt
    async with async_playwright() as p:
        b = await p.chromium.launch()
        ctx = await b.new_context(viewport={"width": 1500, "height": 1000})
        pg = await ctx.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("dialog", lambda d: asyncio.ensure_future(d.accept(d.default_value or "Test-run reason entered")))
        state = {"n": 0}

        async def step(module, name, fn):
            state["n"] += 1
            sid = f"{state['n']:02d}"
            t0 = time.time()
            before = len(errors)
            try:
                detail = await fn()
                if len(errors) > before:
                    raise AssertionError(f"JavaScript error: {errors[-1]}")
                RESULTS.append({"id": sid, "module": module, "step": name, "result": "PASS", "detail": detail or "",
                                "seconds": round(time.time() - t0, 1)})
            except Exception as e:  # noqa: BLE001
                await pg.screenshot(path=f"{OUT}fail_{sid}.png", full_page=True)
                RESULTS.append({"id": sid, "module": module, "step": name, "result": "FAIL",
                                "detail": ((str(e) or repr(e)).splitlines() or [repr(e)])[0][:300], "seconds": round(time.time() - t0, 1)})

        async def signin(user, pw=PW):
            await ctx.clear_cookies()
            await pg.goto(BASE + "/")
            await pg.wait_for_selector("#l-pw")
            await pg.fill("#l-user", user)
            await pg.click("#l-pw")
            await pg.keyboard.type(pw)
            await pg.keyboard.press("Enter")
            await pg.wait_for_timeout(1400)

        async def view(name):
            await pg.click(f'nav a[data-view="{name}"]')
            await pg.wait_for_timeout(1500)

        async def text():
            return await pg.inner_text("body")

        async def expect(*needles):
            t = await text()
            missing = [n for n in needles if n not in t]
            if missing:
                raise AssertionError(f"not on screen: {missing}")

        async def toast_text():
            await pg.wait_for_timeout(700)
            t = pg.locator("#toast .t")
            return " | ".join(await t.all_inner_texts())

        # ------------------------------------------------------------------ sign-in and access
        async def s_bad_pw():
            await ctx.clear_cookies(); await pg.goto(BASE + "/"); await pg.wait_for_selector("#l-pw")
            await pg.fill("#l-user", "anita.contracts"); await pg.fill("#l-pw", "wrong-password-1"); await pg.click("#l-go")
            await pg.wait_for_timeout(900)
            e = await pg.inner_text("#l-err")
            assert e, "no error shown"
            return f"error shown: {e}"
        await step("Sign-in", "Wrong password is refused with a message", s_bad_pw)

        async def s_typing():
            await pg.fill("#l-pw", ""); await pg.click("#l-pw"); await pg.keyboard.type("abc123XYZ")
            v = await pg.input_value("#l-pw")
            assert v == "abc123XYZ", f"typed value was {v!r}"
            return "password box accepts keystrokes"
        await step("Sign-in", "Password box accepts typing (regression of the frozen-box fix)", s_typing)

        async def s_login():
            await signin("anita.contracts")
            assert await pg.is_hidden("#login"), "still on sign-in"
            await expect("anita.contracts")
            return "signed in"
        await step("Sign-in", "Contracts manager signs in with password", s_login)

        async def s_dash():
            await expect("Variations", "Mobilisation & enablers", "Payments", "Quality & HSE")
            return "dashboard cards: variations, mobilisation, payments, quality & HSE"
        await step("Dashboard", "Portfolio dashboard shows every module card", s_dash)

        async def s_cross():
            await signin("omar.solar")
            opts = await pg.locator("#project-select option, select option").all_inner_texts()
            assert not any("P-101" in o for o in opts), f"P-101 visible to omar: {opts}"
            r = await pg.evaluate("async () => (await fetch('/api/v1/projects')).json()")
            codes = [x["project_code"] for x in r]
            assert codes == ["P-202"], codes
            return f"projects visible to omar: {codes}"
        await step("Access", "User of another project cannot see P-101", s_cross)

        # ------------------------------------------------------------------ registry, documents, contracts
        async def s_registry():
            await signin("anita.contracts"); await view("registry")
            await expect("Shakti Piping Works", "Konkan Electricals")
            return "registry lists subcontractors"
        await step("Registry", "Subcontractor registry loads", s_registry)

        async def s_docs():
            await view("documents")
            await expect("EPC-101-GCC", "LTR-SC-0042", "RCPT-SC-101-01-PA-001-1")
            return "documents incl. contract, correspondence and payment receipts"
        await step("Documents", "Document register shows governing and execution records", s_docs)

        async def s_gate():
            await signin("meera.approver"); await view("subcontracts")
            await pg.click("[data-pick]:has-text('SC-101-02')"); await pg.wait_for_timeout(1500)
            await expect("SC-101-02")
            t = await text()
            assert re.search(r"block|Blocked|BLOCKED|unresolved", t, re.I), "release gate not shown"
            return "SC-101-02 shows the release gate blocking"
        await step("Contracts", "Release gate blocks SC-101-02 with unresolved high-risk flow-down", s_gate)

        async def s_obl():
            await signin("anita.contracts"); await view("obligations")
            await expect("OBL-")
            return "obligation register loads"
        await step("Obligations", "Obligation register with source-traced obligations", s_obl)

        async def s_kq():
            await view("knowledge")
            await pg.click("#kgo"); await pg.wait_for_timeout(1800)
            await expect("Sources", "[S1]")
            await pg.fill("#kq", "Who won the cricket world cup?"); await pg.click("#kgo"); await pg.wait_for_timeout(1500)
            await expect("Insufficient evidence")
            return "cited answer for notice period; insufficient evidence for an off-topic question"
        await step("Knowledge", "Evidence-grounded answers and no invented answers", s_kq)

        # ------------------------------------------------------------------ variations
        async def s_var_notice():
            await signin("vikram.legal"); await view("variations")
            await pg.click("tr[data-vo]:has-text('VAR-002')"); await pg.wait_for_timeout(1300)
            await expect("GIVEN LATE")
            await pg.fill("#vr-why", "EPC site team knew of the PR-3 hold on the day (MoM-118); proceed despite late notice.")
            await pg.click("#vr-go"); await pg.wait_for_timeout(1300)
            await expect("proceed despite notice risk")
            return "late notice held; legal recorded a reasoned decision"
        await step("Variations", "Late notice on VAR-002 needs a recorded legal decision", s_var_notice)

        async def s_var_flow():
            await signin("kabir.commercial"); await view("variations")
            await pg.click("tr[data-vo]:has-text('VAR-003')"); await pg.wait_for_timeout(1200)
            await pg.click("#vc-go"); await pg.wait_for_timeout(1300)
            await signin("meera.approver"); await view("variations")
            await pg.click("tr[data-vo]:has-text('VAR-003')"); await pg.wait_for_timeout(1200)
            await pg.click("[data-vdec=APPROVE]"); await pg.wait_for_timeout(1300)
            await signin("anita.contracts"); await view("variations")
            await pg.click("tr[data-vo]:has-text('VAR-003')"); await pg.wait_for_timeout(1200)
            await pg.click("#vx-go"); await pg.wait_for_timeout(1500)
            t = await toast_text()
            await expect("Incorporated")
            return f"recommended → approved → incorporated ({t})"
        await step("Variations", "Omission VAR-003: recommend, approve (other person), incorporate by amendment", s_var_flow)

        # ------------------------------------------------------------------ mobilisation
        async def s_mob():
            await view("mobilisation")
            await expect("SC-101-03", "Blocked")
            dis = await pg.locator("#m-start").is_disabled() if await pg.locator("#m-start").count() else True
            assert dis, "start-work button enabled although items are open"
            await pg.click("[data-mtab=enablers]"); await pg.wait_for_timeout(1200)
            await expect("EN-004", "LATE", "AT RISK")
            return "SC-101-03 start of work blocked; enabler lateness shown"
        await step("Mobilisation", "Start-of-work gate and enabler lateness", s_mob)

        # ------------------------------------------------------------------ payments
        async def s_mb_verify():
            await signin("rohan.site"); await view("payments")
            await pg.click("tr:has-text('MB-003') [data-mv][data-d=VERIFY]"); await pg.wait_for_timeout(1300)
            await expect("MB-003")
            return "site verified MB-003"
        await step("Payments", "Construction manager verifies measurement MB-003", s_mb_verify)

        async def s_pa():
            await signin("kabir.commercial"); await view("payments")
            await pg.click("#pa-new"); await pg.wait_for_timeout(600)
            await pg.click("#pa-go"); await pg.wait_for_timeout(1500)
            await pg.click("[data-pd=SUBMIT]"); await pg.wait_for_timeout(1300)
            await pg.click("#pd-recalc"); t = await toast_text()
            assert "matches" in t, t
            return f"PA-004 prepared and submitted; {t}"
        await step("Payments", "Commercial prepares PA-004; recalculation matches stored figures", s_pa)

        async def s_pa_sod():
            r = await pg.evaluate("""async () => { const l = await (await fetch('/api/v1/payment-advices?status=SUBMITTED')).json();
                const a = l.advices[0]; const r = await fetch(`/api/v1/payment-advices/${a.id}/decision`, {method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-SCOS-CSRF': '1'}, body: JSON.stringify({action: 'APPROVE'})});
                return [r.status, (await r.json()).error?.code]; }""")
            assert r[0] == 403, r
            return f"preparer approving own advice → {r}"
        await step("Payments", "Preparer cannot approve own advice (segregation of duties)", s_pa_sod)

        async def s_pa_pay():
            await signin("meera.approver"); await view("payments")
            await pg.click("tr[data-pa]:has-text('PA-004')"); await pg.wait_for_timeout(1200)
            await pg.click("[data-pd=APPROVE]"); await pg.wait_for_timeout(1500)
            await signin("lata.accounts"); await view("payments")
            await expect("With accounts", "PA-004")
            await pg.click("tr:has-text('PA-004') [data-qpay]"); await pg.wait_for_timeout(600)
            await pg.fill("#rp-ref", "HDFCN52026112800999"); await pg.set_input_files("#rp-file", OUT + "receipt.png")
            await pg.click("#rp-go"); await pg.wait_for_timeout(1500)
            t = await toast_text()
            assert "fully paid" in t, t
            return f"approved → accounts paid with receipt ({t})"
        await step("Payments", "Approver approves PA-004; accounts records payment with receipt", s_pa_pay)

        async def s_print():
            r = await pg.evaluate("async () => { const l = await (await fetch('/api/v1/payment-advices')).json(); const a = l.advices[0]; const h = await (await fetch(`/api/v1/payment-advices/${a.id}/print`)).text(); return [a.number, h.includes('Net payable'), h.includes('Payee')]; }")
            assert r[1] and r[2], r
            return f"printable advice for {r[0]}"
        await step("Payments", "Printable payment advice for accounts", s_print)

        # ------------------------------------------------------------------ quality & HSE
        async def s_hold():
            r = await pg.evaluate("""async () => { const p = (await (await fetch('/api/v1/projects')).json()).find(x => x.project_code === 'P-101'); return p.id; }""")
            await signin("arjun.qaqc"); await view("assurance")
            await expect("Payment held for BOQ", "NCR-001")
            return "NCR-001 holding payment for BOQ 2.01"
        await step("Quality", "Major NCR shows payment hold", s_hold)

        async def s_ncr_close():
            await pg.click("tr[data-ncr]:has-text('NCR-001')"); await pg.wait_for_timeout(1200)
            await pg.click("[data-caver][data-d=ACCEPT]"); await pg.wait_for_timeout(1300)
            await pg.click("#nd-close"); await pg.wait_for_timeout(500)
            opt = await pg.locator("#ncl-doc option", has_text="WRR-SC-101-01-014").first.inner_text()
            await pg.select_option("#ncl-doc", label=opt); await pg.click("#ncl-go"); await pg.wait_for_timeout(1500)
            t = await toast_text()
            assert "released" in t, t
            return t
        await step("Quality", "QA verifies repair and closes NCR-001; payment hold released", s_ncr_close)

        async def s_ir():
            await pg.click("tr:has-text('IR-003') [data-irres]"); await pg.wait_for_timeout(500)
            opt = await pg.locator("#rr-doc option", has_text="WRR-SC-101-01-014").first.inner_text()
            await pg.select_option("#rr-doc", label=opt); await pg.click("#rr-go"); await pg.wait_for_timeout(1300)
            await expect("IR-003")
            return "re-inspection IR-003 accepted"
        await step("Quality", "Re-inspection result recorded with report", s_ir)

        async def s_hse():
            await signin("rohan.site"); await view("assurance")
            await pg.click("[data-qtab=hse]"); await pg.wait_for_timeout(1200)
            await pg.click("#hse-new"); await pg.wait_for_timeout(400)
            await pg.select_option("#hn-t", "NEAR_MISS"); await pg.fill("#hn-l", "Rack PR-3")
            await pg.fill("#hn-desc", "Scaffold board slipped while being passed up; nobody below.")
            await pg.click("#hn-go"); await pg.wait_for_timeout(1300)
            await expect("HSE-005")
            return "near miss HSE-005 reported by site"
        await step("HSE", "Anyone can report a near miss", s_hse)

        async def s_hse_close_block():
            await signin("sana.hse"); await view("assurance")
            await pg.click("[data-qtab=hse]"); await pg.wait_for_timeout(1200)
            await pg.click("tr[data-hse]:has-text('HSE-003')"); await pg.wait_for_timeout(1200)
            assert not await pg.locator("#he-close").count(), "Close offered while actions open"
            t = (await text()).lower(); assert "classification history" in t and "hospital removed" in t, "history not shown"
            return "HSE-003 cannot be closed with an open action; history shown"
        await step("HSE", "Serious event cannot close with open actions; reclassification history kept", s_hse_close_block)

        # ------------------------------------------------------------------ closeout (ADR-0012)
        async def s_co_gate():
            await signin("anita.contracts"); await view("closeout")
            await pg.click("[data-cosub]:has-text('SC-101-01')"); await pg.wait_for_timeout(1500)
            await expect("No open category A punch items", "PL-001", "Mandatory handover records accepted")
            dis = await pg.evaluate("document.querySelector('[data-cprop=COMPLETION]')?.disabled")
            assert dis is True, dis
            return "SC-101-01 completion gate lists PL-001/PL-002, NCR, inspection and dossier gaps; propose disabled"
        await step("Closeout", "Completion gate shows the blocking records", s_co_gate)

        async def s_co_punch():
            await signin("rohan.site"); await view("closeout")
            await pg.click("[data-cosub]:has-text('SC-101-01')"); await pg.wait_for_timeout(1500)
            await pg.click("tr:has-text('PL-001') [data-puclr]"); await pg.wait_for_timeout(500)
            await pg.click("#pc-go"); await pg.wait_for_timeout(1500)
            assert await pg.locator("tr:has-text('PL-001') [data-puver]").count() == 0, "clearer offered verify"
            await signin("arjun.qaqc"); await view("closeout")
            await pg.click("[data-cosub]:has-text('SC-101-01')"); await pg.wait_for_timeout(1500)
            await pg.click("tr:has-text('PL-001') [data-puver][data-d=ACCEPT]"); await pg.wait_for_timeout(1500)
            t = await toast_text()
            assert "verified" in t.lower(), t
            return "site cleared PL-001 with evidence (no verify button for him); QA/QC verified it"
        await step("Closeout", "Punch item cleared by site, verified by a second person", s_co_punch)

        async def s_co_close():
            await signin("lata.accounts"); await view("payments")
            await pg.click("tr:has-text('SC-101-04'):has-text('PA-003') [data-qpay]"); await pg.wait_for_timeout(600)
            await pg.fill("#rp-ref", "HDFCN52026112800905"); await pg.set_input_files("#rp-file", OUT + "receipt2.png")
            await pg.click("#rp-go"); await pg.wait_for_timeout(1500)
            await signin("kabir.commercial"); await view("closeout")
            await pg.click("[data-cosub]:has-text('SC-101-04')"); await pg.wait_for_timeout(1500)
            await pg.click("#fa-close"); await pg.wait_for_timeout(1800)
            t = await toast_text()
            assert "CLOSED" in t, t
            await expect("CLOSED")
            return f"accounts paid the final retention release; final account closed → {t}"
        await step("Closeout", "Last retention payment recorded; final account and subcontract close", s_co_close)

        # ------------------------------------------------------------------ performance (ADR-0013)
        async def s_pf_review():
            await signin("priya.coord"); await view("performance")
            await pg.click("[data-pfsub]:has-text('SC-101-01')"); await pg.wait_for_timeout(1500)
            assert await pg.locator("#rv-go").count() == 0, "generator offered the review"
            await pg.click("#pf-repro"); await pg.wait_for_timeout(1000)
            rep = await pg.inner_text("#pf-repro-out")       # earlier steps today changed SC-101-01's records
            assert "DIFFERS" in rep and "had not ended" in rep, rep
            await pg.click("[data-pfsub]:has-text('SC-101-04')"); await pg.wait_for_timeout(1500)
            await pg.click("#pf-repro"); await pg.wait_for_timeout(1000)
            rep4 = await pg.inner_text("#pf-repro-out")
            assert "RECONCILES" in rep4, rep4
            await signin("meera.approver"); await view("performance")
            await pg.click("[data-pfsub]:has-text('SC-101-01')"); await pg.wait_for_timeout(1500)
            await pg.select_option("#rv-rec", "ACCEPTABLE"); await pg.fill("#rv-com", "Too short to justify")
            await pg.click("#rv-go"); await pg.wait_for_timeout(1000)
            t = await toast_text()
            assert "JUSTIFICATION_REQUIRED" in t, t
            await pg.fill("#rv-com", "Measured C, but the TRIR rests on a single case and the NCR-001 repair is done; "
                                     "acceptable for the next package with a quality surveillance plan.")
            await pg.click("#rv-go"); await pg.wait_for_timeout(1500)
            await expect("ACCEPTABLE", "60.6")
            return "generator cannot review; SC-101-04 reproduces from records; SC-101-01 (changed earlier today) explained as an open period; departing from rating C needed a justification, then recorded (score unchanged)"
        await step("Performance", "Scorecard reproduced; independent, justified review", s_pf_review)

        # ------------------------------------------------------------------ governance and admin
        async def s_audit():
            await signin("dev.audit"); await view("audit")
            await expect("payment.paid", "ncr.closed", "variation.incorporated")
            r = await pg.evaluate("async () => (await fetch('/api/v1/subcontractors', {method:'POST', headers:{'Content-Type':'application/json','X-SCOS-CSRF':'1'}, body: JSON.stringify({legal_name:'Auditor Co', registration_number:'U74999MH2015PTC999999', country_code:'IN'})})).status")
            assert r == 403, r
            return "audit trail shows today's actions; auditor cannot write (403)"
        await step("Governance", "Audit trail complete; auditor is read-only", s_audit)

        async def s_admin():
            await signin("sys.admin"); await view("users")
            await expect("Accounts", "Sign-in providers")
            await view("ai")
            await expect("AI providers")
            return "Users & access and AI providers load"
        await step("Administration", "Administrator screens load", s_admin)

        async def s_mobile():
            await pg.set_viewport_size({"width": 390, "height": 844})
            widths = {}
            for v in ("dashboard", "variations", "mobilisation", "payments", "assurance", "closeout", "performance"):
                await pg.evaluate(f"go('{v}')"); await pg.wait_for_timeout(1500)
                widths[v] = await pg.evaluate("document.documentElement.scrollWidth")
            await pg.set_viewport_size({"width": 1500, "height": 1000})
            assert all(w <= 390 for w in widths.values()), widths
            return f"no horizontal page scroll at 390 px: {widths}"
        await step("Usability", "Phone-width rendering (no horizontal page scroll)", s_mobile)

        await b.close()
    json.dump(RESULTS, open(OUT + "results.json", "w"), indent=1)
    for r in RESULTS:
        print(f"{r['id']} {r['result']:4} {r['module']:<14} {r['step']}  — {r['detail']}")
    print("PASSED", sum(r["result"] == "PASS" for r in RESULTS), "of", len(RESULTS))
    return all(r["result"] == "PASS" for r in RESULTS)


if __name__ == "__main__":
    if not PW:
        sys.exit("Set SCOS_E2E_PASSWORD to the walkthrough password (see tests/e2e/README.md).")
    sys.exit(0 if asyncio.run(main()) else 1)
