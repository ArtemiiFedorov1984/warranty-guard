# Warranty Guard

Warranty Guard is a local, server-rendered Flask + SQLite web application for managing important purchases, warranty expiration dates, and supporting receipt documents.

> **Scope Notice:** This Sprint 1 release is a local single-user prototype without user authentication. Do not deploy publicly or store sensitive personal documents.

## Tech Stack
- **Backend:** Python 3, Flask, Jinja2
- **Database:** SQLite (`instance/warranty_guard.sqlite3`, auto-created locally at runtime)
- **Frontend:** Server-rendered HTML5, responsive CSS (`static/css/style.css`), minimal JavaScript
- **Testing:** `pytest`

## Prerequisites
- Python 3.10+ installed locally
- Git access to `https://github.com/ArtemiiFedorov1984/warranty-guard`

## Quick Start (Clean Setup)

1. **Clone the repository and enter the project folder:**
   ```bash
   git clone https://github.com/ArtemiiFedorov1984/warranty-guard.git
   cd warranty-guard
   ```

2. **Create and activate a virtual environment:**
   - **macOS / Linux:**
     ```bash
     python3 -m venv .venv
     source .venv/bin/activate
     ```
   - **Windows (PowerShell):**
     ```powershell
     py -m venv .venv
     .venv\Scripts\Activate.ps1
     ```

3. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

4. **Run the automated checks:**
   ```bash
   python -m pytest -q
   ```

5. **Start the Flask development server:**
   ```bash
   flask --app app run
   ```

6. **Verify in your browser or terminal:**
   - Dashboard: `http://127.0.0.1:5000/`
   - Health check: `http://127.0.0.1:5000/health` (returns `{"status": "ok"}`)

## Shared Architecture & Team Workflow
- **Team Blueprint & Contracts:** See `Technical Architecture/Warranty_Guard_Team_Blueprint_EN.pdf` and `Tasks/Warranty_Guard_12_Task_Developer_Handbook.pdf` in the team delivery pack.
- **Git & PR Rules:** See [`docs/TEAM_WORKFLOW.md`](docs/TEAM_WORKFLOW.md). Never commit `.venv/`, `instance/`, `uploads/`, `*.sqlite3`, `*.db`, or secrets.
