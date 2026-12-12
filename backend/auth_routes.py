import firebase_admin
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from firebase_admin import auth

router = APIRouter(prefix="/auth", tags=["Authentication"])
firebase_app = firebase_admin.initialize_app()
bearer = HTTPBearer(auto_error=False)

TOKEN_CLOCK_TOLERANCE_SECONDS = 5


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="Firebase ID token required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        return auth.verify_id_token(
            credentials.credentials,
            app=firebase_app,
            clock_skew_seconds=TOKEN_CLOCK_TOLERANCE_SECONDS,
        )
    except auth.CertificateFetchError as exc:
        raise HTTPException(
            status_code=503,
            detail="Token verification is temporarily unavailable.",
        ) from exc
    except (auth.InvalidIdTokenError, auth.ExpiredIdTokenError) as exc:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired Firebase ID token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


@router.get("/me")
def get_me(user: dict = Depends(get_current_user)):
    return {"uid": user["uid"], "email": user.get("email")}