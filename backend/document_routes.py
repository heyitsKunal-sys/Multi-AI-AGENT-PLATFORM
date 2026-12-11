from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, ValidationError

from auth_routes import get_current_user

router = APIRouter(prefix="/documents", tags=["PDF Agent"])

DOCUMENT_EXTRACT_URL = "http://127.0.0.1:8001/documents/extract"
MAX_PDF_BYTES = 10 * 1024 * 1024


class ExtractedPage(BaseModel):
    page_number: int
    text: str


class PdfExtraction(BaseModel):
    page_count: int
    pages: list[ExtractedPage]


@router.post("/extract", dependencies=[Depends(get_current_user)])
def extract_document(
    file: Annotated[UploadFile, File()],
) -> PdfExtraction:
    pdf_bytes = file.file.read(MAX_PDF_BYTES + 1)
    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail="PDF must be 10 MB or smaller.")

    try:
        response = httpx.post(
            DOCUMENT_EXTRACT_URL,
            files={
                "file": (
                    file.filename or "document.pdf",
                    pdf_bytes,
                    "application/pdf",
                )
            },
            timeout=30.0,
        )
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=504,
            detail="Document Service timed out.",
        ) from exc
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=503,
            detail="Document Service is unavailable.",
        ) from exc

    if response.status_code in {413, 415, 422}:
        try:
            detail = response.json().get("detail")
        except (ValueError, AttributeError):
            detail = None

        raise HTTPException(
            status_code=response.status_code,
            detail=detail if isinstance(detail, str) else "The PDF could not be processed.",
        )

    if response.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail="Document Service returned an unexpected response.",
        )

    try:
        return PdfExtraction.model_validate_json(response.content)
    except ValidationError as exc:
        raise HTTPException(
            status_code=502,
            detail="Document Service returned invalid extraction data.",
        ) from exc