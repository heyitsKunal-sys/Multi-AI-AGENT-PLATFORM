from io import BytesIO
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import chromadb
from chromadb.errors import NotFoundError
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from pypdf import PdfReader
from pypdf.errors import PdfReadError

app = FastAPI(title="BenchWork Document Service")

temporary_chroma = chromadb.EphemeralClient()
storage_path = Path(__file__).resolve().parent / ".chroma"
saved_chroma = chromadb.PersistentClient(path=str(storage_path))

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


class IndexedDocument(BaseModel):
    document_id: UUID
    page_count: int


class DocumentQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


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
            raise HTTPException(status_code=422, detail="Upload an unencrypted PDF file.")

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


def index_pages(
    collection: chromadb.Collection,
    pages: list[ExtractedPage],
) -> None:
    chunks: list[str] = []
    metadata: list[dict[str, int]] = []
    step = CHUNK_WORDS - CHUNK_OVERLAP_WORDS

    for page in pages:
        words = page.text.split()

        for start in range(0, len(words), step):
            end = start + CHUNK_WORDS
            chunks.append(" ".join(words[start:end]))
            metadata.append({"page_number": page.page_number})

            if end >= len(words):
                break

    collection.add(
        ids=[f"chunk-{index}" for index in range(len(chunks))],
        documents=chunks,
        metadatas=metadata,
    )


def query_passages(
    collection: chromadb.Collection,
    question: str,
) -> PdfRetrieval:
    question = question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="Enter a question.")

    result = collection.query(
        query_texts=[question],
        n_results=min(MAX_MATCHES, collection.count()),
        include=["documents", "metadatas"],
    )

    documents = (result["documents"] or [[]])[0]
    metadata = (result["metadatas"] or [[]])[0]

    matches = [
        ExtractedPage(page_number=int(item["page_number"]), text=text)
        for text, item in zip(documents, metadata, strict=True)
        if text is not None and item is not None
    ]

    return PdfRetrieval(question=question, matches=matches)


@app.post("/documents/retrieve")
def retrieve_pdf_passages(
    file: Annotated[UploadFile, File()],
    question: Annotated[str, Form(min_length=1, max_length=1000)],
) -> PdfRetrieval:
    if not question.strip():
        raise HTTPException(status_code=422, detail="Enter a question.")

    extraction = extract_pdf(file)
    collection_name = f"pdf-{uuid4().hex}"
    collection = temporary_chroma.create_collection(name=collection_name)

    try:
        index_pages(collection, extraction.pages)
        return query_passages(collection, question)
    finally:
        temporary_chroma.delete_collection(name=collection_name)


@app.post("/documents/index", status_code=201)
def index_document(
    file: Annotated[UploadFile, File()],
) -> IndexedDocument:
    extraction = extract_pdf(file)
    document_id = uuid4()
    collection_name = f"pdf-{document_id.hex}"
    collection = saved_chroma.create_collection(name=collection_name)

    indexed = False
    try:
        index_pages(collection, extraction.pages)
        indexed = True
    finally:
        if not indexed:
            saved_chroma.delete_collection(name=collection_name)

    return IndexedDocument(document_id=document_id, page_count=extraction.page_count)


@app.post("/documents/{document_id}/retrieve")
def retrieve_saved_document(
    document_id: UUID,
    request: DocumentQuestion,
) -> PdfRetrieval:
    try:
        collection = saved_chroma.get_collection(name=f"pdf-{document_id.hex}")
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="Document not found.") from exc

    return query_passages(collection, request.question)