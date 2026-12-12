import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pymongo.errors import PyMongoError

load_dotenv(Path(__file__).with_name(".env"))

from auth_routes import router as auth_router
from auto_routes import router as auto_router
from billing_routes import router as billing_router
from chat import router as chat_router
from coding_routes import router as coding_router
from conversations import router as conversations_router
from db import database
from document_routes import router as document_router
from ppt_routes import router as ppt_router
from search_routes import router as search_router

app = FastAPI(title="BenchWork")
frontend_origin = os.getenv("FRONTEND_ORIGIN")
if frontend_origin:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[frontend_origin.rstrip("/")],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
app.include_router(auth_router)
app.include_router(billing_router)
app.include_router(chat_router)
app.include_router(conversations_router)
app.include_router(search_router)
app.include_router(coding_router)
app.include_router(document_router)
app.include_router(ppt_router)
app.include_router(auto_router)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready")
def readiness():
    try:
        database.command("ping")
    except PyMongoError as exc:
        raise HTTPException(
            status_code=503,
            detail="MongoDB is unavailable.",
        ) from exc

    return {"status": "ready", "mongodb": "connected"}