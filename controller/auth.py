import base64
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy.orm import Session

from controller.database import get_db
from models.task import UserModel, UserSessionModel


router = APIRouter()
auth_scheme = HTTPBearer(auto_error=False)
SESSION_DURATION = datetime.timedelta(days=30)
PASSWORD_HASH_ITERATIONS = 310_000
JWT_ISSUER = "cloudcluster"


def load_jwt_secret() -> bytes:
    """Use an explicitly configured secret, or create a persistent local key."""
    configured = os.getenv("CLOUDCLUSTER_JWT_SECRET")
    if configured:
        if len(configured.encode("utf-8")) < 32:
            raise RuntimeError("CLOUDCLUSTER_JWT_SECRET must contain at least 32 bytes")
        return configured.encode("utf-8")

    secret_path = Path(os.getenv("CLOUDCLUSTER_JWT_SECRET_FILE") or (Path(__file__).resolve().parent.parent / ".jwt-secret"))
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with secret_path.open("xb") as secret_file:
            secret_file.write(secrets.token_urlsafe(48).encode("ascii"))
    except FileExistsError:
        pass
    secret = secret_path.read_bytes().strip()
    if len(secret) < 32:
        raise RuntimeError(f"JWT signing key at {secret_path} is invalid")
    return secret


JWT_SECRET = load_jwt_secret()


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def encode_jwt(claims: dict) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    signing_input = ".".join((
        _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")),
        _b64url_encode(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")),
    ))
    signature = hmac.new(JWT_SECRET, signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url_encode(signature)}"


def decode_jwt(token: str) -> dict:
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("Malformed JWT")
    header = json.loads(_b64url_decode(parts[0]))
    claims = json.loads(_b64url_decode(parts[1]))
    if not isinstance(header, dict) or header.get("alg") != "HS256" or header.get("typ") != "JWT":
        raise ValueError("Unsupported JWT header")
    signing_input = f"{parts[0]}.{parts[1]}"
    expected = hmac.new(JWT_SECRET, signing_input.encode("ascii"), hashlib.sha256).digest()
    supplied = _b64url_decode(parts[2])
    if not hmac.compare_digest(expected, supplied) or not isinstance(claims, dict):
        raise ValueError("Invalid JWT signature")
    return claims


def hash_pw(pw: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, PASSWORD_HASH_ITERATIONS)
    return f"pbkdf2_sha256${PASSWORD_HASH_ITERATIONS}${_b64url_encode(salt)}${_b64url_encode(digest)}"


def verify_pw(pw: str, stored_hash: str) -> bool:
    if stored_hash.startswith("pbkdf2_sha256$"):
        try:
            algorithm, rounds, salt, expected = stored_hash.split("$", 3)
            if algorithm != "pbkdf2_sha256":
                return False
            actual = hashlib.pbkdf2_hmac(
                "sha256", pw.encode("utf-8"), _b64url_decode(salt), int(rounds)
            )
            return hmac.compare_digest(_b64url_encode(actual), expected)
        except (ValueError, TypeError):
            return False
    # Existing accounts used a plain SHA-256 digest; verify it once and upgrade on login.
    return hmac.compare_digest(hashlib.sha256(pw.encode("utf-8")).hexdigest(), stored_hash)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(auth_scheme),
    db: Session = Depends(get_db)
) -> UserModel:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        claims = decode_jwt(credentials.credentials)
        now = int(time.time())
        if (
            claims.get("iss") != JWT_ISSUER
            or not isinstance(claims.get("sub"), str)
            or not isinstance(claims.get("exp"), int)
            or claims["exp"] <= now
            or not isinstance(claims.get("iat"), int)
            or claims["iat"] > now + 60
            or not claims.get("jti")
        ):
            raise ValueError("Invalid JWT claims")
    except (ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or invalid",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token_hash = hashlib.sha256(credentials.credentials.encode("utf-8")).hexdigest()
    session = db.query(UserSessionModel).filter(UserSessionModel.token_hash == token_hash).first()
    if not session or session.expires_at <= datetime.datetime.utcnow():
        if session:
            db.delete(session)
            db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or invalid",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = db.query(UserModel).filter(UserModel.id == session.user_id).first()
    if not user or str(user.id) != claims["sub"]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session user no longer exists",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def create_session(db: Session, user: UserModel) -> str:
    now = int(time.time())
    expires_at = now + int(SESSION_DURATION.total_seconds())
    token = encode_jwt({
        "iss": JWT_ISSUER,
        "sub": str(user.id),
        "username": user.username,
        "name": user.name or user.username,
        "role": user.role or "Cloud Engineer",
        "iat": now,
        "exp": expires_at,
        "jti": secrets.token_urlsafe(18),
    })
    session = UserSessionModel(
        token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
        user_id=user.id,
        expires_at=datetime.datetime.fromtimestamp(expires_at, datetime.timezone.utc).replace(tzinfo=None),
    )
    db.add(session)
    db.commit()
    return token


class AuthRequest(BaseModel):
    username: str | None = None
    name: str | None = None
    password: str
    email: str | None = None
    role: str | None = "Cloud Engineer"


# Authentication Endpoints
@router.post("/api/auth/register")
def register(user_data: AuthRequest, db: Session = Depends(get_db)):
    display_name = (user_data.name or user_data.username or "").strip()
    email = (user_data.email or (f"{user_data.username}@cloud.local" if user_data.username else "")).strip().lower()
    if not display_name or not email or not user_data.password:
        raise HTTPException(status_code=400, detail="Your name, email address, and password are required")
    if len(display_name) > 100:
        raise HTTPException(status_code=400, detail="Your name must be 100 characters or fewer")
    if len(email) > 128 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise HTTPException(status_code=400, detail="Enter a valid email address")
    if len(user_data.password) < 12:
        raise HTTPException(status_code=400, detail="Use a passphrase with at least 12 characters")
    if len(user_data.password) > 128:
        raise HTTPException(status_code=400, detail="Your passphrase must be 128 characters or fewer")

    requested_username = (user_data.username or "").strip()
    existing_query = db.query(UserModel).filter(UserModel.email == email)
    if requested_username:
        existing_query = db.query(UserModel).filter(
            (UserModel.username == requested_username) | (UserModel.email == email)
        )
    existing = existing_query.first()
    if existing:
        raise HTTPException(status_code=400, detail="An account with this email address already exists")

    username = requested_username or re.sub(r"[^a-z0-9_.-]+", "-", email.split("@", 1)[0].lower()).strip(".-_")[:56] or "cloud-user"
    if not requested_username and db.query(UserModel).filter(UserModel.username == username).first():
        username = f"{username[:54]}-{uuid.uuid4().hex[:8]}"

    new_user = UserModel(
        username=username,
        name=display_name,
        email=email,
        password_hash=hash_pw(user_data.password),
        role="Cloud Engineer"
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    return {
        "message": "Workspace created",
        "token": create_session(db, new_user),
        "token_type": "bearer",
        "expires_in": int(SESSION_DURATION.total_seconds()),
        "user": new_user.to_dict(),
    }

@router.post("/api/auth/login")
def login(user_data: AuthRequest, db: Session = Depends(get_db)):
    identity = (user_data.email or user_data.username or "").strip()
    user = db.query(UserModel).filter(
        (UserModel.email == identity.lower()) | (UserModel.username == identity)
    ).first() if identity else None

    if not user or not verify_pw(user_data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid username or password")

    if not user.password_hash.startswith("pbkdf2_sha256$"):
        user.password_hash = hash_pw(user_data.password)
        db.commit()

    return {
        "token": create_session(db, user),
        "token_type": "bearer",
        "expires_in": int(SESSION_DURATION.total_seconds()),
        "user": user.to_dict()
    }


@router.get("/api/auth/me")
def current_user_profile(current_user: UserModel = Depends(get_current_user)):
    return {"user": current_user.to_dict()}

@router.post("/api/auth/logout")
def logout(
    credentials: HTTPAuthorizationCredentials = Depends(auth_scheme),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    token_hash = hashlib.sha256(credentials.credentials.encode("utf-8")).hexdigest()
    session = db.query(UserSessionModel).filter(
        UserSessionModel.token_hash == token_hash,
        UserSessionModel.user_id == current_user.id,
    ).first()
    if session:
        db.delete(session)
        db.commit()
    return {"message": "Signed out"}
