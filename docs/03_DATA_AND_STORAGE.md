# 03 — SQLite Data Model, Local Storage, Revision & Backup

> **Phase rule:** `14_SCOPE_BASELINE.md` defines mandatory MVP vs V1/V2 scope; advanced designs in this document do not imply MVP implementation.

## 1. Goals

Maintain user edits and processing artifacts across application restarts, crashes and selective reruns, with no Supabase. Never discard accepted data when regenerating. SQLite handles small structured records; large media is stored as local files.

## 2. Tables (logical schema)

| Table | Core columns / invariant |
|---|---|
| `projects` | `id UUID PK`, `name`, `status`, `created_at`, `updated_at`, `active_source_asset_id`, `active_transcription_run_id`, `active_translation_revision_id`, `active_tts_run_id`, `active_sync_plan_id`, `active_render_id` |
| `media_assets` | `id`, `project_id`, `role SOURCE/OUTPUT/PREVIEW`, `import_mode COPY/LINK`, `relative_path` or approved external path, `size`, `sha256`, duration_us, streams JSON, verified_at |
| `projects` / `media_assets` | Schema v26 adds nullable `deleted_at`. Deletion is logical; files, artifacts, runs, revisions and Job/Attempt history remain. Normal Project/API access filters deleted records. A Project may have one undeleted source video; processing-source deletion clears the pointer and increments its generation. |
| `project_preflight_selections` | Schema v28 stores a short-lived, single-use, session-bound hash token and file identity for video preflight before Project creation. It is not a Project/media record; cancellation or expiry creates no Project or Import Job. Confirmation revalidates identity and commits Project, source selection and Import Job atomically. |
| `transcription_runs` | `id`, `project_id`, `source_asset_id`, model/device/language/VAD config JSON, immutable provenance, status |
| `segments` | `id`, `run_id`, position, start_us, end_us, source_text, confidence/flags; unique(run_id,position), start < end |
| `translation_runs` | Schema v24 adds `local` as a provider while preserving historical Gemini/Cloudflare provenance. Local Runs use SINGLE_PASS and `provider_sdk_version=NULL`; existing provenance is not rewritten. |
| `local_translation_state` | One row per local Run: next uncommitted position, default 80 with per-Run 60/40/20 fallback limit, and bounded runtime-restart state. |
| `local_translation_requests` | Immutable request identity and terminal execution records per Run/Attempt, including measured token budget/counts, HTTP status, finish reason, line counts, diagnostic/fallback/restart decisions; at most one RUNNING request per Run. No response text is stored. |
| `translation_units` | `id`, `run_id`, ordered index, start_us/end_us, `source_segment_ids`, proposed_text, final_text, revision, status |
| `translation_edits` | `id`, `unit_id`, old/new text, revision, author=local, timestamp, optional reason |
| `tts_runs` | Implemented by migration v18: immutable accepted-revision/source/config snapshot, producer Job, dependency generations, provider/adapter/synthesis versions and aggregate status. |
| `tts_run_units` | Implemented by migration v18: ordered Unit and source/revision mapping, exact accepted text, timing, synthesis fingerprint, per-Unit state, retryability and verified Artifact reference. A source Segment may appear in more than one Unit when accepted RevisionSegments split a CoverageGroup; each RevisionSegment ID appears once. |
| `tts_preview_cache` | Bounded lookup for verified preview artifacts; previews are separate from translation Unit results. |
| `artifacts` | Shared immutable publication table. VieNeu uses `vieneu_raw`, `vieneu_audio`, `vieneu_preview` and `tts_run_manifest`. Legacy `tts_audio` and `tts_preview` remain readable; migration v19 adds a content fingerprint distinct from the producing Job input fingerprint. |
| `translation_provider_calls` | Per-physical-request provenance includes route, provider strategy/adapter version, per-request latency, total provider-operation latency, Attempt elapsed at capture, request-body bytes, output budget, timeout exception class/phase, actual usage when returned, status and sanitized error code. Credentials and transcript request/response bodies are excluded. |
| `sync_plans` | Schema v29 additive history: `id`, project/job/generation, DRAFT/APPROVED/STALE/CONFLICT lifecycle, source hash/generation, accepted translation fingerprint, TTS Run/manifest, canonical policy/dependency/plan JSON and digest. Approved row is immutable; prior plans remain history. |
| `project_active_sync_plans` | Schema v29 CAS pointer to the current approved immutable plan, with generation and lock version. No old Project data is rewritten. |
| `render_runs` | Schema v30 verified render history: producer Job/Attempt, MP4 Artifact, SyncPlan identity, input snapshot, options, encoder, planned/actual duration, output geometry, verification metadata, SHA-256, file size and timestamps. Render output bytes remain immutable managed artifacts. |
| `render_runs` | `id`, `sync_plan_id`, profile, filtergraph path, output_asset_id, ffprobe report, status |
| `render_output_selections` | Schema v31 short-lived single-use output folder selection; stores only server-side path, session/project binding, directory identity and reservation state. The client receives an opaque token, never a trusted path input. |
| `render_export_records` | Schema v31 records named MP4 publication separately from immutable render artifact/Job status, including destination identity, status, SHA-256, size and failure/missing state. |
| `subtitle_review_revisions` / `project_subtitle_reviews` | Schema v32 stores immutable, source/transcript/approved-SyncPlan-bound Fixed or Dynamic subtitle review revisions and draft/active CAS pointers. Only an explicitly approved current revision is renderable. |
| `subtitle_observation_cache` | Schema v32 caches OCR observations by source/model/sampling identity; it does not auto-approve subtitle events. |
| `jobs` / `job_attempts` | kind, project, input fingerprint, status, attempts, local_process_owner (V1 may add heartbeat/lease), stage, started/ended, error_code |
| `project_settings` / `app_settings` | typed JSON config with schema version, per-run snapshots; secrets stored separately |
| `artifact_dependencies` | parent fingerprint, child ID; for invalidation and incremental reruns |
| `backup_manifests` | ID, project, created_at, file inventory, content sha256, schema version, completeness |

Relationships: one active Project -> at most one undeleted source video -> historical Runs -> Segments/Translation Units/TTS artifacts -> versioned SyncPlan/Canonical TimeMap -> future render. SYNC-01 uses verified raw/effective WAV lineage; adjusted WAVs are distinct immutable artifacts and never mutate a TTS Run/manifest. Deleted source rows and existing Run rows remain as history; approved-plan activation is CAS guarded.

Migrations v20–v23 preserve historical provider metadata and request diagnostics. Migration v24 safely rebuilds only Translation Run/Unit tables to allow provider `local`, nullable SDK provenance and nullable `chunk_no`, and adds Local execution tables/guards. It preserves explicit indexes, triggers, rows, foreign keys and fingerprints, then checks foreign keys and database integrity before commit.

Migration v29 creates additive SYNC plan history and the approved-plan pointer. Migration v30 creates additive `render_runs`; v31 adds output directory selection and export history; v32 adds immutable subtitle review revisions, pointers and OCR observation cache; v33 rebuilds only `local_translation_state` to admit 80/60/40/20 and adds nullable per-request diagnostic fields. Existing Run, Unit, request and Project rows are retained, and older Job snapshots retain their 80/60 fallback policy on recovery. No prompt, model or execution setting is rewritten. Migration tests run integrity and foreign-key checks before commit. Render history metadata is written in the same verified artifact publication hook; the active `render` stage pointer uses JobService CAS. Named exports copy from verified managed artifacts to a same-directory temporary file, verify size/SHA-256, then publish without overwriting an existing file. Startup reconciles interrupted export records against the authoritative verified artifact.

Migration v26 adds logical deletion timestamps to Projects and MediaAssets and permits a processing-source row to represent `UNSELECTED` while preserving its monotonically increasing generation. Delete operations are transactional and CAS-guarded; they revoke issued selections and invalidate active downstream pointers without unlinking or removing media files.

## 3. Example invariants

- `end_us > start_us >= 0`, `position >= 0`, foreign keys valid. Any overlap is represented and reviewed, not silently collapsed.
- `source_segment_ids` for a Translation Unit is non-empty, ordered, refers to same ASR Run, and the set of active source IDs is completely covered exactly as chosen mapping strategy requires.
- `final_text` edit increments revision by compare-and-swap: `UPDATE ... WHERE id=? AND revision=?`, reject 0 rows as conflict.
- `tts_artifact` READY only if target file exists, decodes, nonzero speech where text nonempty, size/hash/duration match DB.
- New TTS Units publish WAV/PCM s16le/48 kHz/mono only after FFprobe, full FFmpeg decode, sample-count and non-silence checks. SHA-256 binds the published file. The WAV validator is versioned separately from the historical MP3 validator.
- Schema v27 adds `tts_project_settings`, `vieneu_audio_lineage` and a verified cache index. Lineage references both immutable raw and effective Artifacts, the speed and processing version. Run identity holds the revision and generations. Raw cache identity excludes tempo and revision ID. The manifest records effective sample count and duration for SYNC.
- Schema v29 adds `sync_plans` and `project_active_sync_plans`, after v28. Schema v30 adds `render_runs`; schema v31 adds output selection/export records; schema v32 adds subtitle review/cache storage; schema v33 adds Local Translation fallback/diagnostic capacity while preserving records and old execution snapshots.
- `render_run` READY only if MP4 exists, playable streams present, reported duration within accepted tolerance, output checksum computed.

## 4. Local path scheme

```text
<User-chosen DataRoot>/
  app.db
  projects/<project_uuid>/
    source/<asset_id>.<ext>
    asr/<run_id>/transcript.json
    translations/<run_id>/snapshot.json
    tts/<run_id>/<unit_id>.<ext>
    sync/<plan_id>/plan.json
    render/<render_id>/preview.mp4
    render/<render_id>/output.mp4
    logs/<job_id>.jsonl
  cache/models/<model_id>/
  cache/preview_tts/<fingerprint>.mp3
  scratch/<job_id>/
  backups/
```

Project source **COPY**: adopt file by streamed copy and probe; source retained in managed project dir. **LINK**: store owner-approved absolute path and fingerprint; show missing status if moved; do not delete linked file even when deleting Project. A `data_root` outside source repo is mandatory. Output export may copy from managed `render/<id>` to a user-selected output folder; record both paths.

## 5. Atomic artifact publication

1. Worker creates `scratch/<job_id>/candidate.<ext>`.
2. Write/flush/close file; independent validation (`ffprobe`, media duration, format, non-silence where required), checksum.
3. Move candidate to immutable `projects/<id>/<kind>/<run_id>/...` within same filesystem when possible.
4. Database transaction adds immutable artifact, updates Job stage/active pointer if input versions still match; commit.
5. Recovery reconciles orphan files/DB rows after crash. Never publish an incomplete artifact.

For cross-volume destination, copy+verify to temp at final volume then atomic rename. Source stays until successful verification.

## 6. SQLite operational policy

- `PRAGMA foreign_keys=ON`; WAL on local SSD/NVMe, `busy_timeout` configured; each process opens its own connection; no shared cross-process connection object.
- Avoid long transactions holding write lock while running inference/network I/O. Claim/update quickly; inference outside transaction.
- For MVP job claiming, acquire a short write transaction (`BEGIN IMMEDIATE`), select eligible work, mark running and create an attempt atomically under one local worker owner. Lease/heartbeat may be added in V1 if multi-worker contention requires it.
- Migrations strictly versioned, backed up before destructive schema changes; no network mounted SQLite WAL file.
- On application close/backup, use SQLite online backup API, ensure consistency of associated files using manifest.

## 7. Version/fingerprint strategy

`fingerprint = SHA256(canonical_json({input_ids+hashes, relevant_config, tool_id, model_version, normalization_version}))`.

Sample invalidations:

| Change | Reuse | Invalidate |
|---|---|---|
| Subtitle font/color | ASR, Translation, TTS, Sync | Render only |
| Voice/rate on Unit 4 | Other Unit TTS artifacts | Unit 4 TTS, Sync, Render |
| Edit Translation Unit 4 | ASR and other Units | Unit 4 TTS + downstream |
| Change ASR model | Source video | New ASR and dependent stages; preserve old Runs |
| Change output path | All processing results | Export file copy only |
| Change background audio mix | ASR/Translation/TTS | Render plan/output |

## 8. Backup/restore — V1 (not a mandatory MVP feature)

- `.autodubpack` (ZIP or folder bundle) includes consistent SQLite project export, source (or references and missing warning), translations, verified TTS, selected render(s), SHA-256 manifest and version metadata.
- If backing up linked external source, prompt Copy-into-backup vs references-only; warn when not portable.
- Restore to staging, verify checksums/schema, resolve ID/path collisions, transactionally activate; never overwrite an existing Project silently.
- When V1 backup is implemented, it must be tested with reopen/play/edit/render on fresh destination. MVP already needs atomic writes and safe startup recovery. No destructive auto-cleanup of original or final results.

## 9. Storage policy

App can report reclaimable `scratch`, previews, obsolete model downloads (with approval), and orphaned failed artifacts. **Never default-delete** source video, final MP4, accepted revision history or currently referenced verified TTS. Old intermediate Runs are only removable through an explicit impact preview and dependency graph.
