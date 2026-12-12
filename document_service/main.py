import hmac
import os
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import chromadb
from chromadb.errors import NotFoundError
from chromadb.utils.embedding_functions import DefaultEmbeddingFunction
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from pymongo import MongoClient
from pymongo.errors import PyMongoError

DOCUMENT_STORAGE = os.getenv("DOCUMENT_STORAGE", "chroma").lower()
DOCUMENT_SERVICE_API_KEY = os.getenv("DOCUMENT_SERVICE_API_KEY")
VECTOR_INDEX_NAME = "document_chunks_vector"
EMBEDDING_DIMENSIONS = 384

if DOCUMENT_STORAGE not in {"chroma", "atlas"}:
    raise RuntimeError("DOCUMENT_STORAGE must be 'chroma' or 'atlas'.")

if not DOCUMENT_SERVICE_API_KEY:
    raise RuntimeError("DOCUMENT_SERVICE_API_KEY is required.")

if DOCUMENT_STORAGE == "atlas":
    mongodb_uri = os.getenv("MONGODB_URI")
    mongodb_db = os.getenv("MONGODB_DB")
    if not mongodb_uri or not mongodb_db:
        raise RuntimeError("MONGODB_URI and MONGODB_DB are required for Atlas storage.")
    mongo_client = MongoClient(mongodb_uri, timeoutMS=3000)
    mongodb_database = mongo_client[mongodb_db]
    document_chunks = mongodb_database["document_chunks"]
else:
    mongo_client = None
    mongodb_database = None
    document_chunks = None

temporary_chroma = chromadb.EphemeralClient()
if DOCUMENT_STORAGE == "chroma":
    storage_path = Path(__file__).resolve().parent / ".chroma"
    saved_chroma = chromadb.PersistentClient(path=str(storage_path))
else:
    saved_chroma = None

embedding_function = None


def atlas_collection():
    if document_chunks is None:
        raise RuntimeError("Atlas document storage is not configured.")
    return document_chunks


def atlas_database():
    if mongodb_database is None:
        raise RuntimeError("Atlas document storage is not configured.")
    return mongodb_database


def embed_texts(texts: list[str]) -> list[list[float]]:
    global embedding_function
    if embedding_function is None:
        embedding_function = DefaultEmbeddingFunction()
    vectors = embedding_function(texts)
    return [[float(value) for value in vector] for vector in vectors]


def ensure_atlas_vector_index() -> None:
    if DOCUMENT_STORAGE != "atlas":
        return

    database = atlas_database()
    if "document_chunks" not in database.list_collection_names():
        database.create_collection("document_chunks")

    collection = atlas_collection()
    try:
        indexes = list(collection.list_search_indexes())
        if any(index.get("name") == VECTOR_INDEX_NAME for index in indexes):
            return

        collection.create_search_index(
            {
                "name": VECTOR_INDEX_NAME,
                "type": "vectorSearch",
                "definition": {
                    "fields": [
                        {
                            "type": "vector",
                            "path": "embedding",
                            "numDimensions": EMBEDDING_DIMENSIONS,
                            "similarity": "cosine",
                        },
                        {"type": "filter", "path": "document_id"},
                        {"type": "filter", "path": "user_id"},
                    ]
                },
            }
        )
    except PyMongoError as exc:
        raise RuntimeError("Could not configure the Atlas vector search index.") from exc


@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_atlas_vector_index()
    yield


app = FastAPI(
    title="BenchWork Document Service",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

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
    user_id: str = Field(min_length=1, max_length=128)


def require_document_service_key(
    provided_key: Annotated[
        str | None,
        Header(alias="X-BenchWork-Document-Key"),
    ] = None,
) -> None:
    if (
        provided_key is None
        or not hmac.compare_digest(provided_key, DOCUMENT_SERVICE_API_KEY)
    ):
        raise HTTPException(status_code=401, detail="Invalid document service key.")


@app.get("/health")
def health() -> dict[str, str]:
    if DOCUMENT_STORAGE == "atlas":
        collection = atlas_collection()
        try:
            indexes = list(collection.list_search_indexes())
        except PyMongoError as exc:
            raise HTTPException(
                status_code=503,
                detail="Atlas document storage is unavailable.",
            ) from exc

        index = next(
            (item for item in indexes if item.get("name") == VECTOR_INDEX_NAME),
            None,
        )
        if index is None or index.get("queryable") is not True:
            raise HTTPException(
                status_code=503,
                detail="The Atlas vector search index is not ready.",
            )

    return {"status": "ok"}


@app.post("/documents/extract", dependencies=[Depends(require_document_service_key)])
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


def index_pages_atlas(
    document_id: UUID,
    user_id: str,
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

    vectors = embed_texts(chunks)
    if len(vectors) != len(chunks):
        raise HTTPException(
            status_code=502,
            detail="The embedding provider returned an invalid result.",
        )

    records = [
        {
            "_id": f"{document_id.hex}:{index}",
            "document_id": str(document_id),
            "user_id": user_id,
            "page_number": item["page_number"],
            "text": text,
            "embedding": vector,
        }
        for index, (text, item, vector) in enumerate(
            zip(chunks, metadata, vectors, strict=True)
        )
    ]

    try:
        collection = atlas_collection()
        collection.insert_many(records, ordered=True)
    except PyMongoError as exc:
        collection.delete_many({"document_id": str(document_id)})
        raise HTTPException(
            status_code=503,
            detail="Could not persist document chunks.",
        ) from exc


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


def query_atlas_passages(
    document_id: UUID,
    user_id: str,
    question: str,
) -> PdfRetrieval:
    question = question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="Enter a question.")

    vectors = embed_texts([question])
    if len(vectors) != 1 or len(vectors[0]) != EMBEDDING_DIMENSIONS:
        raise HTTPException(
            status_code=502,
            detail="The embedding provider returned an invalid result.",
        )

    pipeline = [
        {
            "$vectorSearch": {
                "index": VECTOR_INDEX_NAME,
                "path": "embedding",
                "queryVector": vectors[0],
                "numCandidates": 100,
                "limit": MAX_MATCHES,
                "filter": {
                    "document_id": {"$eq": str(document_id)},
                    "user_id": {"$eq": user_id},
                },
            }
        },
        {
            "$project": {
                "_id": 0,
                "page_number": 1,
                "text": 1,
            }
        },
    ]

    try:
        collection = atlas_collection()
        results = list(collection.aggregate(pipeline))
    except PyMongoError as exc:
        raise HTTPException(
            status_code=503,
            detail="Could not search the persisted document.",
        ) from exc

    matches = [
        ExtractedPage(
            page_number=int(item["page_number"]),
            text=item["text"],
        )
        for item in results
        if isinstance(item.get("text"), str)
    ]
    return PdfRetrieval(question=question, matches=matches)


@app.post(
    "/documents/retrieve",
    dependencies=[Depends(require_document_service_key)],
)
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


@app.post(
    "/documents/index",
    status_code=201,
    dependencies=[Depends(require_document_service_key)],
)
def index_document(
    file: Annotated[UploadFile, File()],
    user_id: Annotated[str, Form(min_length=1, max_length=128)],
) -> IndexedDocument:
    extraction = extract_pdf(file)
    document_id = uuid4()

    if DOCUMENT_STORAGE == "atlas":
        index_pages_atlas(document_id, user_id, extraction.pages)
    else:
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


@app.post(
    "/documents/{document_id}/retrieve",
    dependencies=[Depends(require_document_service_key)],
)
def retrieve_saved_document(
    document_id: UUID,
    request: DocumentQuestion,
) -> PdfRetrieval:
    if DOCUMENT_STORAGE == "atlas":
        return query_atlas_passages(document_id, request.user_id, request.question)

    try:
        collection = saved_chroma.get_collection(name=f"pdf-{document_id.hex}")
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="Document not found.") from exc

    return query_passages(collection, request.question)