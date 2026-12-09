import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")
load_dotenv(ROOT / ".env.local")


def connect(variable: str = "DATABASE_URL"):
    url = os.getenv(variable)
    if not url:
        raise RuntimeError(f"{variable} is required")
    return psycopg.connect(url, connect_timeout=10)
