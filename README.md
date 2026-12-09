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

Each successful report upload also inserts a row into Neon’s `public.reports` table. The API returns the report UUID, patient ID, generated filename, file type, bucket-relative storage key, and upload timestamp in Phoenix local time.

## Test report ingestion with synthetic documents

Use the ingestion settings in [`.env.example`](.env.example) and keep your existing Neon connection settings. Remove any old report embedding model or dimension overrides from `.env.local`, or update them to `nomic-embed-text:v1.5` and `768`. Start the Ollama desktop app or run `ollama serve` if it isn't already serving `http://localhost:11434`. Embedding requests run locally, and the bundled tokenizer works offline. [Nomic tokenizer source, Apache 2.0](https://huggingface.co/nomic-ai/nomic-embed-text-v1.5/blob/e9b6763023c676ca8431644204f50c2b100d9aab/tokenizer.json)

From the repository root, install dependencies and run the tests.

```powershell
cd backend
.venv/Scripts/python.exe -m pip install -r requirements.txt
.venv/Scripts/python.exe -m unittest discover -s tests -v
$env:RUN_NEON_INGESTION_TESTS = '1'
$env:RUN_OLLAMA_INGESTION_TESTS = '1'
.venv/Scripts/python.exe -m unittest discover -s tests -v
Remove-Item Env:RUN_OLLAMA_INGESTION_TESTS
Remove-Item Env:RUN_NEON_INGESTION_TESTS
```

The optional integration test uses the configured Neon database and storage bucket with synthetic records. It calls Ollama when both flags are set, or mocks embeddings when only the Neon flag is set. It removes its fixtures after the test.

For a manual smoke test, start FastAPI and the frontend as above. Create a synthetic patient and use Add Patient or Edit Patient to upload a text-based PDF or DOCX containing fictional findings. To inspect the response directly, use [FastAPI docs](http://127.0.0.1:8000/docs) and submit files as multipart `files` to `POST /api/patients/{patient_id}/reports` with an authorized bearer token. The response adds `processing.status` and `chunk_count` for indexed reports. Failures include a stage and a message. Image-only PDFs need OCR before indexing.

Verify the vector dimensions and source page using the returned report UUID in the Neon SQL editor.

```sql
SELECT chunk_index, page_number, vector_dims(embedding)
FROM public.report_chunks
WHERE report_id = '<synthetic report UUID>'
ORDER BY chunk_index;
```

To retry a saved report after a temporary failure, call `POST /api/patients/{patient_id}/reports/{report_id}/retry-ingestion` with the same authorization. It reads the saved blob and atomically updates the existing chunk positions. Use the same endpoint to regenerate any legacy vectors before using them in Nomic search. For a short PDF spanning several pages, the single chunk records its first source page.
