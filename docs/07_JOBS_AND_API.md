# 07 — Local API, Durable Jobs & Recovery Contracts

> **Phase rule:** `14_SCOPE_BASELINE.md` defines mandatory MVP vs V1/V2 scope; advanced designs in this document do not imply MVP implementation.

## 1. API goals

FastAPI on `http://127.0.0.1:8000/api/v1`, strictly local. Responses JSON validated by Pydantic; human-readable Vietnamese errors with machine-readable stable code; long tasks queued with Job ID and `202 Accepted`. No Supabase and no remote HTTP for media storage.

## 2. Proposed API endpoints (design, not implemented)

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Backend, DB, worker readiness, no secrets |
| `GET` | `/hardware/capabilities` | CPU/RAM/GPU, ASR device and FFmpeg encoder probes |
| `GET/PATCH` | `/settings` | User roots, resource profile, optional configuration |
| `POST` | `/dialogs/source-file` | Trusted Windows local picker, if implemented; no browser arbitrary path |
| `POST` | `/dialogs/output-folder` | Select output destination in local-only trusted interaction |
| `POST` | `/projects` | New Project |
| `GET` | `/projects` | Paginated Project Library |
| `GET/PATCH/DELETE` | `/projects/{id}` | Details, rename, safe delete with confirmation |
| `POST` | `/projects/{id}/media/import` | Copy/link selected source; validate and probe |
| `POST` | `/projects/{id}/media/relink` | User-authorized relink; hash/metadata verify |
| `GET` | `/projects/{id}/media/{asset_id}/stream` | Range-supported playback, no generic path parameter |
| `POST` | `/projects/{id}/asr/jobs` | Start ASR snapshot Job |
| `GET/PATCH` | `/projects/{id}/asr/runs/{run_id}` | List and review transcript |
| `GET` | `/api/v1/providers/status` | Session-protected provider configuration and configured initial selection; returns no credentials or Account ID. |
| `POST` | `/projects/{id}/translations/jobs` | Start Single-Pass translation with explicitly selected provider or configured default |
| `PATCH` | `/projects/{id}/translations/runs/{run_id}/units` | Bulk optimistic edits |
| `GET` | `/projects/{id}/translations/runs/{run_id}/editor` | Read immutable provider output, draft and active accepted revision |
| `POST` | `/projects/{id}/translations/runs/{run_id}/drafts` | Create/reuse a draft from provider output or active accepted revision |
| `PATCH` | `/projects/{id}/translations/runs/{run_id}/drafts/{revision_id}/units` | Atomic bulk edit with expected lock version and idempotency key |
| `POST` | `/projects/{id}/translations/runs/{run_id}/drafts/{revision_id}/accept` | CAS-accept immutable draft revision |
| `POST` | `/projects/{id}/translations/runs/{run_id}/accept-original` | Accept immutable provider output as a revision |
| `GET` | `/tts/voices?provider=edge` | Current voice options (cacheable) |
| `POST` | `/tts/previews` | Cached sample by config |
| `POST` | `/projects/{id}/tts/jobs` | Generate selected/all stale Units |
| `GET` | `/projects/{id}/tts/activity` | Restore latest TTS Run and active Preview after UI reload |
| `GET` | `/projects/{id}/tts/units/{unit_id}/audio` | Local artifact stream after active-revision check |
| `POST` | `/projects/{id}/sync/plans` | Compute conflict plan |
| `PATCH` | `/projects/{id}/sync/plans/{plan_id}` | Save manual decisions |

SYNC-01 API is project-scoped and session/CSRF protected. Mutations require idempotency and expected plan lock version. A current approved plan is a CAS pointer to an immutable version; stale source/revision/TTS dependencies cannot be approved. Audio endpoints must verify project, plan, Unit and artifact integrity and may reuse existing Range streaming. SYNC must not expose filesystem paths or FFmpeg arguments. These contracts do not authorize RENDER execution.
| `POST` | `/projects/{id}/renders/jobs` | Preview range/full render |
| `GET` | `/projects/{id}/renders/{render_id}` | Output metadata, validation |
| `GET` | `/jobs/{job_id}` | Status, phases, timestamps, metrics |
| `POST` | `/jobs/{job_id}/cancel` | Cooperative + process-tree cancellation |
| `POST` | `/jobs/{job_id}/retry` | Idempotent retry if eligible |
| `GET` | `/jobs/events` | SSE stream, optional fallback polling |
| `POST` | `/projects/{id}/backup` | V1-only Project backup Job (not required in MVP) |
| `POST` | `/projects/import-backup` | V1-only restore after validation (not required in MVP) |
| `POST` | `/storage/cleanup/preview` | Dry-run reclaimable inventory |
| `POST` | `/storage/cleanup/execute` | Confirmed scoped cleanup only |

## 3. API payload sketches

The translation editor routes above are implemented in the TRANS-01B slice. Mutations require the existing local session, exact Host/Origin and CSRF guards, plus an `Idempotency-Key`; bulk save includes `expected_lock_version` and the complete edit list. Stale locks or active-revision races return a conflict; invalid/duplicate/unknown Unit IDs reject the whole transaction. Drafts are mutable only through bulk save. Provider output and accepted revisions are immutable. The editor GET is read-only and returns source Units, current draft (if any), and active accepted revision separately.

TTS-LOCAL-01 exposes the following concrete routes; they supersede the earlier TTS sketches in the table above:

| Method | Path | Contract |
|---|---|---|
| `GET` | `/api/v1/providers/vieneu/status` | Session-protected local SDK, cache, CUDA and preset probe. `refresh=true` repeats the probe. |
| `POST` | `/api/v1/projects/{project_id}/tts/jobs` | Session + CSRF + Idempotency-Key; requires the current accepted TranslationRevision and accepts `voice`, `speed` and `batch_size`; creates one immutable batch Run/Job snapshot. |
| `GET` | `/api/v1/projects/{project_id}/tts/runs/current` | Active Run matching current input and pointer, or null. |
| `GET` | `/api/v1/projects/{project_id}/tts/activity` | Latest activity, active preview, Project settings and Run history independent of engine status. |
| `GET` | `/api/v1/projects/{project_id}/tts/runs/{run_id}` | Project-scoped Run and verified per-Unit artifact metadata. |
| `POST` | `/api/v1/projects/{project_id}/tts/previews` | Local preview Job/cache using the same voice and speed contract. |
| `GET` | `/api/v1/projects/{project_id}/tts/previews/{job_id}` | Preview Job and verified artifact reference. |
| `GET/HEAD` | `/api/v1/projects/{project_id}/tts/runs/{run_id}/units/{unit_id}/audio` | Verified Project-owned Unit artifact with single-byte HTTP Range support. |
| `GET/HEAD` | `/api/v1/projects/{project_id}/tts/artifacts/{artifact_id}/audio` | Verified preview artifact by ID; no filesystem path input. |

Mutation and read routes use the existing exact localhost Host/Origin/session/CSRF boundary. Audio paths are never returned. Job cancel/retry use `/api/v1/jobs/{job_id}/cancel` and `/retry` with project ownership checked. HTTP Range streams verified WAV and historical MP3 with the matching MIME type.

UI-02 adds `POST /api/v1/media/project-preflight-selections` (trusted picker + FFprobe, session-bound short-lived token), `POST /api/v1/projects/from-video-selection` (atomic Project/source selection/Import Job creation, protected by CSRF and idempotency), and `GET /api/v1/projects/{project_id}/jobs` (read-only persisted Job/Attempt details with bounded pagination plus full-Project counts and total attempt runtime). `GET /api/v1/projects` includes nullable source summary and persisted Job counts for the Home library. No event store was introduced: the Activity view derives display events from stored Job/Attempt timestamps and status only.

Translation Run responses include an immutable `pass_strategy` (`SINGLE_PASS` for new production Runs, `TWO_PASS` for existing Runs) and Unit `final_text`. Single-Pass results leave `pass1_text` and `pass2_text` null; clients render `final_text` and must not infer a second generation. Historical provider responses preserve their original strategy values.

LOCAL-01A exposes `GET /api/v1/translations/status` and accepts `POST /api/v1/projects/{project_id}/translations/jobs` with an accepted transcript revision and `target_language: "vi"`. Creation snapshots model/runtime/prompt policy and Canonical Unit count/hash without embedding dialogue. The request uses the existing session, CSRF, project scope and idempotency controls. A claimed `local_translation` Job starts the owned runtime; no configuration/status request loads the model. Historical provider/model/route/adapter/strategy provenance remains readable. Gemini and Cloudflare execution is retired, and their historical Job retry remains blocked.

MEDIA-01C implements `DELETE /api/v1/projects/{project_id}` with session, CSRF, `Idempotency-Key`, and `{expected_lock_version}`; it returns 204 when it can logically remove the Project and rejects active Jobs or stale versions. `DELETE /api/v1/projects/{project_id}/media/{asset_id}` takes the same guards and asset lock version. Neither endpoint removes files or historical rows. Deleted Project routes return 404, issued picker selections are revoked, and a Project cannot start another Import while it has an undeleted asset or an active import Job. Existing multi-asset Projects remain listable for deletion/relink review.

TTS-LOCAL-01 uses one durable Attempt per execution, publishes per-Unit progress, counts SDK batch calls and reports peak memory reserved by PyTorch. Retirement recovery blocks Edge Job create, claim and retry and retains its verified history.

Migration v23 adds `provider_strategy_version` and redacted historical per-request fields to `translation_provider_calls`. Migration v24 adds Local request/cursor persistence; request rows keep status, range, token counts and safe error codes, never prompt, dialogue, response or key material. No new provider-call ledger is written for Local inference.

```json
{
  "job_id": "uuid",
  "status": "queued",
  "kind": "tts_generate",
  "project_id": "uuid",
  "input_fingerprint": "sha256-hex",
  "requested_units": ["unit-uuid"],
  "config_snapshot": {"provider":"edge", "voice":"vi-VN-NamMinhNeural", "rate_percent":0}
}
```

```json
{
  "error": {
    "code": "translation_revision_conflict",
    "message": "Bản dịch đã thay đổi. Vui lòng tải lại để đối chiếu.",
    "retryable": false,
    "details": {"unit_id": "uuid"}
  }
}
```

Pseudocode only; actual schema is versioned, identifiers are valid UUIDs, no arbitrary directory path in media stream endpoints.

## 4. State machines

```mermaid
stateDiagram-v2
  [*] --> QUEUED
  QUEUED --> RUNNING
  RUNNING --> READY
  RUNNING --> FAILED
  RUNNING --> CANCEL_REQUESTED
  CANCEL_REQUESTED --> CANCELLED
  RUNNING --> INTERRUPTED
  INTERRUPTED --> QUEUED: reconcile + eligible retry
  FAILED --> QUEUED: explicit retry
  READY --> [*]
  CANCELLED --> [*]
```

`Job.status` separate from `Artifact.status` and `Run.status`. A TTS Job can still run while individual Unit artifacts are READY. Translation draft can be REVIEW_REQUIRED while ASR Run remains READY.

## 5. SQLite Job claim — MVP simple owner; lease/heartbeat as V1 enhancement

A dedicated scheduler claims using a short write transaction. Example:

```sql
BEGIN IMMEDIATE;
-- SELECT top eligible job with status queued, priority and resource policy;
-- UPDATE jobs SET status='running', owner_process=?, attempt_count=... WHERE id=? AND status='queued'; -- MVP only
-- INSERT job_attempts(...);
COMMIT;
```

Keep DB transactions short during local inference and FFmpeg processing. Startup reconciles interrupted attempts and checks published artifacts before retry. The worker reuses verified matching Units. Advanced lease-token heartbeats remain a V1 design if multiple claimers are introduced.

## 6. Concurrency

- Resource scheduler restricts heavy GPU/CPU/disk tasks; Local Translation and VieNeu share exclusive runtime lifecycle ownership.
- Duplicate request: idempotency key and input fingerprint; existing running job returned instead of launching duplicates.
- Cancel: flag in DB, event to worker, terminate child process tree if unresponsive after grace period; failed cancels remain explicit.
- Error handling: transient retry with jitter; permanent invalid input/key/quota/corrupted source -> FAILED/REVIEW_REQUIRED.

## 7. Media streaming details

Use secure `GET .../stream`, `206 Partial Content`, correct `Content-Range`, MIME from FFprobe/media whitelist, `Accept-Ranges`, reasonable cache validator. Never expose generic absolute `?path=` endpoint or open unrestricted file; check Project membership and local loopback origin. Handle media while writer still producing via immutable versioned files only.

## 8. Client interaction

TanStack Query refreshes safe read endpoints; SSE or polling for progress. UI uses request generations to ignore late responses. Dirty edits persist in local UI until explicit Save All; on revision conflict show diff/resolve, don't discard local draft.

## 9. Observability

Implemented TTS reliability controls use the shared Job/Attempt lifecycle. Batch creation updates the TTS stage input and creates the Job, immutable Run and Units in one SQLite transaction. The Job snapshot stores configuration and source/revision identity plus Unit count/hash; Unit dialogue remains in `tts_run_units`. Synthesis uses a process-wide minimum one-second request start interval, at most three concurrent calls, and up to three rounds with at least five seconds between retry rounds. Only failed retryable Units are retried; verified Units remain reusable. Per-call `tts_provider_calls` rows retain timing, safe error metadata, HTTP status and Retry-After without source text or URLs. Startup recovery marks in-flight calls interrupted and requeues only in-flight Units while preserving verified audio. G5 remains pending owner acceptance.

Job diagnostics contain IDs, timestamps, stage, duration, device and stable error codes. Keep dialogue and credentials out of logs. Track real completed Units, cold/warm execution times and measured GPU usage where available.
# RENDER-01 production slice (2026-12-13)

- `GET /api/v1/projects/{project_id}/render/readiness`
- `GET /api/v1/projects/{project_id}/render/history`
- `POST /api/v1/projects/{project_id}/render/jobs` (session + CSRF + idempotency; requires active approved SyncPlan)
- `GET|HEAD /api/v1/projects/{project_id}/render/artifacts/{artifact_id}/video` (verified project-scoped MP4)

`video_render` and `render_preview` reuse the existing JobService queue, Attempt state and ArtifactPublicationService; only a full render activates the render-stage CAS. Schema v30 stores verified render history; v31 stores session-bound output selections and independent named-export outcomes; v32 stores immutable subtitle review revisions and OCR observations. The project-scoped subtitle API supports preparation Job status/cancel, Fixed no-OCR geometry revisions, Dynamic grouped decisions, seek metadata, approval CAS and currentness checks. The native folder picker returns an opaque selection token bound to session, Project, purpose, expiry and directory identity; the lifetime is 30 minutes to cover preparation, review and preview. The render request never accepts a client path. Managed MP4 export verifies SHA-256/size and atomically publishes without overwrite. A retry can copy again only from a verified managed artifact. Startup reconciles `PENDING` exports: matching destination bytes are marked EXPORTED; incomplete or missing copies become FAILED for safe retry. Preview uses the production RenderEngine with a canonical ≤10-second plan prefix and does not change render history or the active render pointer. OCR and render are cancellable through Jobs; rendering uses a real NVENC smoke probe and records NVENC or controlled libx264 fallback. Browser/native dialog visual acceptance and full render-specific cancel/restart/retry matrix remain separate verification items. See `docs/RENDER-01_IMPLEMENTATION_REPORT.md`.
