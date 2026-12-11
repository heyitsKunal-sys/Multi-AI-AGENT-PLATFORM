from io import BytesIO
from typing import Annotated
from uuid import uuid4

import chromadb
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from pypdf import PdfReader
from pypdf.errors import PdfReadError

app = FastAPI(title="BenchWork Document Service")
chroma = chromadb.EphemeralClient()

MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 50
MAX_EXTRACTED_CHARACTERS = 200_000

CHUNK_WORDS = 120
CHUNK_OVERLAP_WORDS = 20
MAX_MATCHES = 3


class ExtractedPage(BaseModel):
    page_number: int
    text: str


class PdfExtraction(BaseModel):
    page_count: int
    pages: list[ExtractedPage]


class PdfRetrieval(BaseModel):
    question: str
    matches: list[ExtractedPage]


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/documents/extract")
def extract_pdf(file: Annotated[UploadFile, File()]) -> PdfExtraction:
    pdf_bytes = file.file.read(MAX_PDF_BYTES + 1)

    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail="PDF must be 10 MB or smaller.")

    if not pdf_bytes.startswith(b"%PDF-"):
        raise HTTPException(status_code=415, detail="Upload a valid PDF file.")

    pages: list[ExtractedPage] = []
    character_count = 0

    try:
        reader = PdfReader(BytesIO(pdf_bytes))

        if reader.is_encrypted:
            raise HTTPException(
                status_code=422,
                detail="Upload an unencrypted PDF file.",
            )

        page_count = len(reader.pages)
        if page_count > MAX_PDF_PAGES:
            raise HTTPException(
                status_code=413,
                detail="PDF must contain 50 pages or fewer.",
            )

        for page_number, page in enumerate(reader.pages, start=1):
            text = page.extract_text().strip()
            character_count += len(text)

            if character_count > MAX_EXTRACTED_CHARACTERS:
                raise HTTPException(
                    status_code=413,
                    detail="The PDF contains too much text to extract in one request.",
                )

            if text:
                pages.append(ExtractedPage(page_number=page_number, text=text))

    except (PdfReadError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Could not read this PDF.") from exc

    if not pages:
        raise HTTPException(
            status_code=422,
            detail="No selectable text found. This PDF may require OCR.",
        )

    return PdfExtraction(page_count=page_count, pages=pages)


@app.post("/documents/retrieve")
def retrieve_pdf_passages(
    file: Annotated[UploadFile, File()],
    question: Annotated[str, Form(min_length=1, max_length=1000)],
) -> PdfRetrieval:
    question = question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="Enter a question.")

    extraction = extract_pdf(file)
    chunks: list[str] = []
    metadata: list[dict[str, int]] = []
    step = CHUNK_WORDS - CHUNK_OVERLAP_WORDS

    for page in extraction.pages:
        words = page.text.split()

        for start in range(0, len(words), step):
            end = start + CHUNK_WORDS
            chunks.append(" ".join(words[start:end]))
            metadata.append({"page_number": page.page_number})

            if end >= len(words):
                break

    collection_name = f"pdf-{uuid4().hex}"
    collection = chroma.create_collection(name=collection_name)

    try:
        collection.add(
            ids=[f"chunk-{index}" for index in range(len(chunks))],
            documents=chunks,
            metadatas=metadata,
        )
        result = collection.query(
            query_texts=[question],
            n_results=min(MAX_MATCHES, len(chunks)),
            include=["documents", "metadatas"],
        )
    finally:
        chroma.delete_collection(name=collection_name)

    documents = (result["documents"] or [[]])[0]
    page_metadata = (result["metadatas"] or [[]])[0]

    matches = [
        ExtractedPage(page_number=int(item["page_number"]), text=text)
        for text, item in zip(documents, page_metadata, strict=True)
        if text is not None and item is not None
    ]

    return PdfRetrieval(question=question, matches=matches)