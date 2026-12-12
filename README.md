# BenchWork

BenchWork is a React/Vite workspace backed by a FastAPI API, a separate
Document Service, Redis search caching, MongoDB Atlas, Firebase Auth, and
Groq-powered agents.

## Local development on Windows

From the repository root:

```powershell
docker compose up --build -d

cd frontend
npm ci
npm run dev
```

Keep the frontend running locally. The API is available at
`http://127.0.0.1:8000`; Redis and the Document Service remain internal to
the Compose network. The existing `backend/.env` and Firebase Admin JSON
remain local and are not copied into images.

Stop the development stack without deleting data:

```powershell
cd K:\Multi-AI-AGENT-PLATFORM
docker compose stop
```

Restart it later with:

```powershell
docker compose start
```

## Create a release tag

After the `main` CI run passes:

```powershell
cd K:\Multi-AI-AGENT-PLATFORM
git switch main
git pull --ff-only
git tag -a v0.1.0 -m "BenchWork v0.1.0"
git push origin v0.1.0
```

The tag must use `vMAJOR.MINOR.PATCH` and point to a commit on `main`.
Pushing it starts CI and publishes both GHCR images only after CI passes.

## Run a released version locally

Set the exact release version and authenticate to GHCR if the packages are
private:

```powershell
$env:BENCHWORK_RELEASE = "v0.1.0"
$token = Read-Host "GitHub PAT with read:packages" -AsSecureString
[System.Net.NetworkCredential]::new("", $token).Password |
  docker login ghcr.io -u heyitsKunal-sys --password-stdin
```

The release Compose file pulls the API and Document Service images without
building local application images:

```powershell
cd K:\Multi-AI-AGENT-PLATFORM
docker compose -f compose.yaml -f compose.release.yaml config --quiet
docker compose -f compose.yaml -f compose.release.yaml pull
docker compose -f compose.yaml -f compose.release.yaml up -d

Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/ready
docker compose -f compose.yaml -f compose.release.yaml ps
```

The release setup reuses the existing `document_service/.chroma` bind mount,
so previously indexed PDFs remain available. It does not delete volumes or
stored data.

## Roll back a release

Select a previously published version that is compatible with the stored
data:

```powershell
$env:BENCHWORK_RELEASE = "v0.0.9"
docker compose -f compose.yaml -f compose.release.yaml pull
docker compose -f compose.yaml -f compose.release.yaml up -d

Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/ready
```

Rollback assumes the existing MongoDB and ChromaDB data remain compatible
with the earlier image version.

## CI/CD

Pull requests and pushes to `main` run frontend lint/build, mocked Python
tests, and Docker Compose validation. A valid release tag on `main` runs the
same checks and then publishes versioned and commit-SHA-tagged API and
Document Service images to GHCR. The frontend continues to run locally with
`npm run dev`.

## Deploy on Render with ₹0 infrastructure cost

The repository includes `render.yaml` for a free static site, a free FastAPI
web service, a free Document Service web service, and a free Render Key Value
instance. The frontend and API use separate origins. The frontend's
`VITE_API_BASE_URL` is required for production builds, and FastAPI permits only
the configured `FRONTEND_ORIGIN`.

The free Render plan provides 512 MB RAM and 0.1 CPU per web service, 750
shared instance hours per workspace per month, and 15-minute idle spin-down.
The filesystem is ephemeral, so PDF data is not stored in ChromaDB on Render.
The free Key Value instance is optional and in-memory; Search continues to
work when Redis is unavailable.

### Create the services

In the Render Dashboard:

1. Open **Blueprints**, select **New Blueprint**, and connect this repository.
2. Select the `main` branch and use `render.yaml`.
3. Keep every compute plan set to **Free**. Do not upgrade a service.
4. Enter the required secret values when Render prompts for them.

The expected public URLs are:

- Frontend: `https://benchwork-web.onrender.com`
- API: `https://benchwork-api.onrender.com`
- Document Service: `https://benchwork-docs.onrender.com`

The Document Service URL is server-only. It is not included in the frontend
build and all document routes require `X-BenchWork-Document-Key`.

### Environment variables and secret files

Set these names in the Render Dashboard. Never paste values into repository
files or chat:

| Service | Variable name |
| --- | --- |
| Static site | `VITE_API_BASE_URL`, `VITE_FIREBASE_API_KEY`, `VITE_FIREBASE_AUTH_DOMAIN`, `VITE_FIREBASE_PROJECT_ID`, `VITE_FIREBASE_APP_ID`, `VITE_RAZORPAY_KEY_ID` |
| API | `MONGODB_URI`, `GROQ_API_KEY`, `TAVILY_API_KEY`, `DOCUMENT_SERVICE_API_KEY`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET` |
| Document Service | `MONGODB_URI`, `DOCUMENT_SERVICE_API_KEY` |

The Blueprint also sets `MONGODB_DB`, `GROQ_MODEL`, `DOCUMENT_STORAGE`,
`DOCUMENT_SERVICE_URL`, `FRONTEND_ORIGIN`, `REDIS_HOST`, `REDIS_PORT`, and
`GOOGLE_APPLICATION_CREDENTIALS`.

For Firebase Admin credentials, open the API service's **Settings > Secret
Files**, upload the service-account JSON, and mount it at
`/etc/secrets/firebase-admin.json`. Keep the file outside the repository.

### Atlas PDF persistence

The existing Atlas database is used for durable PDF data. The Document
Service stores document IDs, owners, page references, text chunks, and
384-dimensional embeddings in `document_chunks`. It creates the
`document_chunks_vector` Atlas Vector Search index with `document_id` and
`user_id` filters.

The current Atlas cluster supports Vector Search and the `document_chunks`
collection has no index yet. The initial deployment starts with an empty
document store; local `.chroma` data and uploaded PDFs are not migrated.

After a deploy or restart, saved PDF retrieval continues to work because
chunks and embeddings are in Atlas. The backend verifies the document owner
before requesting retrieval from the Document Service.

### Firebase and Razorpay configuration

Add `https://benchwork-web.onrender.com` to **Firebase Console > Authentication
> Settings > Authorized domains**.

In Razorpay Test Mode, configure:

- Webhook URL: `https://benchwork-api.onrender.com/billing/webhook`
- Event: `payment.captured`
- Secret: the value stored as `RAZORPAY_WEBHOOK_SECRET`

The backend accepts only `rzp_test_` keys and uses the same payment ID and
event ID to prevent duplicate credit grants on retries.

### Verify the deployment

```bash
curl -fsS https://benchwork-api.onrender.com/health
curl -fsS https://benchwork-api.onrender.com/ready
curl -fsS https://benchwork-web.onrender.com/payment
```

The static-site rewrite serves `index.html` for `/payment` and other client
routes. API requests use the separate API origin, so an API failure cannot
silently receive the frontend's HTML.

Free Render services may take about one minute to spin up after inactivity.
The Document Service may also cold-start on the first PDF request.
