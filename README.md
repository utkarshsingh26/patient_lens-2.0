# patient_lens-2.0

Project scaffold for answering questions about patient records and viewing body avatars over time.

```text
backend/
  app/
    ingestion/          # Report and scan ingestion
    qa/                 # LangChain retrieval and question answering
    avatars/            # Avatar generation and timeline data
frontend/
  src/
    components/        # Shared React components
    features/
      qa/              # Patient question-and-answer interface
      avatar-timeline/ # Horizontally scrollable avatar timeline
patient_data/
  reports/             # Local patient reports
  scans/               # Local patient scans
```

Git ignores local files under `patient_data/` by default. Use synthetic or de-identified files while developing.

## Run the patient dashboard locally

Run `npm.cmd ci` at the repository root to install the Neon tooling and Realtime SDK. Keep the credentials that `neon deploy` pulls in the Git-ignored `.env.local` at the repository root.
From the repository root, set up the backend and start it in one terminal.

```powershell
cd backend
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
.venv/Scripts/python.exe -m app.migrate
.venv/Scripts/python.exe -m uvicorn app.main:app
```

In a second terminal, start the frontend from the repository root.

```powershell
cd frontend
npm.cmd install
npm.cmd run dev
```

Open `http://localhost:5173` and sign in with a Neon Auth account. FastAPI validates Neon Auth JWTs and scopes patient reads and writes to the signed-in account. PDF scans and PDF or DOCX reports go to their private `scans` and `reports` buckets under keys like `42-2026-12-08-1`. Files with numeric filename suffixes throughout the batch are sorted by those numbers. Other batches use selection order. Numbering continues per patient, bucket, and Phoenix calendar day. A single optional profile picture goes to the private `pictures` bucket under the key `id-first_name-last_name`. The dashboard uses Neon Realtime to refresh the signed-in account's patient list.

On localhost, leaving both login fields blank opens the temporary Utkarsh Singh demo view. It shows records created by that view and earlier demo records assigned to Utkarsh Singh. Login loads the patient cards from `GET /api/patients`.
