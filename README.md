# BenchWork

BenchWork is a multi-agent AI workspace for chatting, writing code, searching the web, asking questions about PDFs, and generating PowerPoint files. Use a dedicated mode or let Auto Agent choose one based on your request. Sign in to keep conversations in one workspace.

## Agent modes

| Mode | What it does |
| --- | --- |
| Auto | Classifies a request and routes it to the appropriate agent. |
| Chat | Answers general questions and uses conversation history for follow-ups. |
| Coding | Explains or generates code and returns files for preview in the workspace. |
| Search | Uses Tavily to return a web answer with source links and optional images. |
| PDF | Indexes an uploaded document, retrieves relevant passages, and answers questions with page references. |
| PPT | Generates a downloadable PowerPoint presentation from a prompt. |

## How it works

The React frontend signs users in with Firebase Auth and sends their ID token to the FastAPI backend. The backend verifies the token, stores conversations in MongoDB, and calls Groq for LLM tasks. Search uses Tavily with a Redis cache and can still query Tavily if the cache is unavailable.

PDF upload and retrieval run in a separate FastAPI Document Service. It extracts page text, splits it into chunks, and stores embeddings for similarity search. Local development uses ChromaDB. The Render deployment stores chunks and embeddings in MongoDB Atlas Vector Search using the `document_chunks_vector` index. The API checks document ownership before retrieval and uses a shared key to call the Document Service.

| Layer | Technologies |
| --- | --- |
| Frontend | React, TypeScript, Vite, Tailwind CSS |
| API and document processing | Python, FastAPI, PyMongo, pypdf, python-pptx |
| AI and search | Groq, `openai/gpt-oss-120b`, Tavily |
| Data and cache | MongoDB Atlas, Atlas Vector Search, ChromaDB, Redis-compatible cache |
| Authentication and billing | Firebase Auth, Razorpay Test Mode |
| Build and deployment | Docker Compose, GitHub Actions, GitHub Container Registry, Render |

## Repository structure

| Path | Purpose |
| --- | --- |
| [`frontend/`](frontend/) | Vite app, landing page, sign-in, workspace, and payment UI. |
| [`backend/`](backend/) | FastAPI entry point, agent routes, authentication, conversations, billing, and API tests. |
| [`document_service/`](document_service/) | PDF extraction, indexing, vector retrieval, and document tests. |
| [`compose.yaml`](compose.yaml) | Local backend, Document Service, and Redis configuration. |
| [`compose.release.yaml`](compose.release.yaml) | Runs published API and Document Service images locally. |
| [`render.yaml`](render.yaml) | Render Blueprint for the site, API, Document Service, and cache. |
| [`.github/workflows/`](.github/workflows/) | CI checks and container release workflows. |

## Run locally

Use Docker with Compose v2 and the Node.js version in [`.nvmrc`](.nvmrc). You also need a MongoDB URI, a Groq API key, and a Firebase project with Email/Password sign-in enabled. Add a Tavily API key for Search. Razorpay Test Mode credentials are needed only to try billing.

### 1. Clone and configure

```bash
git clone https://github.com/heyitsKunal-sys/Multi-AI-AGENT-PLATFORM.git
cd Multi-AI-AGENT-PLATFORM
cp backend/.env.example backend/.env
cp frontend/.env.example frontend/.env
```

In PowerShell, use `Copy-Item backend/.env.example backend/.env` and `Copy-Item frontend/.env.example frontend/.env`.

- In `backend/.env`, set `MONGODB_URI` and `GROQ_API_KEY`. Set `TAVILY_API_KEY` to enable Search. The examples provide local defaults for the model, database name, and frontend origin.
- In `frontend/.env`, fill in the four `VITE_FIREBASE_*` values from the Firebase web app config. Leave `VITE_API_BASE_URL` blank for local development so Vite proxies API calls.
- Store the Firebase Admin service-account JSON outside the repo. Set `BENCHWORK_FIREBASE_KEY_FILE` to its absolute path before starting Compose. Compose mounts that file into the API container.
- The local Compose setup supplies the same `DOCUMENT_SERVICE_API_KEY` to both services. To override the local default, set `BENCHWORK_DOCUMENT_SERVICE_KEY` before starting Compose.

### 2. Start the backend services

From the repository root on macOS or Linux:

```bash
export BENCHWORK_FIREBASE_KEY_FILE="/absolute/path/to/firebase-admin.json"
docker compose up --build -d
docker compose ps
```

On Windows PowerShell:

```powershell
$env:BENCHWORK_FIREBASE_KEY_FILE = "C:\path\to\firebase-admin.json"
docker compose up --build -d
docker compose ps
```

### 3. Start the frontend

In another terminal from the repository root:

```bash
cd frontend
npm ci
npm run dev
```

Open the URL printed by Vite, usually [http://localhost:5173](http://localhost:5173). The API is at [http://127.0.0.1:8000](http://127.0.0.1:8000). FastAPI exposes [interactive API docs](http://127.0.0.1:8000/docs), `GET /health` for liveness, and `GET /ready` to check MongoDB connectivity. Run `docker compose stop` from the root to stop the local services.

## Tests and releases

GitHub Actions runs frontend lint and build checks, Python unit tests, and Compose configuration validation on pull requests and pushes to `main`.

```bash
# Frontend checks from the repository root
(cd frontend && npm ci && npm run lint && npm run build)

# Python checks from the repository root with Python 3.12
python -m pip install -r backend/requirements.txt -r document_service/requirements.txt
python -m unittest discover -s backend/tests -v
python -m unittest discover -s document_service/tests -v
```

A `vMAJOR.MINOR.PATCH` tag on a commit from `main` runs the [release workflow](.github/workflows/release.yml). After CI passes, it publishes both backend images to GitHub Container Registry. Set `BENCHWORK_RELEASE` to a published tag and use `docker compose -f compose.yaml -f compose.release.yaml up -d` to run those images with the local configuration. Authenticate to GHCR first if the packages are private.

## Deploy on Render

Create a Blueprint from `main` using [`render.yaml`](render.yaml). It configures `benchwork-web` as a static site, `benchwork-api` and `benchwork-docs` as Python web services, and `benchwork-cache` as a Key Value instance.

| Where | What to configure |
| --- | --- |
| `benchwork-web` | Firebase web app settings and `VITE_API_BASE_URL` pointing to the deployed API. Set `VITE_RAZORPAY_KEY_ID` for test billing. |
| `benchwork-api` | MongoDB, Groq, and Tavily credentials. Confirm `FRONTEND_ORIGIN` matches the deployed site and `DOCUMENT_SERVICE_URL` points to the deployed Document Service. Add `firebase-admin.json` as a secret file so the API can read it at `/etc/secrets/firebase-admin.json`. |
| `benchwork-docs` | MongoDB Atlas connection, `DOCUMENT_STORAGE=atlas`, and the same `DOCUMENT_SERVICE_API_KEY` used by the API. |
| Firebase Auth | Add the deployed frontend hostname to Authorized domains. |

Add backend secrets through the Render dashboard. Keep private values and the Firebase Admin JSON out of Git and frontend environment variables. To enable test billing, use matching Razorpay Test Mode keys and configure the `payment.captured` webhook at the API's `/billing/webhook` endpoint.

An idle API or Document Service can take longer to respond on the first request. For PDF timing, measure upload and indexing separately from answering a question against an already indexed document.

## Sample performance

These browser network timings come from one manually captured test sample with 30 successful HTTP requests. The figures below use only the visible requests for each operation.

| Operation | Requests | Observed timing |
| --- | ---: | ---: |
| Auto routing | 4 | 625 ms median |
| Coding | 3 | 2.78 s median |
| Web search | 3 | 3.69 s median |
| PPT generation | 3 | 4.68 s median |
| Indexed PDF Q&A | 2 | 9.69 s median |
| PDF upload and indexing | 1 | About 96 s |
