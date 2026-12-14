import asyncio
import json
import logging
import os
import re
import subprocess
from datetime import datetime
from pathlib import PurePath
from typing import Annotated, Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import boto3
import psycopg
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from PIL import Image, UnidentifiedImageError
from pillow_heif import register_heif_opener
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, FiniteFloat

from .auth import UserID, patient_scope
from .database import ROOT, connect
from .qa.patient_chat import ChatUnavailable, answer_from_reports, answer_question, classify_intent
from .qa.answer_review import extract_organ_findings, get_review, score_answer, select_answer_evidence, store_review
from .qa.chat_history import append_chat_turn, load_chat_history, save_chat_rating
from .ingestion.embeddings import EmbeddingError
from .ingestion.extraction import ExtractionError, extract_report, identify_report
from .ingestion.pipeline import process_report

router = APIRouter(prefix="/api")
logger = logging.getLogger(__name__)
register_heif_opener()
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
PROFILE_TYPES = {
    "JPEG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif",
    "WEBP": "image/webp", "AVIF": "image/avif", "BMP": "image/bmp",
    "TIFF": "image/tiff", "ICO": "image/vnd.microsoft.icon", "HEIF": "image/heif",
}
DOCUMENT_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
UPLOAD_TIME_ZONE = ZoneInfo("America/Phoenix")


def check_upload_size(file: UploadFile):
    if file.size is None or not 0 < file.size <= MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Files must be between 1 byte and 20 MB.")


def object_storage():
    return boto3.client(
        "s3", endpoint_url=os.environ["AWS_ENDPOINT_URL_S3"],
        region_name=os.environ["AWS_REGION"],
        config=Config(signature_version="s3v4", connect_timeout=5, read_timeout=20),
    )


def store_upload(bucket: str, key: str, file: UploadFile, content_type: str):
    try:
        object_storage().put_object(
            Bucket=bucket, Key=key, Body=file.file, ContentLength=file.size,
            ContentType=content_type,
        )
    except (BotoCoreError, ClientError):
        raise HTTPException(502, "Could not save the file.") from None


def patient_name(patient_id: int, user_id: str) -> tuple[str, str]:
    scope, owner = patient_scope(user_id)
    with connect() as db:
        row = db.execute(
            f"SELECT first_name, last_name FROM public.patients WHERE id = %s AND {scope}",
            (patient_id, owner),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Patient not found.")
    return row


def picture_key(patient_id: int, first_name: str, last_name: str) -> str:
    first, last = (re.sub(r"[^\w-]+", "-", name).strip("-") or "_" for name in (first_name, last_name))
    return f"{patient_id}-{first}-{last}"


@router.get("/patients/{patient_id}/profile-picture")
def get_profile_picture(patient_id: int, user_id: UserID):
    key = picture_key(patient_id, *patient_name(patient_id, user_id))
    try:
        obj = object_storage().get_object(Bucket="pictures", Key=key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in {"NoSuchKey", "404", "NotFound"}:
            raise HTTPException(404, "No profile picture.") from None
        raise HTTPException(502, "Could not load the profile picture.") from None
    except BotoCoreError:
        raise HTTPException(502, "Could not load the profile picture.") from None

    def chunks():
        body = obj["Body"]
        try:
            yield from body.iter_chunks()
        finally:
            body.close()

    return StreamingResponse(chunks(), media_type=obj["ContentType"],
                             headers={"Cache-Control": "private, no-store"})


ProfilePicture = Annotated[list[UploadFile], File(min_length=1, max_length=1)]


def save_profile_picture(patient_id: int, picture: UploadFile, user_id: str):
    check_upload_size(picture)
    first_name, last_name = patient_name(patient_id, user_id)
    try:
        with Image.open(picture.file, formats=list(PROFILE_TYPES)) as image:
            content_type = PROFILE_TYPES[image.format]
            image.verify()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise HTTPException(415, "Select a valid profile image.") from None

    picture.file.seek(0)
    key = picture_key(patient_id, first_name, last_name)
    store_upload("pictures", key, picture, content_type)
    return {"key": key}


@router.post("/patients/{patient_id}/upload_profile_picture", status_code=201)
def upload_profile_picture(patient_id: int, file: ProfilePicture, user_id: UserID):
    return save_profile_picture(patient_id, file[0], user_id)


@router.put("/patients/{patient_id}/profile-picture", operation_id="edit_profile_picture")
def edit_profile_picture(patient_id: int, file: ProfilePicture, user_id: UserID):
    return save_profile_picture(patient_id, file[0], user_id)


def document_type(file: UploadFile, bucket: str) -> str:
    check_upload_size(file)
    if bucket == "reports":
        try:
            return DOCUMENT_TYPES["." + identify_report(file.file)]
        except ExtractionError as exc:
            raise HTTPException(415, str(exc)) from None
    extension = PurePath(file.filename or "").suffix.lower()
    if extension == ".pdf":
        valid = file.file.read(1024).lstrip().startswith(b"%PDF-")
    else:
        valid = False
    if not valid:
        raise HTTPException(415, "Scans must be valid PDF files.")
    file.file.seek(0)
    return DOCUMENT_TYPES[extension]


def insert_report(db, patient_id: int, key: str, content_type: str, uploaded_on: datetime):
    report_id = uuid4()
    file_type = "pdf" if content_type == DOCUMENT_TYPES[".pdf"] else "docx"
    db.execute(
        """INSERT INTO public.reports (id, patient_id, file_name, file_type, storage_key, uploaded_on)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (report_id, patient_id, key, file_type, key, uploaded_on),
    )
    return {
        "report_id": str(report_id), "patient_id": patient_id, "file_name": key,
        "file_type": file_type, "storage_key": key, "uploaded_on": uploaded_on.isoformat(),
    }


def remove_uncommitted_reports(client, prefix: str, saved: list[dict]) -> list[dict]:
    # A lost connection during commit can hide a successful commit. Confirm it before deleting blobs.
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"reports/{prefix}",))
        committed_ids = {
            str(row[0]) for row in db.execute(
                "SELECT id FROM public.reports WHERE id = ANY(%s::uuid[])",
                ([report["report_id"] for report in saved],),
            ).fetchall()
        }
        for report in saved:
            if report["report_id"] not in committed_ids:
                client.delete_object(Bucket="reports", Key=report["storage_key"])
    return [report for report in saved if report["report_id"] in committed_ids]


def create_documents(
    patient_id: int, bucket: str, files: list[UploadFile], user_id: str, *, rejected: list[dict] | None = None,
):
    patient_name(patient_id, user_id)
    documents = []
    for file in files:
        try:
            documents.append((file, document_type(file, bucket)))
        except HTTPException as exc:
            if rejected is None:
                raise
            rejected.append({
                "original_filename": file.filename, "status_code": exc.status_code,
                "processing": {"status": "rejected", "stage": "validation", "error": exc.detail,
                               "retryable": False},
            })
    if not documents:
        raise HTTPException(rejected[0]["status_code"], {"message": "No reports were accepted.", "rejected": rejected})

    numbers = [re.search(r"([0-9]+)$", PurePath(file.filename or "").stem) for file, _ in documents]
    if all(numbers):
        # Compare digit strings by numeric value without converting untrusted names to integers.
        def suffix_order(item):
            digits = item[0][1].lstrip("0")
            return len(digits), digits

        documents = [document for _, document in sorted(zip(numbers, documents), key=suffix_order)]

    uploaded_on = datetime.now(UPLOAD_TIME_ZONE).replace(tzinfo=None)
    prefix = f"{patient_id}-{uploaded_on.date().isoformat()}-"
    saved = []
    stored_reports = []
    failed_uploads = []
    failed = False
    try:
        client = object_storage()
        with connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{bucket}/{prefix}",))
            pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
            last_number = 0
            for page in pages:
                for obj in page.get("Contents", []):
                    suffix = obj["Key"].removeprefix(prefix)
                    if suffix.isascii() and suffix.isdecimal() and len(suffix) <= 18:
                        last_number = max(last_number, int(suffix))

            for number, (file, content_type) in enumerate(documents, start=last_number + 1):
                key = f"{prefix}{number}"
                try:
                    with db.transaction():
                        receipt = (
                            insert_report(db, patient_id, key, content_type, uploaded_on)
                            if bucket == "reports" else {"key": key, "filename": file.filename}
                        )
                        client.put_object(
                            Bucket=bucket, Key=key, Body=file.file, ContentLength=file.size,
                            ContentType=content_type,
                        )
                        if bucket == "reports":
                            stored_reports.append(receipt)
                except (BotoCoreError, ClientError, psycopg.Error) as exc:
                    logger.error("%s upload failed (%s)", bucket, type(exc).__name__)
                    failed = True
                    if bucket == "reports":
                        failed_uploads.append({
                            "original_filename": file.filename,
                            "processing": {"status": "failed", "stage": "upload",
                                           "error": "Could not save the report.", "retryable": False},
                        })
                        continue
                    break
                saved.append(receipt)
    except (BotoCoreError, ClientError, psycopg.Error, RuntimeError) as exc:
        logger.error("%s upload transaction failed (%s)", bucket, type(exc).__name__)
        failed = True
    if failed:
        if stored_reports:
            try:
                saved = remove_uncommitted_reports(client, prefix, stored_reports)
            except (BotoCoreError, ClientError, psycopg.Error, RuntimeError):
                logger.error("Could not reconcile report uploads after a database failure")
                raise HTTPException(502, "Could not confirm which reports were saved.") from None
        detail = {"message": f"Could not finish uploading {bucket}.", "uploaded": saved}
        if failed_uploads:
            detail["failed_uploads"] = failed_uploads
        raise HTTPException(502, detail)
    return saved


DocumentBatch = Annotated[list[UploadFile], File(min_length=1)]


def read_report_blob(key: str) -> bytes:
    response = object_storage().get_object(Bucket="reports", Key=key)
    body = response["Body"]
    try:
        data = body.read(MAX_UPLOAD_BYTES + 1)
    finally:
        body.close()
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("Saved report exceeds upload size limit.")
    return data


def index_saved_reports(reports: list[dict]):
    for report in reports:
        report["processing"] = process_report(
            UUID(report["report_id"]), lambda: read_report_blob(report["storage_key"]),
        )


@router.post("/patients/{patient_id}/reports", status_code=201, operation_id="create_reports")
def create_reports(patient_id: int, files: DocumentBatch, user_id: UserID):
    rejected = []
    try:
        reports = create_documents(patient_id, "reports", files, user_id, rejected=rejected)
    except HTTPException as exc:
        if exc.status_code == 502 and isinstance(exc.detail, dict):
            index_saved_reports(exc.detail["uploaded"])
            if rejected:
                exc.detail["rejected"] = rejected
        raise
    index_saved_reports(reports)
    return reports + rejected


class PatientQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class AvatarPoint(BaseModel):
    id: str = Field(min_length=1, max_length=320)
    position: tuple[FiniteFloat, FiniteFloat, FiniteFloat]
    label: str = Field(min_length=1, max_length=200)
    note: str = Field(max_length=520)
    anatomy_key: str | None = Field(default=None, max_length=100)
    source: Literal["report", "manual"] = "manual"
    report_id: UUID | None = None
    chunk_id: UUID | None = None


class AvatarSnapshot(BaseModel):
    model_key: Literal["anatomy-female", "anatomy-male"]
    model_version: Literal["v1"]
    points: list[AvatarPoint] = Field(max_length=300)


@router.post("/patients/{patient_id}/avatar-snapshots", status_code=201)
def save_avatar_snapshot(patient_id: int, payload: AvatarSnapshot, user_id: UserID):
    patient_name(patient_id, user_id)
    with connect() as db:
        row = db.execute(
            """INSERT INTO public.patient_avatar_snapshots
               (patient_id, observed_at, model_key, model_version, points)
               VALUES (%s, now(), %s, %s, %s)
               RETURNING id, created_at""",
            (patient_id, payload.model_key, payload.model_version,
             Jsonb([point.model_dump(mode="json", exclude_none=True) for point in payload.points])),
        ).fetchone()
    return {"id": row[0], "created_at": row[1]}


@router.get("/patients/{patient_id}/avatar-snapshots")
def get_avatar_snapshots(patient_id: int, user_id: UserID):
    patient_name(patient_id, user_id)
    with connect() as db:
        rows = db.execute(
            """SELECT id, model_key, model_version, points, created_at
               FROM public.patient_avatar_snapshots WHERE patient_id = %s
               ORDER BY created_at ASC, id ASC""",
            (patient_id,),
        ).fetchall()
    return [
        {"id": id, "model_key": model, "model_version": version, "points": points, "created_at": created_at}
        for id, model, version, points, created_at in rows
    ]


@router.get("/patients/{patient_id}/chat")
def get_patient_chat(patient_id: int, user_id: UserID):
    try:
        patient_name(patient_id, user_id)
        return {"chat_history": load_chat_history(patient_id)}
    except (psycopg.Error, RuntimeError):
        raise HTTPException(503, "Could not load saved chat history.") from None


@router.post("/patients/{patient_id}/chat")
def chat_with_patient(patient_id: int, payload: PatientQuestion, user_id: UserID):
    question = payload.question.strip()
    if not question:
        raise HTTPException(422, "Enter a question.")
    try:
        first_name, last_name = patient_name(patient_id, user_id)
        intent = classify_intent(question)
        if intent == "vertical":
            answer, chunks = answer_from_reports(patient_id, user_id, question)
        else:
            answer = answer_question(question)
            chunks = []
        review_id = store_review(patient_id, user_id, {
            "question": question, "intent": intent, "report_excerpts": chunks, "answer": answer,
        })
        append_chat_turn(patient_id, f"{first_name} {last_name}", question, answer, review_id)
        return {"answer": answer, "intent": intent, "review_id": review_id}
    except ChatUnavailable as exc:
        raise HTTPException(503, str(exc)) from None
    except EmbeddingError:
        raise HTTPException(503, "Could not search the patient’s reports. Please try again.") from None
    except (psycopg.Error, RuntimeError, ValueError):
        raise HTTPException(503, "Patient chat is temporarily unavailable.") from None


@router.post("/patients/{patient_id}/chat/reviews/{review_id}")
def review_patient_answer(patient_id: int, review_id: UUID, user_id: UserID):
    context = get_review(review_id, patient_id, user_id)
    if context is None:
        raise HTTPException(404, "This answer is no longer available to check.")
    try:
        rating = score_answer(context)
        if not save_chat_rating(patient_id, review_id, rating):
            raise HTTPException(404, "Could not find the saved chat answer.")
        return rating
    except ChatUnavailable as exc:
        raise HTTPException(503, str(exc)) from None
    except (psycopg.Error, RuntimeError):
        raise HTTPException(503, "Could not save the answer score.") from None


@router.post("/patients/{patient_id}/chat/reviews/{review_id}/findings")
def review_patient_findings(patient_id: int, review_id: UUID, user_id: UserID):
    context = get_review(review_id, patient_id, user_id)
    if context is None:
        raise HTTPException(404, "This answer is no longer available to check.")
    try:
        return {"organ_findings": extract_organ_findings(context)}
    except ChatUnavailable as exc:
        raise HTTPException(503, str(exc)) from None


@router.post("/patients/{patient_id}/chat/reviews/{review_id}/evidence")
def review_patient_evidence(patient_id: int, review_id: UUID, user_id: UserID):
    context = get_review(review_id, patient_id, user_id)
    if context is None:
        raise HTTPException(404, "This answer is no longer available to check.")
    try:
        return {"chunk_ids": select_answer_evidence(context)}
    except ChatUnavailable as exc:
        raise HTTPException(503, str(exc)) from None


@router.get("/patients/{patient_id}/report-evidence")
def list_report_evidence(patient_id: int, user_id: UserID, offset: int = 0):
    if offset < 0:
        raise HTTPException(422, "Offset must be nonnegative.")
    patient_name(patient_id, user_id)
    page_size = 3
    with connect() as db:
        rows = db.execute(
            """SELECT id, file_name FROM public.reports WHERE patient_id = %s
               ORDER BY uploaded_on DESC, id DESC LIMIT %s OFFSET %s""",
            (patient_id, page_size + 1, offset),
        ).fetchall()
        reports = {
            id: {"report_id": str(id), "file_name": name, "chunks": []}
            for id, name in rows[:page_size]
        }
        if reports:
            for report_id, chunk_id, page, text in db.execute(
                """SELECT report_id, id, page_number, chunk_text FROM public.report_chunks
                   WHERE report_id = ANY(%s) ORDER BY report_id, chunk_index""",
                (list(reports),),
            ):
                reports[report_id]["chunks"].append({"chunk_id": str(chunk_id), "page": page, "text": text})
    return {"reports": list(reports.values()), "next_offset": offset + page_size if len(rows) > page_size else None}


@router.get("/patients/{patient_id}/reports", operation_id="get_patient_reports")
def get_patient_reports(patient_id: int, user_id: UserID):
    patient_name(patient_id, user_id)
    with connect() as db:
        rows = db.execute(
            """SELECT id, file_name, file_type, uploaded_on
               FROM public.reports WHERE patient_id = %s
               ORDER BY uploaded_on DESC, file_name""",
            (patient_id,),
        ).fetchall()
    return [
        {"report_id": str(id), "file_name": name, "file_type": kind, "uploaded_on": uploaded_on}
        for id, name, kind, uploaded_on in rows
    ]


@router.get("/patients/{patient_id}/reports/{report_id}/text", operation_id="get_report_text")
def get_report_text(patient_id: int, report_id: UUID, user_id: UserID):
    patient_name(patient_id, user_id)
    with connect() as db:
        row = db.execute(
            "SELECT storage_key FROM public.reports WHERE id = %s AND patient_id = %s",
            (report_id, patient_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Report not found.")
    try:
        _, pages = extract_report(read_report_blob(row[0]))
    except ExtractionError as exc:
        raise HTTPException(422, str(exc)) from None
    except (ClientError, BotoCoreError, ValueError):
        raise HTTPException(502, "Could not read the saved report.") from None
    return {"report_id": str(report_id), "pages": pages}


@router.post("/patients/{patient_id}/reports/{report_id}/retry-ingestion")
def retry_report_ingestion(patient_id: int, report_id: UUID, user_id: UserID):
    patient_name(patient_id, user_id)
    with connect() as db:
        row = db.execute(
            "SELECT storage_key FROM public.reports WHERE id = %s AND patient_id = %s",
            (report_id, patient_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Report not found.")
    return {"report_id": str(report_id), "processing": process_report(report_id, lambda: read_report_blob(row[0]))}


@router.post("/patients/{patient_id}/scans", status_code=201, operation_id="create_scans")
def create_scans(patient_id: int, files: DocumentBatch, user_id: UserID):
    return create_documents(patient_id, "scans", files, user_id)


@router.post("/patients/{patient_id}/files/{kind}", status_code=201)
def upload_patient_file(patient_id: int, kind: str, file: UploadFile, user_id: UserID):
    if kind not in {"scans", "reports"}:
        raise HTTPException(404, "Unknown attachment type.")
    if kind == "reports":
        report = create_reports(patient_id, [file], user_id)[0]
        return {"key": report["storage_key"], "report_id": report["report_id"], "processing": report["processing"]}
    document = create_documents(patient_id, kind, [file], user_id)[0]
    return {"key": document["key"]}


@router.get("/functions/hello")
def call_function(user_id: UserID):
    suffix = os.environ["NEON_FUNCTION_HOST_SUFFIX"]
    branch = os.environ["NEON_BRANCH_ID"]
    host = f"{branch}-hello.{suffix.lstrip('.')}"
    try:
        with urlopen(f"https://{host}/", timeout=15) as response:
            return {"message": response.read(256).decode()}
    except (HTTPError, URLError):
        raise HTTPException(502, "Neon Functions is unavailable.") from None


class GatewayQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


@router.post("/ai/ask")
def ask_gateway(payload: GatewayQuestion, user_id: UserID):
    base = os.environ["NEON_AI_GATEWAY_BASE_URL"].rstrip("/") + "/v1"
    headers = {"Authorization": f"Bearer {os.environ['NEON_AI_GATEWAY_TOKEN']}",
               "Content-Type": "application/json"}
    try:
        with urlopen(Request(f"{base}/models", headers=headers), timeout=15) as response:
            models = json.load(response)["data"]
        if not models:
            raise HTTPException(503, "Neon AI Gateway has no available models. Check the project's credits.")
        request = Request(
            f"{base}/chat/completions", headers=headers,
            data=json.dumps({
                "model": os.getenv("NEON_AI_MODEL", "gpt-5-mini"),
                "messages": [{"role": "user", "content": payload.question}],
            }).encode(),
        )
        with urlopen(request, timeout=45) as response:
            return {"answer": json.load(response)["choices"][0]["message"]["content"]}
    except HTTPError as exc:
        body = exc.read(2048).decode(errors="replace").lower()
        if exc.code == 402 or (exc.code == 403 and any(
            term in body for term in ("credit", "billing", "balance")
        )):
            raise HTTPException(503, "Neon AI Gateway requires credits.") from None
        raise HTTPException(502, f"Neon AI Gateway returned HTTP {exc.code}.") from None
    except (URLError, TimeoutError, ValueError, KeyError, IndexError):
        raise HTTPException(502, "Neon AI Gateway is unavailable.") from None


@router.get("/patients/events")
async def patient_events(user_id: UserID):
    scope, owner = patient_scope(user_id)
    query = (
        f"SELECT id, first_name, last_name, age, sex, email, phone_number "
        f"FROM public.patients WHERE {scope.replace('%s', '$1')} ORDER BY id"
    )
    env = {key: os.environ[key] for key in ("NEON_REALTIME_URL", "NEON_REALTIME_SECRET", "DATABASE_URL")}
    for key in ("PATH", "SystemRoot", "TEMP"):
        if key in os.environ:
            env[key] = os.environ[key]
    try:
        process = subprocess.Popen(
            ["node", str(ROOT / "backend" / "realtime.mjs"), query, owner],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        raise HTTPException(502, "Neon Realtime did not start.") from None

    async def stop():
        if process.poll() is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await asyncio.to_thread(process.wait)
        process.stdout.close()

    try:
        first_event = await asyncio.wait_for(asyncio.to_thread(process.stdout.readline), timeout=20)
        if first_event.strip() != b"patients":
            raise HTTPException(502, "Neon Realtime did not start.")
    except TimeoutError:
        await stop()
        raise HTTPException(502, "Neon Realtime did not start.") from None
    except (HTTPException, asyncio.CancelledError):
        await stop()
        raise

    async def events():
        try:
            yield "data: patients\n\n"
            async with asyncio.timeout(240):
                while line := await asyncio.to_thread(process.stdout.readline):
                    if line.strip() == b"patients":
                        yield "data: patients\n\n"
        except TimeoutError:
            return
        finally:
            await stop()

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
