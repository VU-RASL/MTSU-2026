# VERA Python backend

This service replaces the former C++/Crow HTTP server. It keeps the existing
`/api/...` contract so the React frontend, Supabase project, and SQL schema can
continue to work as before.

- **Runtime:** Python 3.12, FastAPI, Uvicorn
- **Default port:** 18080
- **Persistence and login:** Supabase Postgres, Supabase Auth, and the existing
  PostgREST RPC functions
- **Voice:** OpenAI Realtime WebRTC. The browser still owns its peer connection;
  this server brokers SDP, monitors the sideband event stream, and stores the
  transcript.

## Architecture

```text
React browser (unchanged)
  ├── /api/... ──► Vite proxy ──► FastAPI
  │                                  ├── Supabase Auth: verify access token
  │                                  ├── Supabase REST/RPC: read and write data
  │                                  └── OpenAI Realtime: create/monitor calls
  └── WebRTC audio ─────────────────────────────► OpenAI Realtime
```

`frontend/src/api/http.ts` sends the Supabase access token as a bearer token.
`app/auth.py` asks Supabase Auth to validate it, maps the auth user to the
application profile, and reads the role from the database. Route dependencies
then apply the existing student, educator, admin, and ownership rules.

`app/db.py` is the shared asynchronous Supabase REST/RPC client. `app/catalog.py`
contains personas, scenarios, and learning topics. `app/educator.py` contains
assignments, results, classes, modules, and conversation-tree reads. `app/patient.py`
builds the constrained patient instructions and private snapshots used by voice
calls. `app/realtime.py` and `app/realtime_routes.py` handle WebRTC signaling,
OpenAI sideband monitoring, transcript collection, recovery, and session end.
`app/main.py` creates the FastAPI application, installs the common error and
CORS handlers, and starts/stops realtime recovery. The HTTP service and health
route can start before migrations are applied; database-backed routes require
the schema and RPC functions described below.

The browser still connects its audio directly to OpenAI and consumes the same
OpenAI data-channel events. LiveKit supports OpenAI Realtime, but its room-based
client requires a frontend SDK and connection-flow change, so it is not part of
this backend-only conversion.

## Run locally

Use Python 3.12 or later. From `backend/python/`:

```sh
python3 -m venv .venv
source .venv/bin/activate       # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Set the same root `.env` values used by Compose, then launch from
`backend/python/`:

```sh
set -a; source ../../.env; set +a
python run.py
```

On Windows, set the environment values in PowerShell before starting Uvicorn.
The API is available at `http://localhost:18080`; `/api/health` returns
`{"status":"ok"}`. Authenticated routes require a current Supabase access token.

The usual workflow is `docker compose up --build` from the repository root.
Docker uses `backend/Dockerfile`, mounts `backend/python/app` read-only, and
Uvicorn reloads backend edits. The frontend continues to proxy `/api` to
`http://backend:18080` inside Compose.

## API surface

`/api/health`, `/api/personas/schema`, and `/api/scenarios/schema` are public.
All other routes require `Authorization: Bearer <Supabase access token>`.

| Area | Routes |
| --- | --- |
| Health and identity | `GET /api/health`, `GET /api/auth/me` |
| Personas | `GET /api/personas`, `GET /api/personas/schema`, `POST /api/personas`, `GET/PUT/DELETE /api/personas/{id}` |
| Scenarios | `GET /api/scenarios`, `GET /api/scenarios/schema`, `POST /api/scenarios`, `GET/PUT/DELETE /api/scenarios/{id}` |
| Learning topics | `GET/POST /api/learning-topics`, `GET/PUT/DELETE /api/learning-topics/{id}` |
| Educator setup | `GET /api/students`, `GET/POST /api/modules`, `DELETE /api/modules/{id}`, `GET/POST /api/classes`, `DELETE /api/classes/{id}`, class student/module routes |
| Assignments | `GET/POST /api/assignments`, `GET/PUT/DELETE /api/assignments/{id}`, context and instructions routes |
| Results | Assignment result list/create, result read, educator review |
| Conversation trees | `GET /api/assignments/{id}/conversations`, `GET /api/conversations/{id}/tree` |
| Realtime voice | `POST /api/realtime/session`, `GET /api/realtime/session/{id}`, `POST /api/realtime/session/{id}/end` |

The existing C++ API reference in the project history and the frontend API
wrappers define the response fields. Responses continue to use camelCase JSON,
`{"error":"..."}` error bodies, and the existing HTTP status meanings.

## Configuration

The backend reads these variables from the process environment:

| Variable | Purpose |
| --- | --- |
| `SUPABASE_URL` | Supabase project URL |
| `SUPABASE_SECRET_KEY` | Server-side PostgREST access; never expose to the browser |
| `SUPABASE_PUBLISHABLE_KEY` | Supabase Auth token verification |
| `OPENAI_API_KEY` | OpenAI Realtime call creation and hangup |
| `OPENAI_REALTIME_MODEL` | Realtime model configured for each call |
| `PORT` | Optional server port; Compose uses 18080 |

The SQL migrations in `database/` remain authoritative. This conversion does not
move or recreate data and does not replace the existing database RPC functions.
