import logging
import os
from typing import Annotated, Literal

import psycopg
from fastapi import FastAPI, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from .database import connect
from .auth import UserID, create_demo_token, patient_scope
from .services import router as service_router

app = FastAPI(title="PatientLens API")
app.include_router(service_router)
logger = logging.getLogger(__name__)

Name = Annotated[str, Field(min_length=1, max_length=100)]
PhoneNumber = Annotated[str, Field(min_length=1, max_length=20)]


class PatientCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    first_name: Name
    last_name: Name
    age: Annotated[int, Field(strict=True, ge=0, le=2147483647)]
    sex: Literal["Male", "Female"]
    email: EmailStr
    phone_number: PhoneNumber
    assigned_doctor: Name = "Utkarsh Singh"


class PatientCreated(BaseModel):
    id: str


class PatientDetailsEdit(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    email: EmailStr | None = None
    phone_number: PhoneNumber | None = None


@app.get("/api/auth/config")
def auth_config():
    return {"url": os.environ["NEON_AUTH_BASE_URL"]}


@app.post("/api/auth/demo")
def start_demo(request: Request):
    return {"token": create_demo_token(request)}


@app.get("/api/patients", operation_id="get_patients")
def get_patients(user_id: UserID):
    scope, owner = patient_scope(user_id)
    try:
        with connect() as connection:
            rows = connection.execute(
                f"""SELECT id, first_name, last_name, age, sex, email, phone_number
                    FROM public.patients WHERE {scope} ORDER BY id DESC""",
                (owner,),
            ).fetchall()
    except (psycopg.Error, RuntimeError) as exc:
        logger.error("Patient list failed (%s)", type(exc).__name__)
        raise HTTPException(503, "Could not load patients.") from exc
    return [
        {"id": str(id), "name": f"{first} {last}", "age": age,
         "sex": {"M": "Male", "F": "Female"}[sex], "email": email, "phone_number": phone}
        for id, first, last, age, sex, email, phone in rows
    ]


@app.get("/api/patients/{patient_id}", operation_id="get_patient_information")
def get_patient_information(patient_id: int, user_id: UserID):
    scope, owner = patient_scope(user_id)
    try:
        with connect() as connection:
            row = connection.execute(
                f"""SELECT first_name, last_name, age, sex, email, phone_number, assigned_doctor
                    FROM public.patients WHERE id = %s AND {scope}""",
                (patient_id, owner),
            ).fetchone()
    except (psycopg.Error, RuntimeError) as exc:
        logger.error("Patient details lookup failed (%s)", type(exc).__name__)
        raise HTTPException(503, "Could not load the patient information.") from exc
    if row is None:
        raise HTTPException(404, "Patient not found.")
    first, last, age, sex, email, phone, doctor = row
    return {"id": str(patient_id), "name": f"{first} {last}", "age": age,
            "sex": {"M": "Male", "F": "Female"}[sex], "email": email,
            "phone_number": phone, "assigned_doctor": doctor}


@app.patch("/api/patients/{patient_id}", operation_id="edit_patient_details")
def edit_patient_details(patient_id: int, details: PatientDetailsEdit, user_id: UserID):
    if details.email is None and details.phone_number is None:
        raise HTTPException(422, "Please select one or more things to edit.")

    scope, owner = patient_scope(user_id)
    try:
        with connect() as connection:
            row = connection.execute(
                f"""UPDATE public.patients
                    SET email = COALESCE(%s, email), phone_number = COALESCE(%s, phone_number)
                    WHERE id = %s AND {scope}
                    RETURNING email, phone_number""",
                (details.email, details.phone_number, patient_id, owner),
            ).fetchone()
    except (psycopg.Error, RuntimeError) as exc:
        logger.error("Patient contact update failed (%s)", type(exc).__name__)
        raise HTTPException(503, "Could not update the patient details.") from exc

    if row is None:
        raise HTTPException(404, "Patient not found.")
    return {"email": row[0], "phone_number": row[1]}


@app.post("/api/patients", status_code=status.HTTP_201_CREATED)
def create_patient(patient: PatientCreate, user_id: UserID) -> PatientCreated:
    try:
        values = patient.model_dump()
        values["sex"] = patient.sex[0]
        values["owner_id"] = user_id
        with connect() as connection:
            row = connection.execute(
                """
                INSERT INTO public.patients
                    (first_name, last_name, age, sex, email, phone_number, assigned_doctor, created_on, owner_id)
                VALUES
                    (%(first_name)s, %(last_name)s, %(age)s, %(sex)s, %(email)s,
                     %(phone_number)s, %(assigned_doctor)s, CURRENT_TIMESTAMP AT TIME ZONE 'UTC', %(owner_id)s)
                RETURNING id
                """,
                values,
            ).fetchone()
    except (psycopg.Error, RuntimeError) as exc:
        logger.error("Patient insert failed (%s)", type(exc).__name__)
        raise HTTPException(503, "Could not save the patient. Please try again.") from exc

    if row is None:
        raise HTTPException(500, "The database did not return a patient ID.")
    return PatientCreated(id=str(row[0]))
