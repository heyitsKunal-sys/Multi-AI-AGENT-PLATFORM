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

## Deploy on one AWS EC2 instance

Use an Ubuntu EC2 instance with Docker Engine and Docker Compose. Reserve an
Elastic IP, create DNS A/AAAA records for the hostname, and allow inbound TCP
ports 22, 80, and 443. Configure the Firebase authorized domain and Razorpay
Test Mode webhook URL after the hostname is available.

On the instance:

```bash
sudo apt-get update
sudo apt-get install -y docker.io docker-compose-v2
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
```

Reconnect after adding the Docker group. Clone the repository and create
the server-only environment files:

```bash
cd ~
git clone https://github.com/heyitsKunal-sys/Multi-AI-AGENT-PLATFORM.git
cd Multi-AI-AGENT-PLATFORM
cp backend/.env.example backend/.env
cp frontend/.env.example frontend/.env
```

Fill `backend/.env` with MongoDB Atlas, Firebase, Groq, Tavily, Redis, and
Razorpay Test Mode values. Fill `frontend/.env` with Firebase public values
and the Razorpay public Test key ID. Store the Firebase service-account JSON
outside the repository and set `BENCHWORK_FIREBASE_KEY_FILE` to its absolute
path.

Deploy a release:

```bash
export BENCHWORK_RELEASE=v0.1.0
export BENCHWORK_DOMAIN=benchwork.example.com
export BENCHWORK_FIREBASE_KEY_FILE=/absolute/path/firebase-admin.json
export VITE_FIREBASE_API_KEY=...
export VITE_FIREBASE_AUTH_DOMAIN=...
export VITE_FIREBASE_PROJECT_ID=...
export VITE_FIREBASE_APP_ID=...
export VITE_RAZORPAY_KEY_ID=rzp_test_...

docker compose \
  -f compose.yaml \
  -f compose.release.yaml \
  -f compose.prod.yaml \
  config --quiet

docker compose \
  -f compose.yaml \
  -f compose.release.yaml \
  -f compose.prod.yaml \
  pull

docker compose \
  -f compose.yaml \
  -f compose.release.yaml \
  -f compose.prod.yaml \
  up -d
```

The frontend is built from the release checkout and served by Caddy over
HTTPS. Caddy proxies `/auth`, `/chat`, `/coding`, `/search`, `/documents`,
`/ppt`, `/auto`, and `/billing` to FastAPI; all other routes use the React
SPA fallback. Document Service and Redis remain private. ChromaDB stays at
`document_service/.chroma` on the EC2 disk.

Check the deployment:

```bash
curl -fsS https://benchwork.example.com/health
curl -fsS https://benchwork.example.com/ready
docker compose \
  -f compose.yaml \
  -f compose.release.yaml \
  -f compose.prod.yaml \
  ps
```

For Razorpay Test Mode, configure the public webhook URL
`https://benchwork.example.com/billing/webhook` with the `payment.captured`
event. Add the public hostname to Firebase Authentication authorized domains.
Do not enable live payments.
