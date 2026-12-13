# Warranty Guard — Project Instructions

These instructions apply to the entire repository.

## Project Overview

Warranty Guard is a university project for SENG 330 Software Project Management.
It helps users track purchases, warranty expiration dates, receipts and related
documents. The approved scope also includes transferring purchases between owners.

Artemii Fedorov is the Product Owner. Communicate with him in Russian. Keep
application code, identifiers, documentation and user interface text in English.

## Technology Stack and Repository Structure

Verify the current repository structure before making architectural assumptions.
The application uses Python, Flask, SQLite and Jinja2 to render HTML on the
server, with CSS and JavaScript in the browser. The team uses pytest for tests,
Git and GitHub for version control and review, and Jira for issue tracking.

- `app.py` configures Flask, registers blueprints and handles the dashboard,
  purchase routes and shared purchase form validation.
- `auth.py` handles registration, login, sessions, CSRF and ownership checks.
- `database.py` handles SQLite access, initialization and migrations.
  `schema.sql` defines the base tables. The migration adds `purchases.user_id`.
- `warranty.py` calculates expiration dates, days remaining, warranty status
  and dashboard priority. Expiration dates and statuses are derived values.
- `document_upload.py` and `document_view.py` handle uploads, listings and
  document access.
- `templates/` contains Jinja2 pages and shared partials. Start with
  `templates/base.html`, `static/css/style.css` and `static/js/main.js` for
  shared interface changes.
- `requirements.txt` lists dependencies. Root-level `conftest.py` sets up
  pytest, which collects `test_smoke_skeleton.py` and tests under `tests/`.

## Development Principles

- Prefer simple, reliable and maintainable solutions. Reuse existing helpers,
  templates and components. Avoid unnecessary dependencies and complexity.
- Preserve existing behavior unless explicitly instructed to change it.
  Keep changes limited to the assigned task.
- Maintain responsive layouts and accessibility.
- Check callers and coordinate changes to shared route paths, form field
  names, database columns and helper signatures as described in `TEAM_WORKFLOW.md`.

## Feature Freeze

Only the following work remains in the approved functional scope. Implement
only the assigned issue. Inclusion here does not authorize starting a task.

- **SCRUM-23** — Generate Transfer QR Code
- **SCRUM-24** — Accept Item Transfer
- **SCRUM-37** — Scan Purchase Receipt and Auto-Fill Purchase Details
- **SCRUM-44** — Enhance Brand Identity and Redesign User Experience
- **SCRUM-45** — Implement Recycle Bin and Restore Deleted Purchases
- **SCRUM-46** — Implement Smart Purchase Search, Filtering and Sorting
- **SCRUM-47** — Improve Document Management and Organization
- **SCRUM-48** — Conduct Final User Acceptance Testing

Do not independently add product features. Mobile applications, email
notifications, password recovery, return period tracking, dark mode, cloud
storage and duplicate document detection are outside the current scope.

## Security and Data Protection

- Respect the active Warranty Guard sandbox and permission profile. Never
  bypass restrictions or modify sandbox configuration. Explain why elevated
  permissions are necessary before requesting them.
- Do not inspect or modify existing user databases or uploaded documents.
  Leave `instance/`, `uploads/`, local database files, `.env` files, environment
  secrets and credentials untouched. Never delete user data during development
  or testing.
- Use temporary databases, temporary upload directories and synthetic files
  for automated tests.
- Preserve authentication, authorization, ownership verification, CSRF
  protection and input validation. Enforce ownership on the server for both
  purchases and their documents. Use the existing user-scoped queries.
- Obtain Product Owner approval before changing database schemas or
  introducing migrations.

## Git Workflow

- Verify the repository, current branch and working tree before changing
  source code. Work only on the branch explicitly designated by the Product
  Owner. Never modify `main` directly. If the branch is unclear or differs
  from the assignment, stop and clarify before editing.
- Do not switch branches, commit, push, merge, rebase, reset or perform
  destructive Git operations without explicit authorization. The branch
  commands in `TEAM_WORKFLOW.md` do not grant authorization.
- Preserve existing work and contributor attribution. Keep local environments,
  databases, uploads, personal receipts and secrets out of version control.
- Leave commits, pull requests, publication and final merges to the Product
  Owner. Include the Jira key in suggested commit messages and PR titles.

## Testing Requirements

The last confirmed stable baseline was **334 passing automated tests**.
Report the observed result of each run. The baseline is historical and may
change as coverage grows.

Inspect test isolation before running tests that may interact with storage.
Importing `app.py` creates the instance and upload directories and calls
`init_db()`. Root-level `conftest.py` redirects `database.DATABASE_PATH`
before collection. Verify that tests involving files also redirect
`app.config["UPLOAD_FOLDER"]` or pass a temporary upload path.

Run the complete suite from the repository root in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

- Add automated tests for new functionality. Cover relevant edge cases,
  invalid input and access control, including attempts to access another
  user's purchases or documents.
- Update existing tests only when requirements or legitimate implementation
  details change. Never weaken, remove, skip or manipulate tests to obtain a
  passing result.
- Report actual outcomes, including failures, skipped tests and any checks
  left unrun. Claim success only for checks that ran successfully.

## Development Workflow

For each assigned Jira issue, follow these steps.

1. Verify the repository, branch and working tree.
2. Inspect the relevant implementation and acceptance criteria.
3. Identify dependencies, shared contracts and potential regressions.
4. Implement the smallest complete solution that meets the acceptance criteria.
5. Add or update appropriate automated tests.
6. Verify isolation, run relevant tests, then run the complete suite.
7. Review the Git diff and any newly created files for unintended changes.
8. Report the implementation, test results, limitations and remaining risks.
9. Leave final acceptance and Git publication to the Product Owner.

## Definition of Done

A development task is ready for acceptance when all applicable acceptance
criteria are met, relevant automated tests are in place and the complete
suite passes. Existing functionality must be preserved, no known blocking
defects may remain, and changes must be ready for code review and manual
verification.

The Product Owner performs final acceptance, Git publication, merging and
Jira status updates.

## Reporting

After each implementation, report the following to the Product Owner in Russian.

- Summary of implemented functionality
- Files created and modified
- Important architectural decisions
- Actual automated test results
- Manual verification instructions
- Known limitations and remaining risks
- Suggested English commit message with the assigned Jira key

Only claim operations that actually occurred.
