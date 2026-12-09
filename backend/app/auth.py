import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from secrets import token_urlsafe
from typing import Annotated
from urllib.parse import urlsplit

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

bearer = HTTPBearer(auto_error=False)
demo_signing_key = token_urlsafe(48)
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEMO_DOCTOR_ID = "demo:utkarsh-singh"


def require_local_demo(request: Request):
    if not (
        request.client and request.client.host in LOCAL_HOSTS
        and request.url.hostname in LOCAL_HOSTS
    ):
        raise HTTPException(403, "Demo access is only available locally.")


def create_demo_token(request: Request) -> str:
    require_local_demo(request)
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).hostname not in LOCAL_HOSTS:
        raise HTTPException(403, "Demo access is only available locally.")
    return "demo:" + jwt.encode(
        {"sub": DEMO_DOCTOR_ID, "exp": datetime.now(timezone.utc) + timedelta(hours=8)},
        demo_signing_key,
        algorithm="HS256",
    )


@lru_cache
def jwks_client(url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(url, timeout=10)


def current_user(request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> str:
    if credentials is None:
        raise HTTPException(401, "Sign in to continue.")
    token = credentials.credentials
    if token.startswith("demo:"):
        require_local_demo(request)
        try:
            claims = jwt.decode(token.removeprefix("demo:"), demo_signing_key, algorithms=["HS256"],
                                options={"require": ["sub", "exp"]})
        except jwt.PyJWTError:
            raise HTTPException(401, "Your demo session has expired.") from None
        return claims["sub"]
    auth_url = urlsplit(os.environ["NEON_AUTH_BASE_URL"])
    issuer = f"{auth_url.scheme}://{auth_url.netloc}"
    try:
        key = jwks_client(os.environ["NEON_AUTH_JWKS_URL"]).get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token, key.key, algorithms=["EdDSA", "RS256", "ES256"],
            issuer=issuer, audience=issuer, options={"require": ["sub", "exp", "iss", "aud"]},
        )
    except jwt.PyJWKClientConnectionError:
        raise HTTPException(503, "Sign-in verification unavailable.") from None
    except jwt.PyJWTError:
        raise HTTPException(401, "Your sign-in has expired.") from None
    return claims["sub"]


UserID = Annotated[str, Depends(current_user)]


def patient_scope(user_id: str) -> tuple[str, str]:
    if user_id == DEMO_DOCTOR_ID:
        return "(owner_id = %s OR (starts_with(owner_id, 'demo:') AND assigned_doctor = 'Utkarsh Singh'))", user_id
    return "owner_id = %s", user_id
