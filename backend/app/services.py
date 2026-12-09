import asyncio
import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import PurePath
from typing import Annotated
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

import boto3
import psycopg
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from PIL import Image, UnidentifiedImageError
from pillow_heif import register_heif_opener
from pydantic import BaseModel, Field

from .auth import UserID, patient_scope
from .database import ROOT, connect

router = APIRouter(prefix="/api")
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
    extension = PurePath(file.filename or "").suffix.lower()
    if extension == ".pdf":
        valid = file.file.read(1024).lstrip().startswith(b"%PDF-")
    elif extension == ".docx" and bucket == "reports":
        try:
            with ZipFile(file.file) as archive:
                valid = {"[Content_Types].xml", "word/document.xml"} <= set(archive.namelist())
        except (BadZipFile, OSError, ValueError):
            valid = False
    else:
        valid = False
    if not valid:
        supported = "PDF or DOCX" if bucket == "reports" else "PDF"
        raise HTTPException(415, f"{bucket.capitalize()} must be valid {supported} files.")
    file.file.seek(0)
    return DOCUMENT_TYPES[extension]


def create_documents(patient_id: int, bucket: str, files: list[UploadFile], user_id: str):
    patient_name(patient_id, user_id)
    documents = [(file, document_type(file, bucket)) for file in files]
    numbers = [re.search(r"([0-9]+)$", PurePath(file.filename or "").stem) for file in files]
    if all(numbers):
        # Compare digit strings by numeric value without converting untrusted names to integers.
        def suffix_order(item):
            digits = item[0][1].lstrip("0")
            return len(digits), digits

        documents = [document for _, document in sorted(zip(numbers, documents), key=suffix_order)]

    prefix = f"{patient_id}-{datetime.now(UPLOAD_TIME_ZONE).date().isoformat()}-"
    saved = []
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
                client.put_object(
                    Bucket=bucket, Key=key, Body=file.file, ContentLength=file.size,
                    ContentType=content_type,
                )
                saved.append({"key": key, "filename": file.filename})
    except (BotoCoreError, ClientError, psycopg.Error, RuntimeError):
        raise HTTPException(502, {"message": f"Could not finish uploading {bucket}.", "uploaded": saved}) from None
    return saved


DocumentBatch = Annotated[list[UploadFile], File(min_length=1)]


@router.post("/patients/{patient_id}/reports", status_code=201, operation_id="create_reports")
def create_reports(patient_id: int, files: DocumentBatch, user_id: UserID):
    return create_documents(patient_id, "reports", files, user_id)


@router.post("/patients/{patient_id}/scans", status_code=201, operation_id="create_scans")
def create_scans(patient_id: int, files: DocumentBatch, user_id: UserID):
    return create_documents(patient_id, "scans", files, user_id)


@router.post("/patients/{patient_id}/files/{kind}", status_code=201)
def upload_patient_file(patient_id: int, kind: str, file: UploadFile, user_id: UserID):
    if kind not in {"scans", "reports"}:
        raise HTTPException(404, "Unknown attachment type.")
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
