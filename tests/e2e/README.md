# Browser walkthrough

`walkthrough.py` signs in as each demo role and works through every module in a real browser (Chromium via
Playwright): registry, flow-down and release gate, documents, obligations, mobilisation, variations, payments,
quality and HSE, closeout, performance, governance, administration and phone-width layout. It is not part of
`pytest`, because it needs a running server and a freshly loaded demo; it changes the demo as it goes, so reload
the demo before each run.

```bash
python -m seed.demo_seed                                   # fresh demo (prints initial passwords)
SCOS_ALLOW_DEMO_PASSWORDS=1 SCOS_DEMO_PASSWORD='<12+ chars>' python -m seed.set_demo_passwords
uvicorn app.main:app --port 8000 &                         # the app under test
pip install playwright && python -m playwright install chromium   # once
SCOS_E2E_PASSWORD='<same password>' python tests/e2e/walkthrough.py
```

Results go to `var/e2e/results.json` (git-ignored), with a full-page screenshot of every failed step. The exit code
is 1 if any step fails. The 28 Nov 2026 run is recorded in `docs/test-runs/2026-11-28.md`.
