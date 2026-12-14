"""Minimal loopback API skeleton with a development-only local session."""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
import sqlite3
import threading
import secrets
import time
import uuid
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, field_validator
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from app.database import Database, IdempotencyConflict, utc_now
from app.artifacts import ArtifactError, ArtifactPublicationService
from app.jobs import JobConflict, JobInputError, JobNotFound, JobService
from app.recovery import StartupRecovery
from app.media import FFprobe, LinkManifestValidator, MediaError, MediaImportService, MediaImportWorker, SourceVideoValidator, parse_single_byte_range
from app.asr import ASRConfig, ASRError, ASRService, ASRWorker, TranscriptArtifactValidator
from app.transcripts import TranscriptError, TranscriptService
from app.translation import TranslationError, TranslationService, TranslationArtifactValidator
from app.translation_revisions import TranslationRevisionError, TranslationRevisionService
from app.tts import TTSError, TTSService, TTSWorker
from app.sync import SyncError, SyncService, SyncWorker
from app.sync_domain import SyncInputError, SyncPolicy
from app.vieneu_worker import DEFAULT_VOICE
from app.translation.worker import LocalTranslationService, LocalTranslationWorker
from app.render_core import RenderEngine, RenderError
from app.render_jobs import RenderJobService, RenderMP4Validator, RenderWorker
from app.subtitle_review import SubtitlePreparationWorker


SESSION_COOKIE = "autodub_session"
SESSION_TTL_SECONDS = 8 * 60 * 60
BOOTSTRAP_TTL_SECONDS = 60


@dataclass
class Session:
    csrf_token: str
    expires_at: float


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value):
        if isinstance(value, str):
            value = value.strip()
        return value

class ProjectCreateFromVideo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    selection_id: str = Field(min_length=32, max_length=128)
    mode: Literal["COPY", "LINK"] = "LINK"

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value):
        return value.strip() if isinstance(value, str) else value

class ProjectPreflightRead(BaseModel):
    selection_id: str
    display_name: str
    file_size: int
    metadata: dict[str, object]
    expires_in_seconds: int


class ProjectCreated(BaseModel):
    id: uuid.UUID
    lock_version: int

class ProjectDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lock_version: int = Field(ge=1)

class MediaDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lock_version: int = Field(ge=1)


class RenderJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sync_plan_id: uuid.UUID
    output_directory_selection_id: str = Field(min_length=32, max_length=128)
    filename: str = Field(min_length=5, max_length=180)
    horizontal_flip: bool = False
    mute_original_audio: bool = False
    replace_subtitles: bool = False


class RenderOutputSelectionRenewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selection_id: str = Field(min_length=32, max_length=128)


class RenderPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sync_plan_id: uuid.UUID
    horizontal_flip: bool = False
    mute_original_audio: bool = False
    replace_subtitles: bool = False


class RenderExportRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    output_directory_selection_id: str = Field(min_length=32, max_length=128)
    filename: str = Field(min_length=5, max_length=180)


class ManualSubtitleRectangle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    left: float = Field(ge=0, le=1)
    top: float = Field(ge=0, le=1)
    right: float = Field(gt=0, le=1)
    bottom: float = Field(gt=0, le=1)


class ManualSubtitleInterval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)


class ManualFixedSubtitleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sync_plan_id: uuid.UUID
    expected_lock_version: int = Field(ge=0)
    rectangle: ManualSubtitleRectangle
    intervals: list[ManualSubtitleInterval] = Field(default_factory=list, max_length=1000)


class ApproveSubtitleReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lock_version: int = Field(ge=1)
    expected_active_generation: int = Field(ge=0)


class SubtitlePreparationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sync_plan_id: uuid.UUID
    detection_mode: Literal["FIXED_REGION", "DYNAMIC_REGION"]


class DynamicSubtitleDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sync_plan_id: uuid.UUID
    preparation_job_id: uuid.UUID
    expected_lock_version: int = Field(ge=0)


class DynamicSubtitleDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str = Field(min_length=8, max_length=80)
    decision: Literal["ACCEPT", "REJECT"]
    polygon: list[tuple[float, float]] | None = Field(default=None, min_length=4, max_length=16)
    translation_unit_ids: list[str] | None = Field(default=None, max_length=100)


class DynamicSubtitleReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sync_plan_id: uuid.UUID
    expected_revision_id: uuid.UUID
    expected_lock_version: int = Field(ge=1)
    decisions: list[DynamicSubtitleDecision] = Field(min_length=1, max_length=2000)


class ProjectRead(BaseModel):
    id: uuid.UUID
    name: str
    status: str
    created_at: str
    updated_at: str
    lock_version: int
    schema_version: int
    source_display_name: str | None = None
    source_duration_us: int | None = None
    source_mode: str | None = None
    source_status: str | None = None
    job_count: int = 0
    active_job_count: int = 0


class ProjectListResponse(BaseModel):
    items: list[ProjectRead]
    limit: int
    offset: int


class JobAttemptRead(BaseModel):
    id: uuid.UUID
    attempt_no: int
    schema_version: int
    status: str
    started_at: str
    ended_at: str | None
    error_code: str | None
    retryable: bool
    retry_after_at: str | None = None
    progress: dict[str, object] | None


class JobRead(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    kind: str
    input_fingerprint: str
    status: str
    cancel_requested: bool
    lock_version: int
    schema_version: int
    created_at: str
    updated_at: str
    attempt: JobAttemptRead | None
    attempts: list[JobAttemptRead]
    progress: dict[str, object] | None
    error_code: str | None
    retry_available: bool = False
    retry_block_reason: str | None = None


class EmptyJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RetryJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_status: Literal["FAILED", "INTERRUPTED"]


class TTSOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    voice: str = Field(default=DEFAULT_VOICE, min_length=1, max_length=128)
    speed: float = Field(default=1.2, ge=0.8, le=1.5, strict=True)
    batch_size: int = Field(default=16, ge=1, le=16, strict=True)


class TTSJobRequest(TTSOptions):
    translation_revision_id: uuid.UUID


class TTSPreviewRequest(TTSOptions):
    text: str = Field(min_length=1, max_length=4000)


class SyncPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    algorithm: Literal["adaptive_balanced"] = "adaptive_balanced"
    algorithm_version: int = Field(default=1, strict=True)
    allow_video_slowdown: bool = Field(default=True, strict=True)
    normal_max_audio_rate_centi: int = Field(default=145, strict=True)
    normal_min_video_rate_centi: int = Field(default=85, strict=True)
    extended_limits_enabled: bool = Field(default=False, strict=True)
    extended_max_audio_rate_centi: int = Field(default=150, strict=True)
    extended_min_video_rate_centi: int = Field(default=75, strict=True)
    audio_rate_step_centi: int = Field(default=5, strict=True)
    video_balance_weight_milli: int = Field(default=500, strict=True)
    audio_only_overflow_threshold_milli: int = Field(default=200, strict=True)
    max_gap_usage_us: int = Field(default=500_000, strict=True)
    manual_shift_limit_us: int = Field(default=500_000, strict=True)
    allow_video_speedup: bool = Field(default=False, strict=True)
    allow_narration_overlap: bool = Field(default=False, strict=True)
    allow_audio_truncation: bool = Field(default=False, strict=True)

    def domain(self) -> SyncPolicy:
        policy = SyncPolicy(**self.model_dump())
        policy.validate()
        return policy


class SyncJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policy: SyncPolicyRequest = Field(default_factory=SyncPolicyRequest)


class SyncApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lock_version: int = Field(ge=1, strict=True)


class SyncUnitOverrideRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit_id: uuid.UUID
    audio_rate_centi: int | None = Field(default=None, strict=True)
    video_rate_centi: int | None = Field(default=None, strict=True)
    offset_us: int | None = Field(default=None, strict=True)
    reset: bool = Field(default=False, strict=True)


class SyncPlanPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lock_version: int = Field(ge=1, strict=True)
    overrides: list[SyncUnitOverrideRequest] = Field(max_length=10_000)


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selection_id: str = Field(min_length=32, max_length=128)
    mode: Literal["COPY", "LINK"]


class RelinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selection_id: str = Field(min_length=32, max_length=128)
    expected_lock_version: int = Field(ge=1)


class ASRJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    language: Literal["auto", "en", "zh"] = "auto"
    allow_model_download: bool = False


class TranslationJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accepted_transcript_revision_id: uuid.UUID
    target_language: Literal["vi"] = "vi"


class ProcessingSourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    media_asset_id: uuid.UUID
    expected_generation: int = Field(ge=0)


class TranscriptRevisionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_run_id: uuid.UUID | None = None
    parent_revision_id: uuid.UUID | None = None


class TranscriptSegmentEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row_id: uuid.UUID
    text: str | None = None
    start_us: int | None = None
    end_us: int | None = None


class TranscriptRevisionSave(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lock_version: int = Field(ge=1)
    edits: list[TranscriptSegmentEdit] = Field(min_length=1, max_length=10000)


class TranscriptSplitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lock_version: int = Field(ge=1)
    split_at_codepoint: int
    split_at_us: int


class TranscriptMergeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lock_version: int = Field(ge=1)
    merged_text: str


class TranscriptReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lock_version: int = Field(ge=1)


class TranscriptAcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lock_version: int = Field(ge=1)
    expected_active_revision_id: uuid.UUID | None = None


class TranslationDraftCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_accepted_revision_id: uuid.UUID | None = None


class TranslationUnitEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit_id: uuid.UUID
    text: str = Field(max_length=200000)


class TranslationDraftSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lock_version: int = Field(ge=1)
    edits: list[TranslationUnitEdit] = Field(max_length=10000)


class TranslationDraftAcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lock_version: int = Field(ge=1)
    expected_active_revision_id: uuid.UUID | None = None


class TranslationAcceptOriginalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_active_revision_id: uuid.UUID | None = None


def _is_loopback(address: str | None) -> bool:
    if not address:
        return False
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def create_app(
    bootstrap_secret: str | None = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    allowed_origin: str = "http://127.0.0.1:5173",
    clock: Callable[[], float] = time.monotonic,
    data_root: Path | str | None = None,
) -> FastAPI:
    """Create the app; a missing bootstrap secret leaves session bootstrap disabled."""
    if host != "127.0.0.1":
        raise ValueError("The development API must bind to IPv4 loopback only.")
    if port != 8000 or allowed_origin != "http://127.0.0.1:5173":
        raise ValueError("The development skeleton uses fixed backend and UI ports/origin.")
    database = Database(data_root)
    artifact_service = ArtifactPublicationService(database)
    job_service = JobService(database, artifact_service)
    ffprobe = FFprobe(os.environ.get("FFPROBE_PATH"))
    artifact_service.validators.update({"source_video": SourceVideoValidator(ffprobe), "media_link_manifest": LinkManifestValidator()})
    media_service = MediaImportService(database, job_service, artifact_service, ffprobe)
    media_worker = MediaImportWorker(media_service)
    artifact_service.validators["transcript_json"] = TranscriptArtifactValidator()
    asr_service = ASRService(database, job_service, artifact_service, media_service)
    asr_worker = ASRWorker(asr_service)
    transcript_service = TranscriptService(database)
    artifact_service.validators["translation_json"] = TranslationArtifactValidator(database)
    translation_service = TranslationService(database, job_service)
    gpu_lock = threading.Lock()
    local_translation_service = LocalTranslationService(database, job_service, artifact_service, gpu_lock=gpu_lock)
    local_translation_worker = LocalTranslationWorker(local_translation_service)
    translation_revision_service = TranslationRevisionService(database)
    tts_service = TTSService(database, job_service, artifact_service, translation_revision_service, gpu_lock=gpu_lock)
    tts_worker = TTSWorker(tts_service, gpu_lock, lambda: local_translation_service.cleanup_blocked)
    sync_service = SyncService(database, job_service, artifact_service, media_service, translation_revision_service, tts_service)
    sync_worker = SyncWorker(sync_service)
    render_service = RenderJobService(database, job_service, artifact_service, sync_service, RenderEngine(ffprobe_executable=os.environ.get("FFPROBE_PATH")))
    render_worker = RenderWorker(render_service)
    render_preview_worker = RenderWorker(render_service, job_kind="render_preview")
    subtitle_preparation_worker = SubtitlePreparationWorker(render_service.subtitle_reviews, artifact_service)
    artifact_service.validators["render_mp4"] = RenderMP4Validator(os.environ.get("FFPROBE_PATH"))
    artifact_service.validators["render_preview_mp4"] = artifact_service.validators["render_mp4"]
    startup_recovery = StartupRecovery(database, job_service, artifact_service)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        nonlocal secret_deadline
        database.initialize()
        _app.state.recovery_report = startup_recovery.reconcile()
        _app.state.recovery_report["media_assets_recovered"] = media_service.reconcile_pending_assets()
        media_worker.start()
        asr_worker.start()
        local_translation_worker.start()
        tts_worker.start()
        sync_worker.start()
        render_worker.start()
        render_preview_worker.start()
        subtitle_preparation_worker.start()
        secret_deadline = clock() + BOOTSTRAP_TTL_SECONDS
        try:
            yield
        finally:
            render_worker.stop()
            render_preview_worker.stop()
            subtitle_preparation_worker.stop()
            sync_worker.stop()
            tts_worker.stop()
            local_translation_worker.stop()
            asr_worker.stop()
            media_worker.stop()

    app = FastAPI(
        title="AutoDub Local API",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.transcript_service = transcript_service
    app.state.translation_service = translation_service
    app.state.local_translation_service = local_translation_service
    app.state.local_translation_worker = local_translation_worker
    app.state.translation_revision_service = translation_revision_service
    app.state.tts_service = tts_service
    app.state.tts_worker = tts_worker
    app.state.sync_service = sync_service
    app.state.sync_worker = sync_worker
    app.state.render_service = render_service
    app.state.render_worker = render_worker
    app.state.render_preview_worker = render_preview_worker
    app.state.subtitle_preparation_worker = subtitle_preparation_worker
    app.state.database = database
    app.state.artifact_service = artifact_service
    app.state.job_service = job_service
    app.state.startup_recovery = startup_recovery
    app.state.media_service = media_service
    app.state.asr_service = asr_service
    expected_host = f"{host}:{port}"
    sessions: dict[str, Session] = {}
    secret_deadline = clock() + BOOTSTRAP_TTL_SECONDS
    bootstrap_consumed = False
    bootstrap_attempts = 0

    @app.middleware("http")
    async def local_security_boundary(request: Request, call_next):
        peer = request.client.host if request.client else None
        if not _is_loopback(peer):
            return JSONResponse(status_code=403, content={"error": "loopback_required"})

        host_headers = request.headers.getlist("host")
        if host_headers != [expected_host]:
            return JSONResponse(status_code=400, content={"error": "invalid_host"})

        origin = request.headers.get("origin")
        if (origin is not None and origin != allowed_origin) or (request.method not in {"GET", "HEAD"} and origin != allowed_origin):
            return JSONResponse(status_code=403, content={"error": "invalid_origin"})

        if request.headers.get("sec-fetch-site") != "same-origin":
            return JSONResponse(status_code=403, content={"error": "invalid_fetch_site"})

        pieces=request.url.path.split("/")
        if len(pieces)>=5 and pieces[1:3]==["api","v1"] and pieces[3]=="projects":
            try: scoped_project=str(uuid.UUID(pieces[4]))
            except (ValueError,AttributeError): scoped_project=None
            is_project_delete=request.method=="DELETE" and len(pieces)==5 and pieces[3]=="projects"
            if scoped_project is not None and not is_project_delete and get_session(request) is not None and database.get_project(scoped_project) is None:
                return JSONResponse(status_code=404,content={"error":{"code":"project_not_found","message":"Project was not found.","retryable":False,"details":None},"request_id":str(uuid.uuid4())})

        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    def get_session(request: Request) -> tuple[str, Session] | None:
        token = request.cookies.get(SESSION_COOKIE)
        if not token:
            return None
        current = sessions.get(token)
        if current is None:
            return None
        if current.expires_at <= clock():
            sessions.pop(token, None)
            return None
        return token, current

    def api_error(status: int, code: str, message: str, *, details=None):
        return JSONResponse(
            status_code=status,
            content={"error": {"code": code, "message": message, "retryable": False, "details": details}, "request_id": str(uuid.uuid4())},
        )

    def require_session(request: Request) -> Session | JSONResponse:
        current = get_session(request)
        if current is None:
            return api_error(401, "session_required", "A local session is required.")
        return current[1]

    def require_mutation_session(request: Request) -> Session | JSONResponse:
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), current.csrf_token):
            return api_error(403, "csrf_invalid", "A valid CSRF token is required.")
        return current

    def job_exception(exc: Exception) -> JSONResponse:
        if isinstance(exc, JobNotFound):
            return api_error(404, "job_not_found", "Job was not found.")
        if isinstance(exc, IdempotencyConflict):
            return api_error(409, "idempotency_key_reused", "The idempotency key was already used with a different request.")
        if isinstance(exc, JobInputError):
            return api_error(422, str(exc), "The Job request is invalid.")
        if isinstance(exc, JobConflict):
            messages = {"retry_cooldown": "Hãy chờ hết thời gian tạm dừng trước khi thử lại.",
                        "job_already_active": "Job dịch cho phiên bản lời thoại này đang chạy.",
                        "job_not_retryable": "Job này không thể tự động thử lại.",
                        "retry_limit_reached": "Job đã hết số lần thử được phép."}
            message = messages.get(exc.code, "The Job cannot make that state transition.")
            return api_error(409, exc.code, message)
        raise exc

    def tts_exception(exc: Exception) -> JSONResponse:
        if isinstance(exc, (JobNotFound, TTSError)):
            code = exc.code if isinstance(exc, TTSError) else "resource_not_found"
            status = 404 if code in {"resource_not_found", "tts_audio_not_ready", "translation_run_not_found"} else 422
            if code in {"translation_revision_stale", "job_already_active", "tts_job_already_active",
                        "idempotency_key_reused", "tts_gpu_busy"}:
                status = 409
            messages = {
                "accepted_translation_revision_required": "Cần duyệt bản dịch trước khi tạo giọng.",
                "translation_revision_stale": "Bản dịch này không còn hiện hành.",
                "tts_voice_unavailable": "Không tìm thấy preset đã chọn trong VieNeu.",
                "tts_audio_not_ready": "Audio Unit chưa sẵn sàng để phát.",
                "tts_python_unavailable": "Kiểm tra AUTODUB_VIENEU_PYTHON.",
                "tts_model_cache_unavailable": "Kiểm tra AUTODUB_VIENEU_CACHE.",
                "tts_model_files_missing": "Cache thiếu model Turbo hoặc tokenizer MOSS đã ghim.",
                "tts_sdk_version_unsupported": "Cần môi trường VieNeu SDK 3.8.7.",
                "tts_dependency_missing": "Môi trường VieNeu thiếu thư viện.",
                "tts_cuda_unavailable": "Không khởi tạo được CUDA trong môi trường VieNeu.",
                "tts_gpu_busy": "AutoDub đang dùng GPU. Thử lại khi tác vụ hiện tại kết thúc.",
                "tts_runtime_ownership_failed": "Không thể giám sát tiến trình VieNeu bằng Windows Job Object.",
                "tts_media_tools_unavailable": "Cần FFmpeg và FFprobe để xử lý và xác minh WAV.",
                "tts_runtime_start_failed": "VieNeu không nạp được model. Kiểm tra cache và môi trường Python.",
                "tts_runtime_timeout": "VieNeu quá thời gian chờ.",
            }
            return api_error(status, code, messages.get(code,"Yêu cầu tạo giọng đọc không hợp lệ hoặc chưa thể thực hiện."))
        if isinstance(exc, (JobConflict, JobInputError, IdempotencyConflict)):
            return job_exception(exc)
        raise exc

    def transcript_exception(exc: TranscriptError | IdempotencyConflict) -> JSONResponse:
        code = exc.code if isinstance(exc, TranscriptError) else "idempotency_key_reused"
        if code in {"transcript_revision_not_found", "transcription_run_not_found", "transcript_segment_not_found"}:
            status = 404
        elif code in {"transcript_revision_conflict", "transcript_active_revision_conflict", "transcript_input_stale", "transcript_revision_immutable", "transcript_parent_not_accepted", "transcript_review_required", "transcript_coverage_group_not_pending", "transcript_merge_incompatible", "transcript_source_coverage_duplicate"} or isinstance(exc, IdempotencyConflict):
            status = 409
        else:
            status = 422
        return api_error(status, code, "Không thể cập nhật lời thoại. Bản nháp đã lưu trước đó vẫn được giữ.")

    def translation_exception(exc: TranslationError | IdempotencyConflict) -> JSONResponse:
        if isinstance(exc, IdempotencyConflict):
            return api_error(409, "idempotency_key_reused", "Khóa yêu cầu đã được dùng cho nội dung khác.")
        return api_error(exc.status, exc.code, {
            "accepted_transcript_required": "Hãy duyệt lời thoại trước khi dịch.",
            "accepted_transcript_stale": "Video hoặc lời thoại đã thay đổi. Hãy tải lại phiên bản hiện hành.",
            "transcript_review_required": "Hãy hoàn tất việc kiểm tra lời thoại trước khi dịch.",
            "translation_unit_coverage_invalid": "Không thể xác minh đầy đủ các câu lời thoại.",
            "translation_no_units": "Không có câu lời thoại cần dịch.",
            "privacy_consent_required": "Cần xác nhận quyền riêng tư cho nhà cung cấp đã chọn.",
            "translation_provider_retired": "Nhà cung cấp dịch này không còn được hỗ trợ.",
            "translation_provider_invalid": "Nhà cung cấp dịch không hợp lệ.",
            "job_already_active": "Job dịch cho phiên bản lời thoại này đang chạy.",
        }.get(exc.code, "Không thể tạo hoặc tải kết quả dịch."))

    def translation_revision_exception(exc: TranslationRevisionError | IdempotencyConflict) -> JSONResponse:
        code = exc.code if isinstance(exc, TranslationRevisionError) else "idempotency_key_reused"
        if isinstance(exc, IdempotencyConflict):
            status = 409
        elif code in {"translation_run_not_found", "translation_revision_not_found", "translation_unit_not_found"}:
            status = 404
        elif code in {"translation_run_not_complete", "translation_run_stale", "translation_revision_conflict",
                      "translation_revision_immutable", "translation_active_revision_conflict", "translation_draft_must_be_reviewed"}:
            status = 409
        else:
            status = 422
        messages = {
            "translation_run_not_complete": "Bản dịch chưa hoàn tất; chưa thể sửa hoặc duyệt.",
            "translation_run_stale": "Đầu vào dịch không còn hiện hành. Hãy tải lại kết quả mới nhất.",
            "translation_revision_conflict": "Bản nháp đã được cập nhật ở nơi khác. Nội dung đang nhập vẫn được giữ; hãy tải lại để đối chiếu.",
            "translation_active_revision_conflict": "Bản đã duyệt hiện hành vừa thay đổi. Hãy tải lại trước khi duyệt.",
            "translation_revision_coverage_invalid": "Không thể xác minh đủ các Unit của bản dịch.",
            "invalid_translation_text": "Mỗi Unit cần có nội dung hợp lệ và không được để trống.",
            "translation_text_too_large": "Nội dung Unit quá dài để lưu trong một lần.",
            "translation_revision_immutable": "Bản đã duyệt không thể sửa trực tiếp. Hãy tạo bản nháp mới.",
        }
        return api_error(status, code, messages.get(code, "Không thể lưu hoặc duyệt bản dịch. Bản nháp đã lưu trước đó vẫn được giữ."))

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError):
        details = [{"field": ".".join(str(part) for part in error["loc"] if part != "body"), "type": error["type"]} for error in exc.errors()]
        return api_error(422, "validation_error", "The request is invalid.", details=details)

    @app.post("/api/v1/session/bootstrap")
    async def bootstrap(request: Request):
        nonlocal bootstrap_consumed, bootstrap_attempts
        if bootstrap_secret is None:
            return JSONResponse(status_code=503, content={"error": "bootstrap_disabled"})
        if bootstrap_consumed or clock() > secret_deadline:
            return JSONResponse(status_code=410, content={"error": "bootstrap_expired"})
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return JSONResponse(status_code=415, content={"error": "json_required"})
        if bootstrap_attempts >= 5:
            return JSONResponse(status_code=429, content={"error": "bootstrap_rate_limited"})

        bootstrap_attempts += 1
        supplied = request.headers.get("x-local-bootstrap", "")
        if not hmac.compare_digest(supplied, bootstrap_secret):
            return JSONResponse(status_code=401, content={"error": "bootstrap_invalid"})
        bootstrap_consumed = True

        session_token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        sessions[session_token] = Session(
            csrf_token=csrf_token,
            expires_at=clock() + SESSION_TTL_SECONDS,
        )
        response = JSONResponse(content={"csrf_token": csrf_token})
        response.set_cookie(
            SESSION_COOKIE,
            session_token,
            httponly=True,
            secure=False,  # HTTP is limited to IPv4 loopback in this development skeleton.
            samesite="strict",
            path="/",
            max_age=SESSION_TTL_SECONDS,
        )
        return response

    @app.get("/api/v1/session/csrf")
    async def csrf(request: Request):
        current = get_session(request)
        if current is None:
            return JSONResponse(status_code=401, content={"error": "session_required"})
        return {"csrf_token": current[1].csrf_token}

    @app.post("/api/v1/session/logout")
    async def logout(request: Request):
        current = get_session(request)
        if current is None:
            return JSONResponse(status_code=401, content={"error": "session_required"})
        if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), current[1].csrf_token):
            return JSONResponse(status_code=403, content={"error": "csrf_invalid"})
        sessions.pop(current[0], None)
        response = JSONResponse(status_code=204, content=None)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    @app.get("/api/v1/health")
    async def health(request: Request):
        if get_session(request) is None:
            return JSONResponse(status_code=401, content={"error": "session_required"})
        # This reports API liveness only. No database/worker readiness is implied.
        return {"status": "ok", "service": "autodub-local-backend"}

    @app.post("/api/v1/projects", response_model=ProjectCreated, status_code=201)
    def create_project(body: ProjectCreate, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        supplied_csrf = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(supplied_csrf, current.csrf_token):
            return api_error(403, "csrf_invalid", "A valid CSRF token is required.")
        key = request.headers.get("idempotency-key", "")
        if not 16 <= len(key) <= 255 or any(ord(char) < 33 or ord(char) > 126 for char in key):
            return api_error(422, "invalid_idempotency_key", "A valid Idempotency-Key header is required.")
        try:
            result, replay = database.create_project(body.name, key)
        except IdempotencyConflict:
            return api_error(409, "idempotency_key_reused", "The idempotency key was already used with a different request.")
        response = JSONResponse(status_code=201, content=result)
        response.headers["Idempotency-Replayed"] = "true" if replay else "false"
        return response

    @app.post("/api/v1/media/project-preflight-selections", response_model=ProjectPreflightRead, status_code=201)
    def create_project_preflight_selection(body: EmptyJobRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        session = get_session(request)
        try:
            return media_service.choose_project_preflight(session[0])
        except MediaError as exc:
            status = 503 if exc.code.startswith("picker_") or exc.code == "ffprobe_unavailable" else 409
            messages = {
                "selection_cancelled": "Đã hủy chọn video. Thông tin Project vẫn được giữ; bạn có thể chọn lại.",
                "video_stream_missing": "File không có luồng video được hỗ trợ. Hãy chọn một video khác.",
                "media_corrupt": "Không đọc được file video. Kiểm tra file hoặc chọn video khác.",
                "media_unsupported": "Định dạng video chưa được hỗ trợ. Hãy chọn file video khác.",
                "network_source_unsupported": "Không hỗ trợ video trên ổ mạng. Hãy chọn file lưu cục bộ.",
                "unsafe_source": "Không thể dùng đường dẫn video này. Hãy chọn một file cục bộ thông thường.",
                "source_unavailable": "Không tìm thấy file video. Hãy chọn lại file.",
            }
            return api_error(status, exc.code, messages.get(exc.code, "Không thể kiểm tra video. Hãy thử lại hoặc chọn file khác."))

    @app.post("/api/v1/projects/from-video-selection", status_code=201)
    def create_project_from_video(body: ProjectCreateFromVideo, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        key = request.headers.get("idempotency-key", "")
        session = get_session(request)
        try:
            result = media_service.create_project_from_preflight(session[0], body.selection_id, body.name, body.mode, key)
            response = JSONResponse(status_code=201, content=result)
            response.headers["Idempotency-Replayed"] = "true" if result["replayed"] else "false"
            return response
        except IdempotencyConflict:
            return api_error(409, "idempotency_key_reused", "Khóa yêu cầu đã được dùng với nội dung khác.")
        except MediaError as exc:
            status = 422 if exc.code in {"invalid_project_name", "invalid_import_mode"} else 503 if exc.code.startswith(("picker_", "ffprobe_")) else 409
            return api_error(status, exc.code, "Không thể tạo Project và Import Job.")

    @app.get("/api/v1/projects", response_model=ProjectListResponse)
    def list_projects(
        request: Request,
        limit: int = Query(default=50, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
    ):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        return {"items": database.list_projects(limit, offset), "limit": limit, "offset": offset}

    @app.delete("/api/v1/projects/{project_id}")
    def delete_project(project_id: str, body: ProjectDeleteRequest, request: Request):
        current=require_mutation_session(request)
        if isinstance(current,JSONResponse): return current
        try:
            parsed=uuid.UUID(project_id)
            if str(parsed)!=project_id.lower(): raise ValueError
        except ValueError: return api_error(422,"invalid_project_id","Project ID must be a canonical UUID.")
        key=request.headers.get("idempotency-key","")
        if not 16<=len(key)<=255 or any(ord(char)<33 or ord(char)>126 for char in key): return api_error(422,"invalid_idempotency_key","A valid Idempotency-Key header is required.")
        try:
            database.delete_project(str(parsed),body.expected_lock_version,key)
            return Response(status_code=204)
        except IdempotencyConflict: return api_error(409,"idempotency_key_reused","Idempotency-Key đã được dùng cho nội dung khác.")
        except KeyError: return api_error(404,"project_not_found","Project was not found.")
        except ValueError as exc: return api_error(409,str(exc),"Project đã thay đổi hoặc còn Job đang chạy.")

    @app.get("/api/v1/projects/{project_id}", response_model=ProjectRead)
    def get_project(project_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            parsed_id = uuid.UUID(project_id)
        except (ValueError, AttributeError):
            return api_error(422, "invalid_project_id", "Project ID must be a UUID.")
        if str(parsed_id) != project_id.lower():
            return api_error(422, "invalid_project_id", "Project ID must be a canonical UUID.")
        item = database.get_project(str(parsed_id))
        if item is None:
            return api_error(404, "project_not_found", "Project was not found.")
        return item

    @app.get("/api/v1/jobs/{job_id}", response_model=JobRead)
    def get_job(job_id: str, request: Request, project_id: str | None = Query(default=None)):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            return job_service.get_job(job_id, project_id)
        except (JobNotFound, JobInputError) as exc:
            return job_exception(exc)

    @app.get("/api/v1/projects/{project_id}/jobs")
    def list_project_jobs(project_id: str, request: Request, limit: int = Query(default=100, ge=1, le=200), offset: int = Query(default=0, ge=0)):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            parsed = uuid.UUID(project_id)
            if str(parsed) != project_id.lower(): raise ValueError
        except ValueError:
            return api_error(422, "invalid_project_id", "Project ID must be a canonical UUID.")
        try:
            return job_service.list_project_jobs(str(parsed), limit=limit, offset=offset)
        except JobNotFound as exc:
            return job_exception(exc)
        except JobInputError as exc:
            return job_exception(exc)

    @app.post("/api/v1/projects/{project_id}/selections", status_code=201)
    def create_source_selection(project_id: str, body: EmptyJobRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            parsed = uuid.UUID(project_id)
            if str(parsed) != project_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_project_id", "Project ID must be a canonical UUID.")
        session = get_session(request)
        try:
            return media_service.choose_source(session[0], str(parsed))
        except MediaError as exc:
            status = 404 if exc.code == "project_not_found" else 503 if exc.code.startswith("picker_") else 409
            return api_error(status, exc.code, "Không thể chọn video nguồn.")

    @app.post("/api/v1/projects/{project_id}/media/{asset_id}/relink-selections", status_code=201)
    def create_relink_selection(project_id: str, asset_id: str, body: EmptyJobRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project = uuid.UUID(project_id)
            asset = uuid.UUID(asset_id)
            if str(project) != project_id.lower() or str(asset) != asset_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_media_id", "Project và Asset ID phải là UUID chuẩn.")
        session = get_session(request)
        try:
            return media_service.choose_source(session[0], str(project), purpose="relink", asset_id=str(asset))
        except MediaError as exc:
            status = 404 if exc.code in {"project_not_found", "relink_not_allowed"} else 503 if exc.code.startswith("picker_") else 409
            return api_error(status, exc.code, "Không thể chọn lại video nguồn.")

    @app.post("/api/v1/projects/{project_id}/media/{asset_id}/relink", status_code=200)
    def relink_media(project_id: str, asset_id: str, body: RelinkRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        key = request.headers.get("idempotency-key", "")
        session = get_session(request)
        try:
            return media_service.relink_asset(session[0], project_id, asset_id, body.selection_id, body.expected_lock_version, key)
        except IdempotencyConflict:
            return api_error(409, "idempotency_key_reused", "Idempotency-Key đã được dùng cho nội dung khác.")
        except MediaError as exc:
            code = exc.code
            status = 410 if code == "selection_expired" else 404 if code == "asset_not_found" else 409 if code in {"selection_invalid", "selection_consumed", "asset_revision_conflict", "relink_content_mismatch", "relink_not_required"} else 422
            return api_error(status, code, "Không thể liên kết lại video.")

    @app.post("/api/v1/projects/{project_id}/media/imports", status_code=202)
    def create_media_import(project_id: str, body: ImportRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        key = request.headers.get("idempotency-key", "")
        try:
            parsed = uuid.UUID(project_id)
            if str(parsed) != project_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_project_id", "Project ID must be a canonical UUID.")
        session = get_session(request)
        try:
            job = media_service.create_import_job(session[0], str(parsed), body.selection_id, body.mode, key)
            return job
        except IdempotencyConflict:
            return api_error(409, "idempotency_key_reused", "Idempotency-Key đã được dùng cho nội dung khác.")
        except (MediaError, JobInputError) as exc:
            code = exc.code if isinstance(exc, MediaError) else str(exc)
            status = 410 if code == "selection_expired" else 409 if code in {"selection_consumed", "source_changed", "project_video_limit"} else 404 if code in {"project_not_found", "selection_invalid"} else 422
            return api_error(status, code, "Không thể tạo Import Job.")

    @app.delete("/api/v1/projects/{project_id}/media/{asset_id}",status_code=204)
    def delete_media(project_id:str,asset_id:str,body:MediaDeleteRequest,request:Request):
        current=require_mutation_session(request)
        if isinstance(current,JSONResponse): return current
        try:
            project=uuid.UUID(project_id);asset=uuid.UUID(asset_id)
            if str(project)!=project_id.lower() or str(asset)!=asset_id.lower(): raise ValueError
        except ValueError: return api_error(422,"invalid_media_id","Project và Asset ID phải là UUID chuẩn.")
        try:
            key=request.headers.get("idempotency-key","")
            media_service.delete_asset(str(project),str(asset),body.expected_lock_version,key)
            return Response(status_code=204)
        except IdempotencyConflict: return api_error(409,"idempotency_key_reused","Idempotency-Key đã được dùng cho nội dung khác.")
        except MediaError as exc:
            status=404 if exc.code=="asset_not_found" else 409
            return api_error(status,exc.code,"Không thể xóa video khỏi Project.")
        except JobInputError as exc:
            return job_exception(exc)

    @app.get("/api/v1/projects/{project_id}/media")
    def list_project_media(project_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            parsed = uuid.UUID(project_id)
            if str(parsed) != project_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_project_id", "Project ID must be a canonical UUID.")
        if database.get_project(str(parsed)) is None:
            return api_error(404, "project_not_found", "Project was not found.")
        return {"items": media_service.list_assets(str(parsed))}

    @app.get("/api/v1/asr/models")
    def list_asr_models(request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        return asr_service.models()

    @app.get("/api/v1/projects/{project_id}/processing-source")
    def get_processing_source(project_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            parsed = uuid.UUID(project_id)
            if str(parsed) != project_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_project_id", "Project ID must be a canonical UUID.")
        if database.get_project(str(parsed)) is None:
            return api_error(404, "project_not_found", "Project was not found.")
        return asr_service.get_processing_source(str(parsed))

    @app.put("/api/v1/projects/{project_id}/processing-source")
    def select_processing_source(project_id: str, body: ProcessingSourceRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            parsed = uuid.UUID(project_id)
            if str(parsed) != project_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_project_id", "Project ID must be a canonical UUID.")
        if database.get_project(str(parsed)) is None:
            return api_error(404, "project_not_found", "Project was not found.")
        try:
            return asr_service.select_processing_source(str(parsed), str(body.media_asset_id), body.expected_generation)
        except MediaError as exc:
            status = 409 if exc.code in {"source_selection_conflict", "asset_changed"} else 422 if exc.code == "invalid_source_generation" else 404
            return api_error(status, exc.code, "Không thể chọn video xử lý. Kiểm tra trạng thái video rồi thử lại.")

    @app.post("/api/v1/projects/{project_id}/asr/jobs", status_code=202)
    def create_asr_job(project_id: str, body: ASRJobRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        key = request.headers.get("idempotency-key", "")
        try:
            parsed = uuid.UUID(project_id)
            if str(parsed) != project_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_project_id", "Project ID phải là UUID chuẩn.")
        try:
            result = asr_service.create_job(
                str(parsed),
                ASRConfig(model="base", language=None if body.language == "auto" else body.language,
                          device="cpu", vad_enabled=True, beam_size=3, allow_cpu_fallback=False,
                          allow_model_download=body.allow_model_download), key,
            )
            return result
        except IdempotencyConflict:
            return api_error(409, "idempotency_key_reused", "Idempotency-Key đã được dùng cho cấu hình khác.")
        except ASRError as exc:
            code = exc.code
            status = 404 if code == "asset_unavailable" else 409 if code in {"model_download_consent_required", "source_changed", "asset_changed"} else 422
            return api_error(status, code, "Không thể tạo ASR Job với đầu vào hiện tại.")
        except (JobInputError, JobConflict) as exc:
            code = exc.code if isinstance(exc, JobConflict) else str(exc)
            return api_error(409 if isinstance(exc, JobConflict) else 422, code, "Không thể tạo ASR Job.")

    @app.get("/api/v1/projects/{project_id}/asr/runs")
    def list_asr_runs(project_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            parsed = uuid.UUID(project_id)
            if str(parsed) != project_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_project_id", "Project ID phải là UUID chuẩn.")
        if database.get_project(str(parsed)) is None:
            return api_error(404, "project_not_found", "Project was not found.")
        return {"items": asr_service.list_runs(str(parsed))}

    @app.get("/api/v1/projects/{project_id}/asr/runs/{run_id}")
    def get_asr_run(project_id: str, run_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project = uuid.UUID(project_id)
            run = uuid.UUID(run_id)
            if str(project) != project_id.lower() or str(run) != run_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_run_id", "Project và Run ID phải là UUID chuẩn.")
        result = asr_service.get_run(str(project), str(run))
        if result is None:
            return api_error(404, "transcription_run_not_found", "Transcription Run không tồn tại.")
        return result

    @app.get("/api/v1/projects/{project_id}/transcripts")
    def list_transcript_revisions(project_id: str, source_asset_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, asset = uuid.UUID(project_id), uuid.UUID(source_asset_id)
            if str(project) != project_id.lower() or str(asset) != source_asset_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_transcript_query", "Project và Asset ID phải là UUID chuẩn.")
        if database.get_project(str(project)) is None:
            return api_error(404, "project_not_found", "Project was not found.")
        return {"items": transcript_service.list_revisions(str(project), str(asset))}

    @app.post("/api/v1/projects/{project_id}/transcripts/revisions", status_code=201)
    def create_transcript_draft(project_id: str, body: TranscriptRevisionCreate, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project = uuid.UUID(project_id)
            if str(project) != project_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_project_id", "Project ID phải là UUID chuẩn.")
        if database.get_project(str(project)) is None:
            return api_error(404, "project_not_found", "Project was not found.")
        try:
            result = transcript_service.create_draft(
                str(project), source_run_id=str(body.source_run_id) if body.source_run_id else None,
                parent_revision_id=str(body.parent_revision_id) if body.parent_revision_id else None,
                idempotency_key=request.headers.get("idempotency-key", ""),
            )
            return JSONResponse(status_code=201, content=result)
        except (TranscriptError, IdempotencyConflict) as exc:
            return transcript_exception(exc)

    @app.post("/api/v1/projects/{project_id}/translations/jobs", status_code=202)
    def create_translation_job(project_id: str, body: TranslationJobRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project = uuid.UUID(project_id)
            if str(project) != project_id.lower(): raise ValueError
        except ValueError:
            return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        if database.get_project(str(project)) is None:
            return api_error(404, "project_not_found", "Project không tồn tại.")
        if local_translation_service.cleanup_blocked:
            return api_error(503, "local_runtime_cleanup_failed", "AI Local chưa xác nhận đã dừng; chưa thể chạy Job dịch mới.")
        try:
            result = translation_service.create_local_job(str(project), str(body.accepted_transcript_revision_id), request.headers.get("idempotency-key", ""))
            return JSONResponse(status_code=202, content=result)
        except (TranslationError, JobInputError, JobConflict, IdempotencyConflict) as exc:
            code = getattr(exc, "code", "idempotency_key_reused" if isinstance(exc, IdempotencyConflict) else "translation_job_invalid")
            status = getattr(exc, "status", 422)
            if code == "job_already_active": status = 409
            return api_error(status, code, "Không thể tạo bản dịch Local với đầu vào hiện hành.")

    @app.get("/api/v1/translations/status")
    def local_translation_status(request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        status = translation_service.local_status()
        if local_translation_service.cleanup_blocked:
            return {**status, "configured": False, "error_code": "local_runtime_cleanup_failed"}
        return status

    @app.get("/api/v1/projects/{project_id}/translations/runs")
    def list_translation_runs(project_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project = uuid.UUID(project_id)
            if str(project) != project_id.lower(): raise ValueError
        except ValueError:
            return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        if database.get_project(str(project)) is None:
            return api_error(404, "project_not_found", "Project không tồn tại.")
        return {"items": translation_service.list_runs(str(project))}

    @app.get("/api/v1/projects/{project_id}/translations/runs/{run_id}")
    def get_translation_run(project_id: str, run_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, run = uuid.UUID(project_id), uuid.UUID(run_id)
            if str(project) != project_id.lower() or str(run) != run_id.lower(): raise ValueError
        except ValueError:
            return api_error(422, "invalid_translation_id", "Project hoặc kết quả dịch không hợp lệ.")
        result = translation_service.get_run(str(project), str(run))
        if result is None:
            return api_error(404, "translation_run_not_found", "Không tìm thấy kết quả dịch.")
        return result

    @app.get("/api/v1/projects/{project_id}/translations/runs/{run_id}/editor")
    def get_translation_editor_state(project_id: str, run_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, run = uuid.UUID(project_id), uuid.UUID(run_id)
            if str(project) != project_id.lower() or str(run) != run_id.lower(): raise ValueError
            return translation_revision_service.editor_state(str(project), str(run))
        except ValueError:
            return api_error(422, "invalid_translation_id", "Project hoặc kết quả dịch không hợp lệ.")
        except TranslationRevisionError as exc:
            return translation_revision_exception(exc)

    @app.post("/api/v1/projects/{project_id}/translations/runs/{run_id}/drafts", status_code=201)
    def create_translation_draft(project_id: str, run_id: str, body: TranslationDraftCreateRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, run = uuid.UUID(project_id), uuid.UUID(run_id)
            if str(project) != project_id.lower() or str(run) != run_id.lower(): raise ValueError
            return translation_revision_service.create_draft(str(project), str(run), str(body.base_accepted_revision_id) if body.base_accepted_revision_id else None)
        except ValueError:
            return api_error(422, "invalid_translation_id", "Project hoặc kết quả dịch không hợp lệ.")
        except TranslationRevisionError as exc:
            return translation_revision_exception(exc)

    @app.patch("/api/v1/projects/{project_id}/translations/runs/{run_id}/drafts/{revision_id}/units")
    def save_translation_draft(project_id: str, run_id: str, revision_id: str, body: TranslationDraftSaveRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, run, revision = uuid.UUID(project_id), uuid.UUID(run_id), uuid.UUID(revision_id)
            if str(project) != project_id.lower() or str(run) != run_id.lower() or str(revision) != revision_id.lower(): raise ValueError
            edits = [{"unit_id": str(edit.unit_id), "text": edit.text} for edit in body.edits]
            return translation_revision_service.save_draft(str(project), str(run), str(revision), body.expected_lock_version,
                edits, request.headers.get("idempotency-key", ""))
        except ValueError:
            return api_error(422, "invalid_translation_id", "Project, Run hoặc Revision ID không hợp lệ.")
        except (TranslationRevisionError, IdempotencyConflict) as exc:
            return translation_revision_exception(exc)

    @app.post("/api/v1/projects/{project_id}/translations/runs/{run_id}/drafts/{revision_id}/accept")
    def accept_translation_draft(project_id: str, run_id: str, revision_id: str, body: TranslationDraftAcceptRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, run, revision = uuid.UUID(project_id), uuid.UUID(run_id), uuid.UUID(revision_id)
            if str(project) != project_id.lower() or str(run) != run_id.lower() or str(revision) != revision_id.lower(): raise ValueError
            result = translation_revision_service.accept_draft(str(project), str(run), str(revision), body.expected_lock_version,
                str(body.expected_active_revision_id) if body.expected_active_revision_id else None,
                request.headers.get("idempotency-key", ""))
            return result
        except ValueError:
            return api_error(422, "invalid_translation_id", "Project, Run hoặc Revision ID không hợp lệ.")
        except (TranslationRevisionError, IdempotencyConflict) as exc:
            return translation_revision_exception(exc)

    @app.post("/api/v1/projects/{project_id}/translations/runs/{run_id}/accept-original")
    def accept_original_translation(project_id: str, run_id: str, body: TranslationAcceptOriginalRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, run = uuid.UUID(project_id), uuid.UUID(run_id)
            if str(project) != project_id.lower() or str(run) != run_id.lower(): raise ValueError
            return translation_revision_service.accept_original(str(project), str(run),
                str(body.expected_active_revision_id) if body.expected_active_revision_id else None,
                request.headers.get("idempotency-key", ""))
        except ValueError:
            return api_error(422, "invalid_translation_id", "Project hoặc kết quả dịch không hợp lệ.")
        except (TranslationRevisionError, IdempotencyConflict) as exc:
            return translation_revision_exception(exc)

    @app.get("/api/v1/providers/vieneu/status")
    def vieneu_status(request: Request, refresh: bool = False):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        try: return tts_service.engine_status(refresh=refresh)
        except TTSError as exc: return tts_exception(exc)

    @app.post("/api/v1/projects/{project_id}/tts/jobs", status_code=202)
    def create_tts_job(project_id: str, body: TTSJobRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project=uuid.UUID(project_id)
            if str(project)!=project_id.lower(): raise ValueError
            config={"voice":body.voice,"speed":body.speed,"batch_size":body.batch_size}
            result=tts_service.create_batch(str(project),str(body.translation_revision_id),config,
                request.headers.get("idempotency-key",""))
            return JSONResponse(status_code=202,content=result)
        except ValueError:
            return api_error(422,"invalid_project_id","Project ID phải là UUID chuẩn.")
        except (TTSError,JobConflict,JobInputError,JobNotFound,IdempotencyConflict) as exc:
            return tts_exception(exc)

    @app.get("/api/v1/projects/{project_id}/tts/runs/current")
    def get_current_tts_run(project_id: str, request: Request):
        current=require_session(request)
        if isinstance(current,JSONResponse):return current
        try:
            project=uuid.UUID(project_id)
            if str(project)!=project_id.lower():raise ValueError
            if database.get_project(str(project)) is None:return api_error(404,"project_not_found","Project không tồn tại.")
            return tts_service.latest_run(str(project))
        except ValueError:return api_error(422,"invalid_project_id","Project ID phải là UUID chuẩn.")
        except TTSError as exc:return tts_exception(exc)

    @app.get("/api/v1/projects/{project_id}/tts/activity")
    def get_tts_activity(project_id: str, request: Request):
        current=require_session(request)
        if isinstance(current,JSONResponse):return current
        try:
            project=uuid.UUID(project_id)
            if str(project)!=project_id.lower():raise ValueError
            if database.get_project(str(project)) is None:return api_error(404,"project_not_found","Project không tồn tại.")
            return {"run":tts_service.current_activity_run(str(project)),"preview":tts_service.active_preview(str(project)),
                    "settings":tts_service.get_settings(str(project)), "history":tts_service.history(str(project))}
        except ValueError:return api_error(422,"invalid_project_id","Project ID phải là UUID chuẩn.")
        except (TTSError,JobNotFound) as exc:return tts_exception(exc)

    @app.get("/api/v1/projects/{project_id}/tts/runs/{run_id}")
    def get_tts_run(project_id: str, run_id: str, request: Request):
        current=require_session(request)
        if isinstance(current,JSONResponse):return current
        try:
            project,run=uuid.UUID(project_id),uuid.UUID(run_id)
            if str(project)!=project_id.lower() or str(run)!=run_id.lower():raise ValueError
            return tts_service.get_run(str(project),str(run))
        except ValueError:return api_error(422,"invalid_tts_id","Project và TTS Run ID phải là UUID chuẩn.")
        except (TTSError,JobNotFound) as exc:return tts_exception(exc)

    @app.post("/api/v1/projects/{project_id}/tts/previews",status_code=202)
    def create_tts_preview(project_id: str, body: TTSPreviewRequest, request: Request):
        current=require_mutation_session(request)
        if isinstance(current,JSONResponse):return current
        try:
            project=uuid.UUID(project_id)
            if str(project)!=project_id.lower():raise ValueError
            config={"voice":body.voice,"speed":body.speed,"batch_size":body.batch_size}
            result=tts_service.create_preview(str(project),body.text,config,request.headers.get("idempotency-key",""))
            return JSONResponse(status_code=200 if result.get("cached") else 202,content=result)
        except ValueError:return api_error(422,"invalid_project_id","Project ID phải là UUID chuẩn.")
        except (TTSError,JobConflict,JobInputError,JobNotFound,IdempotencyConflict) as exc:return tts_exception(exc)

    @app.get("/api/v1/projects/{project_id}/tts/previews/{job_id}")
    def get_tts_preview(project_id: str, job_id: str, request: Request):
        current=require_session(request)
        if isinstance(current,JSONResponse):return current
        try:
            project=uuid.UUID(project_id);job=uuid.UUID(job_id)
            if str(project)!=project_id.lower() or str(job)!=job_id.lower():raise ValueError
            return tts_service.preview_result(str(project),str(job))
        except ValueError:return api_error(422,"invalid_tts_id","Project và Job ID phải là UUID chuẩn.")
        except (TTSError,JobNotFound) as exc:return tts_exception(exc)

    @app.api_route("/api/v1/projects/{project_id}/tts/runs/{run_id}/units/{unit_id}/audio",methods=["GET","HEAD"])
    def stream_tts_unit(project_id: str,run_id: str,unit_id: str,request: Request):
        current=require_session(request)
        if isinstance(current,JSONResponse):return current
        try:
            project,run,unit=uuid.UUID(project_id),uuid.UUID(run_id),uuid.UUID(unit_id)
            if str(project)!=project_id.lower() or str(run)!=run_id.lower() or str(unit)!=unit_id.lower():raise ValueError
            artifact=tts_service.audio_artifact(str(project),str(run),str(unit))
            return tts_audio_response(str(project),artifact["id"],request)
        except ValueError:return api_error(422,"invalid_tts_id","ID audio Unit không hợp lệ.")
        except (TTSError,JobNotFound) as exc:return tts_exception(exc)

    @app.api_route("/api/v1/projects/{project_id}/tts/artifacts/{artifact_id}/audio",methods=["GET","HEAD"])
    def stream_tts_artifact(project_id: str,artifact_id: str,request: Request):
        current=require_session(request)
        if isinstance(current,JSONResponse):return current
        try:
            project,artifact=uuid.UUID(project_id),uuid.UUID(artifact_id)
            if str(project)!=project_id.lower() or str(artifact)!=artifact_id.lower():raise ValueError
            return tts_audio_response(str(project),str(artifact),request)
        except ValueError:return api_error(422,"invalid_tts_id","Project hoặc Audio Artifact ID không hợp lệ.")
        except (TTSError,JobNotFound) as exc:return tts_exception(exc)

    def sync_exception(exc: SyncError):
        code = exc.code
        status = 404 if code in {"project_not_found", "sync_plan_not_found", "sync_unit_not_found"} else 409 if code.endswith("stale") or code.endswith("conflict") or code in {"sync_plan_not_approvable", "sync_tts_run_not_current", "idempotency_key_reused"} else 422
        return api_error(status, code, "Không thể đồng bộ với dữ liệu hoặc trạng thái hiện tại. Hãy kiểm tra nguồn, bản dịch, TTS và các xung đột.")

    def render_exception(exc: Exception):
        code = getattr(exc, "code", "render_request_failed")
        if isinstance(exc, IdempotencyConflict):
            code = "idempotency_key_reused"
        status = 404 if code in {"project_not_found", "artifact_not_found", "render_preview_not_found", "render_export_not_found"} else 409 if (
            "stale" in code or "approved" in code or code in {
                "render_sync_plan_not_active_approved", "subtitle_plan_preparation_not_available",
                "idempotency_key_reused", "render_output_selection_claimed", "render_output_collision",
                "render_output_directory_changed", "render_export_missing", "render_export_changed",
                "subtitle_review_revision_conflict", "subtitle_review_approval_conflict",
                "subtitle_review_dependencies_stale", "subtitle_review_stale", "subtitle_review_not_approvable",
                "subtitle_review_missing", "subtitle_transcript_stale", "subtitle_source_stale",
                "subtitle_mask_interval_invalid", "subtitle_review_digest_invalid",
                "subtitle_preparation_result_stale", "subtitle_dynamic_candidates_not_found",
                "subtitle_dynamic_decisions_incomplete", "subtitle_dynamic_decision_invalid",
                "subtitle_dynamic_mapping_required", "subtitle_dynamic_no_accepted_regions",
                "render_export_not_retryable", "render_output_selection_expired", "render_output_selection_invalid",
            }) else 422
        return api_error(status, code, "Không thể chuẩn bị hoặc xuất video với trạng thái và dữ liệu hiện tại.")

    @app.get("/api/v1/projects/{project_id}/render/readiness")
    def get_render_readiness(project_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        try: project = uuid.UUID(project_id)
        except ValueError: return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        if str(project) != project_id.lower(): return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        return render_service.readiness(str(project))

    @app.get("/api/v1/projects/{project_id}/render/history")
    def get_render_history(project_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        try: project = uuid.UUID(project_id)
        except ValueError: return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        try:
            items = render_service.history(str(project))
            return {"items": [{key: row.get(key) for key in ("id", "job_id", "attempt_id", "artifact_id", "sync_plan_id", "options_json", "encoder", "planned_duration_us", "actual_duration_us", "width", "height", "verification_json", "output_sha256", "output_size", "status", "created_at", "completed_at", "job_status", "export_id", "export_filename", "export_path", "export_status", "export_sha256", "export_size", "export_error_code")} for row in items]}
        except (sqlite3.Error, ValueError): return api_error(404, "project_not_found", "Không tìm thấy Project.")

    @app.get("/api/v1/projects/{project_id}/render/subtitle-review")
    def get_subtitle_review(project_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        try: project = uuid.UUID(project_id)
        except ValueError: return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        with closing(database.connect()) as connection:
            active = connection.execute("SELECT plan_id FROM project_active_sync_plans WHERE project_id=?", (str(project),)).fetchone()
        return render_service.subtitle_reviews.state(str(project), active["plan_id"] if active else None)

    @app.post("/api/v1/projects/{project_id}/render/subtitle-preparation", status_code=202)
    def create_subtitle_preparation(project_id: str, body: SubtitlePreparationRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project = uuid.UUID(project_id)
            if str(project) != project_id.lower(): raise ValueError
        except ValueError: return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        try:
            result = render_service.subtitle_reviews.create_preparation_job(str(project),
                sync_plan_id=str(body.sync_plan_id), detection_mode=body.detection_mode,
                idempotency_key=request.headers.get("idempotency-key", ""))
            return JSONResponse(status_code=202, content=result)
        except (RenderError, JobConflict, JobInputError, IdempotencyConflict, sqlite3.Error) as exc:
            return render_exception(exc)

    @app.post("/api/v1/projects/{project_id}/render/subtitle-review/dynamic-draft", status_code=201)
    def create_dynamic_subtitle_draft(project_id: str, body: DynamicSubtitleDraftRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project, preparation_job = uuid.UUID(project_id), uuid.UUID(body.preparation_job_id)
            if str(project) != project_id.lower() or str(preparation_job) != body.preparation_job_id.lower(): raise ValueError
        except ValueError: return api_error(422, "invalid_subtitle_preparation_id", "Preparation ID không hợp lệ.")
        try:
            result = render_service.subtitle_reviews.create_dynamic_draft(str(project), sync_plan_id=str(body.sync_plan_id),
                preparation_job_id=str(preparation_job), expected_lock_version=body.expected_lock_version,
                idempotency_key=request.headers.get("idempotency-key", ""))
            return JSONResponse(status_code=201, content=result)
        except (RenderError, JobConflict, JobInputError, IdempotencyConflict, sqlite3.Error) as exc:
            return render_exception(exc)

    @app.post("/api/v1/projects/{project_id}/render/subtitle-review/dynamic-decisions", status_code=201)
    def save_dynamic_subtitle_decisions(project_id: str, body: DynamicSubtitleReviewRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project = uuid.UUID(project_id)
            if str(project) != project_id.lower(): raise ValueError
        except ValueError: return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        try:
            result = render_service.subtitle_reviews.save_dynamic_decisions(str(project), sync_plan_id=str(body.sync_plan_id),
                expected_revision_id=str(body.expected_revision_id), expected_lock_version=body.expected_lock_version,
                decisions=[item.model_dump(exclude_none=True) for item in body.decisions],
                idempotency_key=request.headers.get("idempotency-key", ""))
            return JSONResponse(status_code=201, content=result)
        except (RenderError, JobConflict, JobInputError, IdempotencyConflict, sqlite3.Error) as exc:
            return render_exception(exc)

    @app.get("/api/v1/projects/{project_id}/render/subtitle-preparation/{job_id}")
    def get_subtitle_preparation(project_id: str, job_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project, job = uuid.UUID(project_id), uuid.UUID(job_id)
            if str(project) != project_id.lower() or str(job) != job_id.lower(): raise ValueError
        except ValueError: return api_error(422, "invalid_subtitle_preparation_id", "Preparation ID không hợp lệ.")
        try:
            return render_service.subtitle_reviews.preparation_result(str(project), str(job), artifact_service)
        except (RenderError, JobNotFound, sqlite3.Error) as exc:
            return render_exception(exc)

    @app.post("/api/v1/projects/{project_id}/render/subtitle-review/manual-fixed", status_code=201)
    def save_manual_fixed_subtitle_review(project_id: str, body: ManualFixedSubtitleRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try: project = uuid.UUID(project_id)
        except ValueError: return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        try:
            from app.render_subtitles import NormalizedRect
            rectangle = NormalizedRect(body.rectangle.left, body.rectangle.top, body.rectangle.right, body.rectangle.bottom)
            result = render_service.subtitle_reviews.save_manual_fixed(str(project), sync_plan_id=str(body.sync_plan_id),
                rectangle=rectangle, intervals=[(item.start_us, item.end_us) for item in body.intervals],
                expected_lock_version=body.expected_lock_version, idempotency_key=request.headers.get("idempotency-key", ""))
            return JSONResponse(status_code=201, content=result)
        except (RenderError, JobInputError, IdempotencyConflict, sqlite3.Error) as exc:
            return render_exception(exc)

    @app.post("/api/v1/projects/{project_id}/render/subtitle-review/{revision_id}/approve")
    def approve_subtitle_review(project_id: str, revision_id: str, body: ApproveSubtitleReviewRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project, revision = uuid.UUID(project_id), uuid.UUID(revision_id)
            if str(project) != project_id.lower() or str(revision) != revision_id.lower(): raise ValueError
        except ValueError: return api_error(422, "invalid_subtitle_review_id", "Subtitle review ID không hợp lệ.")
        try:
            result = render_service.subtitle_reviews.approve(str(project), expected_revision_id=str(revision),
                expected_lock_version=body.expected_lock_version, expected_active_generation=body.expected_active_generation,
                idempotency_key=request.headers.get("idempotency-key", ""))
            return result
        except (RenderError, JobInputError, IdempotencyConflict, sqlite3.Error) as exc:
            return render_exception(exc)

    @app.post("/api/v1/projects/{project_id}/render/previews", status_code=202)
    def create_render_preview(project_id: str, body: RenderPreviewRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project = uuid.UUID(project_id)
            if str(project) != project_id.lower(): raise ValueError
        except ValueError: return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        try:
            result = render_service.create_preview(str(project), sync_plan_id=str(body.sync_plan_id),
                horizontal_flip=body.horizontal_flip, mute_original_audio=body.mute_original_audio,
                replace_subtitles=body.replace_subtitles, key=request.headers.get("idempotency-key", ""))
            return JSONResponse(status_code=202, content=result)
        except (RenderError, JobConflict, JobInputError, IdempotencyConflict, sqlite3.Error) as exc:
            return render_exception(exc)

    @app.get("/api/v1/projects/{project_id}/render/previews/{job_id}")
    def get_render_preview(project_id: str, job_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project, job = uuid.UUID(project_id), uuid.UUID(job_id)
            if str(project) != project_id.lower() or str(job) != job_id.lower(): raise ValueError
        except ValueError: return api_error(422, "invalid_render_id", "Preview ID không hợp lệ.")
        try:
            return render_service.preview_result(str(project), str(job))
        except (RenderError, JobNotFound, sqlite3.Error) as exc:
            return render_exception(exc)

    @app.post("/api/v1/projects/{project_id}/render/output-directory-selections", status_code=201)
    def choose_render_output_directory(project_id: str, body: EmptyJobRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project = uuid.UUID(project_id)
            if str(project) != project_id.lower(): raise ValueError
        except ValueError: return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        session = get_session(request)
        try:
            return render_service.choose_output_directory(str(project), session[0])
        except RenderError as exc:
            status = 404 if exc.code == "project_not_found" else 503 if exc.code.startswith(("picker_", "render_output_directory")) else 409
            return api_error(status, exc.code, "Không thể chọn thư mục xuất video.")

    @app.post("/api/v1/projects/{project_id}/render/output-directory-selections/renew")
    def renew_render_output_directory(project_id: str, body: RenderOutputSelectionRenewRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project = uuid.UUID(project_id)
            if str(project) != project_id.lower(): raise ValueError
        except ValueError: return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        try:
            return render_service.renew_output_selection(str(project), get_session(request)[0], body.selection_id)
        except RenderError as exc:
            status = 404 if exc.code == "project_not_found" else 409
            return api_error(status, exc.code, "Không thể xác minh lại thư mục xuất video. Hãy chọn lại nếu thư mục đã thay đổi.")

    @app.post("/api/v1/projects/{project_id}/render/jobs", status_code=202)
    def create_render_job(project_id: str, body: RenderJobRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try: project = uuid.UUID(project_id)
        except ValueError: return api_error(422, "invalid_project_id", "Project ID không hợp lệ.")
        try:
            result = render_service.create(str(project), sync_plan_id=str(body.sync_plan_id), filename=body.filename,
                session_token=get_session(request)[0], output_selection_id=body.output_directory_selection_id,
                horizontal_flip=body.horizontal_flip, mute_original_audio=body.mute_original_audio,
                replace_subtitles=body.replace_subtitles, key=request.headers.get("idempotency-key", ""))
            return JSONResponse(status_code=202, content=result)
        except (RenderError, JobConflict, JobInputError, IdempotencyConflict, sqlite3.Error) as exc:
            return render_exception(exc)

    @app.post("/api/v1/projects/{project_id}/render/exports/{export_id}/open")
    def open_render_export(project_id: str, export_id: str, body: EmptyJobRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project, export = uuid.UUID(project_id), uuid.UUID(export_id)
            if str(project) != project_id.lower() or str(export) != export_id.lower(): raise ValueError
        except ValueError: return api_error(422, "invalid_render_id", "Render ID không hợp lệ.")
        try:
            return render_service.open_export(str(project), str(export), folder=False)
        except RenderError as exc:
            status = 404 if exc.code == "render_export_not_found" else 409 if exc.code in {"render_export_missing", "render_export_changed", "render_export_not_available", "render_output_directory_changed"} else 503
            return api_error(status, exc.code, "Không thể mở video đã xuất.")

    @app.post("/api/v1/projects/{project_id}/render/exports/{export_id}/retry")
    def retry_render_export(project_id: str, export_id: str, body: RenderExportRetryRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project, export = uuid.UUID(project_id), uuid.UUID(export_id)
            if str(project) != project_id.lower() or str(export) != export_id.lower(): raise ValueError
        except ValueError: return api_error(422, "invalid_render_id", "Render ID không hợp lệ.")
        try:
            result = render_service.retry_export(str(project), str(export), session_token=get_session(request)[0],
                output_selection_id=body.output_directory_selection_id, filename=body.filename,
                key=request.headers.get("idempotency-key", ""))
            return result
        except (RenderError, IdempotencyConflict, sqlite3.Error) as exc:
            return render_exception(exc)

    @app.post("/api/v1/projects/{project_id}/render/exports/{export_id}/open-folder")
    def open_render_export_folder(project_id: str, export_id: str, body: EmptyJobRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project, export = uuid.UUID(project_id), uuid.UUID(export_id)
            if str(project) != project_id.lower() or str(export) != export_id.lower(): raise ValueError
        except ValueError: return api_error(422, "invalid_render_id", "Render ID không hợp lệ.")
        try:
            return render_service.open_export(str(project), str(export), folder=True)
        except RenderError as exc:
            status = 404 if exc.code == "render_export_not_found" else 409 if exc.code in {"render_export_missing", "render_export_changed", "render_export_not_available", "render_output_directory_changed"} else 503
            return api_error(status, exc.code, "Không thể mở thư mục video.")

    @app.api_route("/api/v1/projects/{project_id}/render/artifacts/{artifact_id}/video", methods=["GET", "HEAD"])
    def stream_render_artifact(project_id: str, artifact_id: str, request: Request, download: bool = False):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project, artifact = uuid.UUID(project_id), uuid.UUID(artifact_id)
            if str(project) != project_id.lower() or str(artifact) != artifact_id.lower(): raise ValueError
            verified = artifact_service.verify_ready(str(artifact), str(project))
            if verified["kind"] not in {"render_mp4", "render_preview_mp4"}: return api_error(404, "artifact_not_found", "Render artifact không tồn tại.")
            path = artifact_service._path(verified["managed_relative_path"])
            with closing(database.connect()) as connection:
                run = connection.execute("SELECT options_json FROM render_runs WHERE project_id=? AND artifact_id=?", (str(project), str(artifact))).fetchone()
            options = json.loads(run["options_json"]) if run else {}
            filename = options.get("filename") if isinstance(options.get("filename"), str) else "autodub-render.mp4"
            return FileResponse(path, media_type="video/mp4", filename=filename,
                content_disposition_type="attachment" if download else "inline")
        except ValueError: return api_error(422, "invalid_render_id", "Project hoặc Render Artifact ID không hợp lệ.")
        except ArtifactError as exc: return render_exception(exc)

    @app.get("/api/v1/projects/{project_id}/sync/status")
    def get_sync_status(project_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project = uuid.UUID(project_id)
            if str(project) != project_id.lower(): raise ValueError
            if database.get_project(str(project)) is None: return api_error(404, "project_not_found", "Project không tồn tại.")
            return sync_service.status(str(project))
        except ValueError: return api_error(422, "invalid_project_id", "Project ID phải là UUID chuẩn.")
        except SyncError as exc: return sync_exception(exc)

    @app.post("/api/v1/projects/{project_id}/sync/jobs", status_code=202)
    def create_sync_job(project_id: str, body: SyncJobRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project = uuid.UUID(project_id)
            if str(project) != project_id.lower(): raise ValueError
            try:
                policy = body.policy.domain()
            except SyncInputError as exc:
                raise SyncError(str(exc)) from exc
            result = sync_service.create_job(str(project), policy, request.headers.get("idempotency-key", ""))
            return JSONResponse(status_code=202, content=result)
        except ValueError: return api_error(422, "invalid_project_id", "Project ID phải là UUID chuẩn.")
        except SyncError as exc: return sync_exception(exc)

    @app.get("/api/v1/projects/{project_id}/sync/plans")
    def get_sync_plans(project_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project = uuid.UUID(project_id)
            if str(project) != project_id.lower(): raise ValueError
            if database.get_project(str(project)) is None: return api_error(404, "project_not_found", "Project không tồn tại.")
            return {"items": sync_service.plans(str(project))}
        except ValueError: return api_error(422, "invalid_project_id", "Project ID phải là UUID chuẩn.")

    @app.get("/api/v1/projects/{project_id}/sync/plans/{plan_id}")
    def get_sync_plan(project_id: str, plan_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project, plan = uuid.UUID(project_id), uuid.UUID(plan_id)
            if str(project) != project_id.lower() or str(plan) != plan_id.lower(): raise ValueError
            return sync_service.get_plan(str(project), str(plan))
        except ValueError: return api_error(422, "invalid_sync_id", "Project hoặc SyncPlan ID không hợp lệ.")
        except SyncError as exc: return sync_exception(exc)

    @app.patch("/api/v1/projects/{project_id}/sync/plans/{plan_id}", status_code=202)
    def edit_sync_plan(project_id: str, plan_id: str, body: SyncPlanPatchRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project, plan_id_value = uuid.UUID(project_id), uuid.UUID(plan_id)
            if str(project) != project_id.lower() or str(plan_id_value) != plan_id.lower(): raise ValueError
            plan = sync_service.get_plan(str(project), str(plan_id_value))
            overrides = {}
            for item in body.overrides:
                unit_id = str(item.unit_id)
                if item.reset:
                    continue
                if unit_id in overrides: return api_error(422, "sync_override_duplicate", "Không thể gửi nhiều override cho cùng một Unit.")
                overrides[unit_id] = {"audio_rate_centi": item.audio_rate_centi,
                                      "video_rate_centi": item.video_rate_centi,
                                      "offset_us": item.offset_us}
            result = sync_service.create_job(str(project), SyncPolicy(**plan["policy"]),
                request.headers.get("idempotency-key", ""), overrides,
                parent_plan_id=str(plan_id_value), expected_lock_version=body.expected_lock_version)
            return JSONResponse(status_code=202, content=result)
        except ValueError: return api_error(422, "invalid_sync_id", "Project hoặc SyncPlan ID không hợp lệ.")
        except SyncError as exc: return sync_exception(exc)

    @app.post("/api/v1/projects/{project_id}/sync/plans/{plan_id}/approve")
    def approve_sync_plan(project_id: str, plan_id: str, body: SyncApproveRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project, plan = uuid.UUID(project_id), uuid.UUID(plan_id)
            if str(project) != project_id.lower() or str(plan) != plan_id.lower(): raise ValueError
            result = sync_service.approve(str(project), str(plan), body.expected_lock_version, request.headers.get("idempotency-key", ""))
            return result
        except ValueError: return api_error(422, "invalid_sync_id", "Project hoặc SyncPlan ID không hợp lệ.")
        except SyncError as exc: return sync_exception(exc)

    @app.api_route("/api/v1/projects/{project_id}/sync/plans/{plan_id}/units/{unit_id}/audio", methods=["GET", "HEAD"])
    def stream_sync_audio(project_id: str, plan_id: str, unit_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse): return current
        try:
            project, plan, unit = uuid.UUID(project_id), uuid.UUID(plan_id), uuid.UUID(unit_id)
            if str(project) != project_id.lower() or str(plan) != plan_id.lower() or str(unit) != unit_id.lower(): raise ValueError
            handle, size, sha, mime = sync_service.open_audio(str(project), str(plan), str(unit))
            return project_audio_response(handle, size, sha, mime, request)
        except ValueError: return api_error(422, "invalid_sync_id", "Project, SyncPlan hoặc Unit ID không hợp lệ.")
        except (SyncError, ArtifactError) as exc:
            return sync_exception(exc) if isinstance(exc, SyncError) else api_error(409, exc.code, "Audio chưa sẵn sàng hoặc không vượt qua kiểm tra toàn vẹn.")

    def project_audio_response(handle, size, sha, mime, request):
        etag = f'"{sha}"'; start, end, status = 0, size - 1, 200
        headers = {"Accept-Ranges": "bytes", "ETag": etag, "Cache-Control": "private, no-store",
                   "X-Content-Type-Options": "nosniff", "Content-Type": mime}
        header = request.headers.get("range")
        if header and request.headers.get("if-range", etag) == etag:
            try: start, end = parse_single_byte_range(header, size)
            except MediaError as exc:
                handle.close()
                if exc.code == "range_not_satisfiable":
                    headers["Content-Range"] = f"bytes */{size}"
                    return Response(status_code=416, headers=headers)
                return api_error(400, "invalid_range", "Chỉ hỗ trợ một byte range hợp lệ.")
            status = 206; headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        length = max(0, end - start + 1); headers["Content-Length"] = str(length)
        if request.method == "HEAD":
            handle.close(); return Response(status_code=status, headers=headers)
        def stream():
            remaining = length
            try:
                handle.seek(start)
                while remaining:
                    chunk = handle.read(min(256 * 1024, remaining))
                    if not chunk: break
                    remaining -= len(chunk); yield chunk
            finally: handle.close()
        return StreamingResponse(stream(), status_code=status, headers=headers)

    def tts_audio_response(project_id: str,artifact_id: str,request: Request):
        try:handle,size,sha,mime=tts_service.open_audio(project_id,artifact_id)
        except (TTSError,ArtifactError) as exc:
            code=exc.code if isinstance(exc,(TTSError,ArtifactError)) else "tts_audio_not_ready"
            status=404 if code in {"artifact_not_found","tts_audio_not_ready"} else 409
            return api_error(status,code,"Audio chưa sẵn sàng hoặc không vượt qua kiểm tra toàn vẹn.")
        etag=f'"{sha}"';start,end=0,size-1;status=200
        headers={"Accept-Ranges":"bytes","ETag":etag,"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff","Content-Type":mime}
        header=request.headers.get("range")
        if header and request.headers.get("if-range",etag)==etag:
            try:start,end=parse_single_byte_range(header,size)
            except MediaError as exc:
                handle.close()
                if exc.code=="range_not_satisfiable":
                    headers["Content-Range"]=f"bytes */{size}"
                    return Response(status_code=416,headers=headers)
                return api_error(400,"invalid_range","Chỉ hỗ trợ một byte range hợp lệ.")
            status=206;headers["Content-Range"]=f"bytes {start}-{end}/{size}"
        length=max(0,end-start+1);headers["Content-Length"]=str(length)
        if request.method=="HEAD":handle.close();return Response(status_code=status,headers=headers)
        def stream_audio():
            remaining=length
            try:
                handle.seek(start)
                while remaining:
                    chunk=handle.read(min(256*1024,remaining))
                    if not chunk:break
                    remaining-=len(chunk);yield chunk
            finally:handle.close()
        return StreamingResponse(stream_audio(),status_code=status,headers=headers)

    @app.get("/api/v1/projects/{project_id}/transcripts/revisions/{revision_id}")
    def get_transcript_revision(project_id: str, revision_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, revision = uuid.UUID(project_id), uuid.UUID(revision_id)
            if str(project) != project_id.lower() or str(revision) != revision_id.lower():
                raise ValueError
            return transcript_service.get_revision(str(project), str(revision))
        except ValueError:
            return api_error(422, "invalid_revision_id", "Project và Revision ID phải là UUID chuẩn.")
        except TranscriptError as exc:
            return transcript_exception(exc)

    @app.patch("/api/v1/projects/{project_id}/transcripts/revisions/{revision_id}")
    def save_transcript_draft(project_id: str, revision_id: str, body: TranscriptRevisionSave, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, revision = uuid.UUID(project_id), uuid.UUID(revision_id)
            if str(project) != project_id.lower() or str(revision) != revision_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_revision_id", "Project và Revision ID phải là UUID chuẩn.")
        try:
            return transcript_service.save_edits(
                str(project), str(revision), body.expected_lock_version,
                [edit.model_dump(mode="json", exclude_unset=True) for edit in body.edits], request.headers.get("idempotency-key", ""),
            )
        except (TranscriptError, IdempotencyConflict) as exc:
            return transcript_exception(exc)

    @app.post("/api/v1/projects/{project_id}/transcripts/revisions/{revision_id}/segments/{row_id}/split")
    def split_transcript_segment(project_id: str, revision_id: str, row_id: str, body: TranscriptSplitRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, revision, row = uuid.UUID(project_id), uuid.UUID(revision_id), uuid.UUID(row_id)
            if str(project) != project_id.lower() or str(revision) != revision_id.lower() or str(row) != row_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_revision_id", "Project, Revision và Segment ID phải là UUID chuẩn.")
        try:
            return transcript_service.split_segment(str(project), str(revision), str(row), body.expected_lock_version, body.split_at_codepoint, body.split_at_us, request.headers.get("idempotency-key", ""))
        except (TranscriptError, IdempotencyConflict) as exc:
            return transcript_exception(exc)

    @app.post("/api/v1/projects/{project_id}/transcripts/revisions/{revision_id}/segments/{row_id}/merge-next")
    def merge_transcript_segment(project_id: str, revision_id: str, row_id: str, body: TranscriptMergeRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, revision, row = uuid.UUID(project_id), uuid.UUID(revision_id), uuid.UUID(row_id)
            if str(project) != project_id.lower() or str(revision) != revision_id.lower() or str(row) != row_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_revision_id", "Project, Revision và Segment ID phải là UUID chuẩn.")
        try:
            return transcript_service.merge_next(str(project), str(revision), str(row), body.expected_lock_version, body.merged_text, request.headers.get("idempotency-key", ""))
        except (TranscriptError, IdempotencyConflict) as exc:
            return transcript_exception(exc)

    @app.post("/api/v1/projects/{project_id}/transcripts/revisions/{revision_id}/coverage-groups/{group_id}/review")
    def review_transcript_coverage_group(project_id: str, revision_id: str, group_id: str, body: TranscriptReviewRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, revision, group = uuid.UUID(project_id), uuid.UUID(revision_id), uuid.UUID(group_id)
            if str(project) != project_id.lower() or str(revision) != revision_id.lower() or str(group) != group_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_revision_id", "Project, Revision và Coverage ID phải là UUID chuẩn.")
        try:
            return transcript_service.review_group(str(project), str(revision), str(group), body.expected_lock_version, request.headers.get("idempotency-key", ""))
        except (TranscriptError, IdempotencyConflict) as exc:
            return transcript_exception(exc)

    @app.post("/api/v1/projects/{project_id}/transcripts/revisions/{revision_id}/accept")
    def accept_transcript_revision(project_id: str, revision_id: str, body: TranscriptAcceptRequest, request: Request):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project, revision = uuid.UUID(project_id), uuid.UUID(revision_id)
            if str(project) != project_id.lower() or str(revision) != revision_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_revision_id", "Project và Revision ID phải là UUID chuẩn.")
        try:
            return transcript_service.accept(str(project), str(revision), body.expected_lock_version, str(body.expected_active_revision_id) if body.expected_active_revision_id else None, request.headers.get("idempotency-key", ""))
        except (TranscriptError, IdempotencyConflict) as exc:
            return transcript_exception(exc)

    @app.api_route("/api/v1/projects/{project_id}/media/{asset_id}/stream", methods=["GET", "HEAD"])
    def stream_project_media(project_id: str, asset_id: str, request: Request):
        current = require_session(request)
        if isinstance(current, JSONResponse):
            return current
        try:
            project = uuid.UUID(project_id)
            asset = uuid.UUID(asset_id)
            if str(project) != project_id.lower() or str(asset) != asset_id.lower():
                raise ValueError
        except ValueError:
            return api_error(422, "invalid_media_id", "Project và Asset ID phải là UUID chuẩn.")
        if database.get_project(str(project)) is None:
            return api_error(404, "project_not_found", "Project was not found.")
        try:
            opened = media_service.open_media_stream(str(project), str(asset))
        except MediaError as exc:
            status = 404 if exc.code == "asset_not_found" else 415 if exc.code == "media_type_unsupported" else 409
            return api_error(status, exc.code, "Video hiện không sẵn sàng để phát.")
        headers = {
            "Accept-Ranges": "bytes",
            "ETag": opened.etag,
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        }
        if_none_match = request.headers.get("if-none-match", "")
        if any(tag.strip() == "*" or tag.strip().removeprefix("W/") == opened.etag for tag in if_none_match.split(",")):
            opened.handle.close()
            return Response(status_code=304, headers=headers)
        start, end = 0, opened.size - 1
        status = 200
        range_header = request.headers.get("range")
        if range_header and request.headers.get("if-range", opened.etag) == opened.etag:
            try:
                start, end = parse_single_byte_range(range_header, opened.size)
            except MediaError as exc:
                opened.handle.close()
                if exc.code == "range_not_satisfiable":
                    headers["Content-Range"] = f"bytes */{opened.size}"
                    return Response(status_code=416, headers=headers)
                return api_error(400, "invalid_range", "Chỉ hỗ trợ một byte range hợp lệ.")
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{opened.size}"
        length = max(0, end - start + 1)
        headers["Content-Length"] = str(length)
        headers["Content-Type"] = opened.content_type
        if request.method == "HEAD":
            opened.handle.close()
            return Response(status_code=status, headers=headers, media_type=None)
        return StreamingResponse(media_service.stream_chunks(opened, start, length), status_code=status, headers=headers, media_type=None)

    @app.post("/api/v1/jobs/{job_id}/cancel", response_model=JobRead)
    def cancel_job(job_id: str, body: EmptyJobRequest, request: Request, project_id: str | None = Query(default=None)):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        key = request.headers.get("idempotency-key", "")
        try:
            job = job_service.get_job(job_id, project_id)
            result = job_service.request_cancel(job_id, key)
            if job.get("kind") == "vieneu_batch":
                tts_service.reconcile_cancelled_job(job_id)
            elif job.get("kind") == "local_translation" and result["status"] == "CANCELLED":
                with closing(database.connect()) as connection:
                    connection.execute("UPDATE translation_runs SET status='CANCELLED',error_code='job_cancelled',completed_at=? WHERE producer_job_id=? AND status='QUEUED'", (utc_now(), job_id))
        except (JobNotFound, JobInputError, JobConflict, IdempotencyConflict) as exc:
            return job_exception(exc)
        response = JSONResponse(status_code=202 if result["status"] == "CANCEL_REQUESTED" else 200, content=result)
        return response

    @app.post("/api/v1/jobs/{job_id}/retry", response_model=JobRead)
    def retry_job(job_id: str, body: RetryJobRequest, request: Request, project_id: str | None = Query(default=None)):
        current = require_mutation_session(request)
        if isinstance(current, JSONResponse):
            return current
        key = request.headers.get("idempotency-key", "")
        try:
            job_service.get_job(job_id, project_id)
            result = job_service.retry_job(job_id, body.expected_status, key)
        except (JobNotFound, JobInputError, JobConflict, IdempotencyConflict) as exc:
            return job_exception(exc)
        return JSONResponse(status_code=202, content=result)

    return app


app = create_app(
    os.environ.get("AUTODUB_BOOTSTRAP_SECRET"),
    host=os.environ.get("APP_HOST", "127.0.0.1"),
    port=int(os.environ.get("APP_PORT", "8000")),
    allowed_origin=os.environ.get("APP_ALLOWED_ORIGIN", "http://127.0.0.1:5173"),
)
