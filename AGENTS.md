# Trade Scan

This is an independent project. Keep changes inside this directory and preserve existing user
changes. Do not inspect `.env`, credentials, databases, or runtime secrets. Do not run Docker,
servers, or network requests to exchanges. Do not commit, push, or deploy without explicit
approval. Install dependencies only when the approved task names the exact dependency.

Read `SPEC.md` and the relevant strategy document before changing behavior. Follow the stage plan
in `SPEC.md` section 13. After each stage, tests must pass, `ruff` and `mypy app` must be clean,
and `README.md` and `.env.example` must be updated.

Approved project checks:

- `.venv/bin/python -m pytest -q -p no:cacheprovider`
- `.venv/bin/python -m mypy app`

Ruff is not yet an approved check because the current baseline has known lint errors. Do not use
Docker Compose, exchanges, or other live services as part of a check.

For workspace-managed tasks, use the approval-gated controller documented in
`../../harness/README.md`. Work only on the approved task and do not change Harness configuration
or other projects.
