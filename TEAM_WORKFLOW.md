# Team Collaboration & Branching Workflow (SCRUM-25)

## Repository
- **Single Private Repository:** `https://github.com/ArtemiiFedorov1984/warranty-guard`
- **Default Branch:** `main` (protected by team agreement: no direct commits after initial setup).

## Branching & Pull Request Rules
1. Always branch off the latest `main`:
   ```bash
   git switch main
   git pull origin main
   git switch -c <branch-name>
   ```
2. Use task-aligned branch names:
   - `setup/repository` (SCRUM-25 - Developer 1)
   - `setup/application` (SCRUM-26 - Developer 1)
   - `feature/database` (SCRUM-27 - Developer 3)
   - `feature/purchase-backend` (SCRUM-28 - Developer 3)
   - `feature/add-item-ui` (SCRUM-15 - Developer 2)
   - `feature/purchase-list` (SCRUM-16 - Developer 2)
   - `feature/warranty-calculation` (SCRUM-20 - Developer 4)
   - `feature/warranty-status` (SCRUM-21 - Developer 4)
   - `feature/document-upload` (SCRUM-18 - Developer 5)
   - `feature/document-view` (SCRUM-19 - Developer 5)
   - `integration/core-flow` (SCRUM-29 - Developer 1)
   - `test/core-flow` (SCRUM-30 - Developer 5)
3. Reference the Jira key in commit messages and Pull Request titles (e.g., `SCRUM-26: set up Flask skeleton`).
4. Request peer review before merging into `main`.

## Safety & Hygiene Rules
- **Never commit:** `.venv/`, `instance/`, `uploads/`, `*.sqlite3`, `*.db`, `.env`, or real personal receipts/secrets.
- **Coordinate shared contracts:** Do not alter route paths, HTML form `name` attributes, database column names, or helper signatures without notifying affected teammates.
