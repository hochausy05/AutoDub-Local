"""Persistent production render Jobs built on the existing Job/artifact lifecycle."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any

from app.artifacts import ArtifactError, ArtifactPublicationService
from app.database import Database, utc_now
from app.jobs import ActivationStage, IdempotencyConflict, JobConflict, JobService
from app.render_core import RenderInputValidator, RenderOptions, RenderEngine, prefix_render_plan, probe_media
from app.render_errors import RenderError
from app.sync import SyncService
from app.subtitle_review import SubtitleReviewService
from app.windows_picker import WindowsPickerError, run_windows_picker


class RenderMP4Validator:
    version = "render-mp4-decode-v1"

    def __init__(self, ffprobe: str | None = None):
        self.ffprobe = ffprobe

    def validate(self, path: Path) -> dict[str, Any]:
        metadata = probe_media(path, self.ffprobe)
        if metadata["video_width"] <= 0 or metadata["video_height"] <= 0 or metadata["duration_us"] <= 0:
            raise ArtifactError("render_mp4_invalid")
        if not metadata.get("audio") or metadata["video_codec"] != "h264" or metadata["audio"].get("codec_name") != "aac":
            raise ArtifactError("render_mp4_profile_invalid")
        try:
            import av
            with av.open(str(path)) as container:
                video = next((stream for stream in container.streams if stream.type == "video"), None)
                audio = next((stream for stream in container.streams if stream.type == "audio"), None)
                if video is None or audio is None:
                    raise ArtifactError("render_mp4_stream_missing")
                decoded = 0
                for frame in container.decode(video):
                    decoded += 1
                if decoded < 1:
                    raise ArtifactError("render_mp4_decode_failed")
        except ArtifactError:
            raise
        except Exception as exc:
            raise ArtifactError("render_mp4_decode_failed") from exc
        return {"width": metadata["video_width"], "height": metadata["video_height"],
                "duration_us": metadata["duration_us"], "video_codec": metadata["video_codec"],
                "audio_codec": metadata["audio"]["codec_name"], "decoded_video_frames": decoded}


class RenderJobService:
    KIND = "video_render"

    def __init__(self, database: Database, jobs: JobService, artifacts: ArtifactPublicationService,
                 sync: SyncService, engine: RenderEngine):
        self.database, self.jobs, self.artifacts, self.sync, self.engine = database, jobs, artifacts, sync, engine
        self.validator = RenderInputValidator(database, sync)
        self.subtitle_reviews = SubtitleReviewService(database, jobs, self.validator)
        self.output_picker_path = Path(__file__).resolve().parents[2] / "scripts" / "windows" / "picker.ps1"
        # Long enough to cover subtitle preparation/review and preview; the
        # selection remains one-use and bound to the same session, Project and
        # verified directory identity.
        self.output_selection_ttl = 1800

    @staticmethod
    def _directory_identity(path: Path) -> tuple[Path, dict[str, int]]:
        try:
            if not path.is_absolute() or not path.is_dir() or path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                raise RenderError("render_output_directory_invalid")
            resolved = path.resolve(strict=True)
            info = resolved.stat()
            identity = {"device": int(info.st_dev), "inode": int(info.st_ino)}
            return resolved, identity
        except RenderError:
            raise
        except OSError as exc:
            raise RenderError("render_output_directory_unavailable") from exc

    def _issue_output_selection(self, project_id: str, session_token: str, path: Path) -> dict[str, Any]:
        resolved, identity = self._directory_identity(path)
        token = os.urandom(32).hex()
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        with closing(self.database.connect()) as connection:
            if connection.execute("SELECT 1 FROM projects WHERE id=? AND deleted_at IS NULL", (project_id,)).fetchone() is None:
                raise RenderError("project_not_found")
            connection.execute("""INSERT INTO render_output_selections(id_hash,project_id,session_hash,private_path,
                directory_identity_json,expires_at,status,created_at) VALUES(?,?,?,?,?,?,'ISSUED',?)""",
                (token_hash, project_id, hashlib.sha256(session_token.encode("utf-8")).hexdigest(), str(resolved),
                 json.dumps(identity, sort_keys=True), time.time() + self.output_selection_ttl, utc_now()))
        return {"selection_id": token, "directory_name": resolved.name or str(resolved),
                "display_path": str(resolved), "expires_in_seconds": self.output_selection_ttl}

    def renew_output_selection(self, project_id: str, session_token: str, token: str) -> dict[str, Any]:
        try:
            token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        except (UnicodeEncodeError, AttributeError) as exc:
            raise RenderError("render_output_selection_invalid") from exc
        session_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                selection = connection.execute("SELECT * FROM render_output_selections WHERE id_hash=?", (token_hash,)).fetchone()
                if (selection is None or selection["project_id"] != project_id
                        or selection["session_hash"] != session_hash or selection["status"] != "ISSUED"):
                    raise RenderError("render_output_selection_invalid")
                output_dir, identity = self._directory_identity(Path(selection["private_path"]))
                if identity != json.loads(selection["directory_identity_json"]):
                    raise RenderError("render_output_directory_changed")
                connection.execute("UPDATE render_output_selections SET expires_at=? WHERE id_hash=? AND status='ISSUED'",
                                   (time.time() + self.output_selection_ttl, token_hash))
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        return {"selection_id": token, "directory_name": output_dir.name or str(output_dir),
                "display_path": str(output_dir), "expires_in_seconds": self.output_selection_ttl}

    def choose_output_directory(self, project_id: str, session_token: str) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            if connection.execute("SELECT 1 FROM projects WHERE id=? AND deleted_at IS NULL", (project_id,)).fetchone() is None:
                raise RenderError("project_not_found")
        nonce = os.urandom(32).hex()
        try:
            response = run_windows_picker(self.output_picker_path,
                {"nonce": nonce, "purpose": "render_output", "project_id": project_id})
        except WindowsPickerError as exc:
            raise RenderError(exc.code) from exc
        if response.get("cancelled") is True:
            raise RenderError("selection_cancelled")
        raw_path = response.get("path")
        if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
            raise RenderError("picker_protocol_invalid")
        return self._issue_output_selection(project_id, session_token, Path(raw_path))

    def readiness(self, project_id: str) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            active = connection.execute("SELECT plan_id FROM project_active_sync_plans WHERE project_id=?", (project_id,)).fetchone()
        if not active:
            return {"ready": False, "code": "sync_plan_missing", "sync_plan_id": None}
        try:
            plan = self.validator.prepare(project_id, active["plan_id"])
        except RenderError as exc:
            return {"ready": False, "code": exc.code, "sync_plan_id": active["plan_id"]}
        return {"ready": True, "code": None, "sync_plan_id": plan.sync_plan_id,
                "source_sha256": plan.source_sha256, "source_width": probe_media(plan.source_path)["video_width"],
                "source_height": probe_media(plan.source_path)["video_height"],
                "planned_duration_us": plan.time_map.output_duration_us, "output_sample_count": plan.output_sample_count}

    def create(self, project_id: str, *, session_token: str, output_selection_id: str, sync_plan_id: str, filename: str,
               horizontal_flip: bool, mute_original_audio: bool, replace_subtitles: bool,
               key: str) -> dict[str, Any]:
        self.jobs.validate_idempotency_key(key)
        if type(replace_subtitles) is not bool:
            raise RenderError("render_options_invalid")
        if (not isinstance(filename, str) or len(filename) > 180 or filename.strip() != filename
                or not filename.lower().endswith(".mp4") or filename in {".", ".."}
                or any(char in filename for char in '<>:"/\\|?*') or filename[-1:] in {".", " "}
                or filename.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}):
            raise RenderError("render_filename_invalid")
        if type(horizontal_flip) is not bool or type(mute_original_audio) is not bool:
            raise RenderError("render_options_invalid")
        plan = self.validator.prepare(project_id, sync_plan_id)
        try:
            output_token_hash = hashlib.sha256(output_selection_id.encode("ascii")).hexdigest()
        except (UnicodeEncodeError, AttributeError) as exc:
            raise RenderError("render_output_selection_invalid") from exc
        session_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
        reservation_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
        with closing(self.database.connect()) as connection:
            selection = connection.execute("SELECT * FROM render_output_selections WHERE id_hash=?", (output_token_hash,)).fetchone()
        if selection is None or selection["project_id"] != project_id or selection["session_hash"] != session_hash:
            raise RenderError("render_output_selection_invalid")
        if selection["status"] == "ISSUED" and selection["expires_at"] <= time.time():
            raise RenderError("render_output_selection_expired")
        if selection["status"] == "CLAIMED" and selection["reservation_key_hash"] != reservation_hash:
            raise RenderError("render_output_selection_claimed")
        output_dir, directory_identity = self._directory_identity(Path(selection["private_path"]))
        if directory_identity != json.loads(selection["directory_identity_json"]):
            raise RenderError("render_output_directory_changed")
        if replace_subtitles:
            subtitle_plan, subtitle_revision = self.subtitle_reviews.active_plan(project_id, sync_plan_id)
        else:
            subtitle_plan, subtitle_revision = None, None
        options = RenderOptions(horizontal_flip=horizontal_flip, mute_original_audio=mute_original_audio,
            subtitle_replacement_enabled=replace_subtitles, subtitle_region_plan=subtitle_plan)
        from dataclasses import replace
        profile_plan = replace(plan, options=options)
        snapshot = {"schema_version": 1, "sync_plan_id": plan.sync_plan_id,
                    "sync_plan_sha256": plan.sync_plan_sha256, "source_sha256": plan.source_sha256,
                    "source_generation": plan.source_generation,
                    "translation_revision_id": plan.translation_revision_id,
                    "translation_generation": plan.translation_generation,
                    "tts_manifest_artifact_id": plan.tts_manifest_artifact_id,
                    "active_plan_generation": plan.active_plan_generation,
                    "render_profile_fingerprint": profile_plan.profile_fingerprint,
                    "output_selection_id_hash": output_token_hash,
                    "output_directory_identity": directory_identity,
                    "subtitle_review_revision_id": subtitle_revision["revision_id"] if subtitle_revision else None,
                    "subtitle_review_plan_sha256": subtitle_revision["plan_sha256"] if subtitle_revision else None,
                    "options": {"horizontal_flip": horizontal_flip, "mute_original_audio": mute_original_audio,
                                "replace_subtitles": replace_subtitles, "filename": filename}}
        digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        request_digest = self.jobs._digest({"project_id": project_id, "snapshot": snapshot, "digest": digest})
        scope = f"job:create:{project_id}:{self.KIND}"
        with closing(self.database.connect()) as connection:
            previous = connection.execute("SELECT request_digest,response_json FROM idempotency_records WHERE scope=? AND idempotency_key=?",
                                          (scope, key)).fetchone()
        if previous:
            if previous["request_digest"] != request_digest:
                raise IdempotencyConflict
            prior_job_id = json.loads(previous["response_json"])["job_id"]
            return self.jobs.get_job(prior_job_id, project_id)

        destination = output_dir / filename
        if destination.exists():
            raise RenderError("render_output_collision")
        try:
            free_bytes = shutil.disk_usage(output_dir).free
        except OSError as exc:
            raise RenderError("render_output_directory_unavailable") from exc
        estimated_bytes = max(256 * 1024 * 1024, plan.source_file_size * 2)
        if free_bytes < estimated_bytes:
            raise RenderError("render_output_insufficient_space")
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                current = connection.execute("SELECT status,reservation_key_hash,session_hash,project_id,expires_at FROM render_output_selections WHERE id_hash=?", (output_token_hash,)).fetchone()
                if (current is None or current["session_hash"] != session_hash or current["project_id"] != project_id
                        or (current["status"] == "ISSUED" and current["expires_at"] <= time.time())
                        or (current["status"] == "CLAIMED" and current["reservation_key_hash"] != reservation_hash)):
                    raise RenderError("render_output_selection_claimed")
                connection.execute("UPDATE render_output_selections SET status='CLAIMED',reservation_key_hash=?,claimed_at=COALESCE(claimed_at,?) WHERE id_hash=?",
                    (reservation_hash, utc_now(), output_token_hash))
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        with closing(self.database.connect()) as connection:
            current = connection.execute("SELECT input_fingerprint,pointer_generation FROM stage_pointers WHERE project_id=? AND stage='render'", (project_id,)).fetchone()
        # JobService atomically advances render input and captures its CAS generations.
        try:
            return self.jobs.create_job(project_id, self.KIND, snapshot, key,
                activation_stage=ActivationStage.RENDER, update_stage_input="render",
                request_digest_value={"project_id": project_id, "snapshot": snapshot, "digest": digest},
                active_job_kinds=("video_render", "render_preview"))
        except JobConflict:
            with closing(self.database.connect()) as connection:
                connection.execute("UPDATE render_output_selections SET status='ISSUED',reservation_key_hash=NULL,claimed_at=NULL WHERE id_hash=? AND status='CLAIMED' AND reservation_key_hash=?",
                                   (output_token_hash, reservation_hash))
            raise

    def history(self, project_id: str) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            rows = connection.execute("""SELECT r.*,a.managed_relative_path,a.sha256,a.file_size,j.status AS job_status,
                e.id AS export_id,e.filename AS export_filename,e.destination_path AS export_path,
                e.status AS export_status,e.output_sha256 AS export_sha256,e.output_size AS export_size,e.error_code AS export_error_code
                FROM render_runs r JOIN artifacts a ON a.id=r.artifact_id JOIN jobs j ON j.id=r.job_id
                LEFT JOIN render_export_records e ON e.id=(SELECT x.id FROM render_export_records x WHERE x.job_id=r.job_id ORDER BY x.created_at DESC,x.id DESC LIMIT 1)
                WHERE r.project_id=? ORDER BY r.created_at DESC""", (project_id,)).fetchall()
            values = [dict(row) for row in rows]
            for row in values:
                if row.get("export_status") == "EXPORTED" and not Path(row["export_path"]).is_file():
                    connection.execute("UPDATE render_export_records SET status='MISSING',error_code='render_export_missing',completed_at=? WHERE id=? AND status='EXPORTED'",
                                       (utc_now(), row["export_id"]))
                    row["export_status"], row["export_error_code"] = "MISSING", "render_export_missing"
        return values

    def create_preview(self, project_id: str, *, sync_plan_id: str, horizontal_flip: bool,
                       mute_original_audio: bool, replace_subtitles: bool, key: str) -> dict[str, Any]:
        self.jobs.validate_idempotency_key(key)
        if any(type(value) is not bool for value in (horizontal_flip, mute_original_audio, replace_subtitles)):
            raise RenderError("render_options_invalid")
        plan = self.validator.prepare(project_id, sync_plan_id)
        subtitle_plan = subtitle_revision = None
        if replace_subtitles:
            subtitle_plan, subtitle_revision = self.subtitle_reviews.active_plan(project_id, sync_plan_id)
        preview_us = min(10_000_000, plan.time_map.output_duration_us)
        options = RenderOptions(horizontal_flip=horizontal_flip, mute_original_audio=mute_original_audio,
            subtitle_replacement_enabled=replace_subtitles, subtitle_region_plan=subtitle_plan)
        from dataclasses import replace
        preview_plan = replace(plan, options=options, preview_duration_us=preview_us)
        snapshot = {"schema_version": 1, "kind": "render_preview", "sync_plan_id": plan.sync_plan_id,
            "sync_plan_sha256": plan.sync_plan_sha256, "source_sha256": plan.source_sha256,
            "source_generation": plan.source_generation, "translation_revision_id": plan.translation_revision_id,
            "translation_generation": plan.translation_generation, "tts_manifest_artifact_id": plan.tts_manifest_artifact_id,
            "active_plan_generation": plan.active_plan_generation, "preview_duration_us": preview_us,
            "render_profile_fingerprint": preview_plan.profile_fingerprint,
            "subtitle_review_revision_id": subtitle_revision["revision_id"] if subtitle_revision else None,
            "subtitle_review_plan_sha256": subtitle_revision["plan_sha256"] if subtitle_revision else None,
            "options": {"horizontal_flip": horizontal_flip, "mute_original_audio": mute_original_audio,
                "replace_subtitles": replace_subtitles}}
        return self.jobs.create_job(project_id, "render_preview", snapshot, key,
            request_digest_value={"project_id": project_id, "snapshot": snapshot},
            active_job_kinds=("video_render", "render_preview"))

    def preview_result(self, project_id: str, job_id: str) -> dict[str, Any]:
        job = self.jobs.get_job(job_id, project_id)
        if job["kind"] != "render_preview": raise RenderError("render_preview_not_found")
        with closing(self.database.connect()) as connection:
            artifact = connection.execute("SELECT id FROM artifacts WHERE producer_job_id=? AND project_id=? AND kind='render_preview_mp4' AND status='READY'", (job_id, project_id)).fetchone()
        if artifact:
            value = self.artifacts.verify_ready(artifact["id"], project_id)
            metadata = value["verification_metadata"]
        else:
            metadata = None
        return {"job": job, "artifact_id": artifact["id"] if artifact else None, "verification": metadata}

    def open_export(self, project_id: str, export_id: str, *, folder: bool = False) -> dict[str, str]:
        if os.name != "nt":
            raise RenderError("render_native_open_unavailable")
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT * FROM render_export_records WHERE id=? AND project_id=?",
                                     (export_id, project_id)).fetchone()
        if row is None:
            raise RenderError("render_export_not_found")
        if row["status"] != "EXPORTED":
            raise RenderError("render_export_not_available")
        destination = Path(row["destination_path"])
        try:
            output_dir, identity = self._directory_identity(destination.parent)
        except RenderError:
            raise
        if identity != json.loads(row["directory_identity_json"]):
            raise RenderError("render_output_directory_changed")
        if not destination.is_file():
            with closing(self.database.connect()) as connection:
                connection.execute("UPDATE render_export_records SET status='MISSING',error_code='render_export_missing',completed_at=? WHERE id=? AND status='EXPORTED'",
                                   (utc_now(), export_id))
            raise RenderError("render_export_missing")
        digest = hashlib.sha256()
        size = 0
        with destination.open("rb") as stream:
            while chunk := stream.read(4 * 1024 * 1024):
                digest.update(chunk)
                size += len(chunk)
        if size != row["output_size"] or digest.hexdigest() != row["output_sha256"]:
            with closing(self.database.connect()) as connection:
                connection.execute("UPDATE render_export_records SET status='FAILED',error_code='render_export_changed',completed_at=? WHERE id=? AND status='EXPORTED'",
                                   (utc_now(), export_id))
            raise RenderError("render_export_changed")
        os.startfile(str(output_dir if folder else destination))
        return {"status": "OPENED", "target": "folder" if folder else "video"}

    def retry_export(self, project_id: str, export_id: str, *, session_token: str, output_selection_id: str,
                     filename: str, key: str) -> dict[str, Any]:
        self.jobs.validate_idempotency_key(key)
        if (not isinstance(filename, str) or len(filename) > 180 or filename.strip() != filename
                or not filename.lower().endswith(".mp4") or filename in {".", ".."}
                or any(char in filename for char in '<>:"/\\|?*') or filename[-1:] in {".", " "}):
            raise RenderError("render_filename_invalid")
        try: selection_hash = hashlib.sha256(output_selection_id.encode("ascii")).hexdigest()
        except (UnicodeEncodeError, AttributeError) as exc: raise RenderError("render_output_selection_invalid") from exc
        session_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
        reservation_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
        scope = f"render_export_retry:{project_id}:{export_id}"
        digest = self.jobs._digest({"project_id": project_id, "export_id": export_id,
            "selection_hash": selection_hash, "filename": filename})
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                previous = connection.execute("SELECT request_digest,response_json FROM idempotency_records WHERE scope=? AND idempotency_key=?", (scope, key)).fetchone()
                if previous:
                    if previous["request_digest"] != digest: raise IdempotencyConflict
                    response = json.loads(previous["response_json"])
                    connection.commit()
                    return self._export_retry_result(project_id, response["export_id"])
                original = connection.execute("SELECT * FROM render_export_records WHERE id=? AND project_id=?", (export_id, project_id)).fetchone()
                if original is None: raise RenderError("render_export_not_found")
                if original["status"] not in {"FAILED", "MISSING"}: raise RenderError("render_export_not_retryable")
                artifact = self.artifacts.verify_ready(original["artifact_id"], project_id)
                selection = connection.execute("SELECT * FROM render_output_selections WHERE id_hash=?", (selection_hash,)).fetchone()
                if (selection is None or selection["project_id"] != project_id or selection["session_hash"] != session_hash):
                    raise RenderError("render_output_selection_invalid")
                if selection["status"] == "ISSUED" and selection["expires_at"] <= time.time(): raise RenderError("render_output_selection_expired")
                if selection["status"] == "CLAIMED" and selection["reservation_key_hash"] != reservation_hash:
                    raise RenderError("render_output_selection_claimed")
                output_dir, identity = self._directory_identity(Path(selection["private_path"]))
                if identity != json.loads(selection["directory_identity_json"]): raise RenderError("render_output_directory_changed")
                destination = output_dir / filename
                if destination.exists(): raise RenderError("render_output_collision")
                connection.execute("UPDATE render_output_selections SET status='CLAIMED',reservation_key_hash=?,claimed_at=COALESCE(claimed_at,?) WHERE id_hash=?",
                    (reservation_hash, utc_now(), selection_hash))
                new_export_id, stamp = str(uuid.uuid4()), utc_now()
                connection.execute("""INSERT INTO render_export_records(id,project_id,job_id,artifact_id,selection_id_hash,
                    filename,destination_path,directory_identity_json,status,created_at) VALUES(?,?,?,?,?,?,?,?, 'PENDING',?)""",
                    (new_export_id, project_id, original["job_id"], artifact["id"], selection_hash, filename,
                     str(destination), json.dumps(identity, sort_keys=True), stamp))
                response = {"export_id": new_export_id}
                connection.execute("INSERT INTO idempotency_records(scope,idempotency_key,request_digest,project_id,response_json,created_at) VALUES(?,?,?,?,?,?)",
                    (scope, key, digest, project_id, json.dumps(response), stamp))
                connection.commit()
            except BaseException:
                connection.rollback(); raise
        RenderWorker(self)._publish_export(project_id, original["job_id"], artifact["id"], export_record_id=new_export_id)
        return self._export_retry_result(project_id, new_export_id)

    def _export_retry_result(self, project_id: str, export_id: str) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT id,status,filename,output_sha256,output_size,error_code FROM render_export_records WHERE project_id=? AND id=?", (project_id, export_id)).fetchone()
        if row is None: raise RenderError("render_export_not_found")
        return dict(row)


class RenderWorker:
    def __init__(self, service: RenderJobService, job_kind: str = "video_render"):
        self.service, self.jobs, self.artifacts, self.database = service, service.jobs, service.artifacts, service.database
        self.job_kind = job_kind
        self.artifacts.validators.setdefault("render_preview_mp4", RenderMP4Validator(service.engine.ffprobe))
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.active_lock = threading.Lock()
        self.active_job_id: str | None = None

    def start(self) -> None:
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._loop, name="autodub-render", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        with self.active_lock:
            active = self.active_job_id
        if active:
            try: self.jobs.request_cancel(active, f"render-shutdown-{uuid.uuid4().hex}")
            except JobConflict: pass
        if self.thread: self.thread.join(timeout=40)

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try: worked = self.run_once()
            except Exception: worked = False
            if not worked: self.stop_event.wait(0.25)

    def _cancelled(self, job_id: str) -> bool:
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self.stop_event.is_set() or row is None or row["status"] != "RUNNING"

    def run_once(self) -> bool:
        if self.stop_event.is_set(): return False
        job = self.jobs.claim_next_job(self.job_kind)
        if not job: return False
        with self.active_lock: self.active_job_id = job["id"]
        try: self._process(job)
        finally:
            with self.active_lock: self.active_job_id = None
        return True

    def _process(self, job: dict[str, Any]) -> None:
        job_id, attempt_id = job["id"], job["attempt"]["id"]
        scratch: Path | None = None
        try:
            is_preview = job["kind"] == "render_preview"
            with closing(self.database.connect()) as connection:
                snapshot = json.loads(connection.execute("SELECT input_snapshot FROM jobs WHERE id=?", (job_id,)).fetchone()[0])
                selection = None if is_preview else connection.execute("SELECT * FROM render_output_selections WHERE id_hash=? AND project_id=?",
                    (snapshot["output_selection_id_hash"], job["project_id"])).fetchone()
            if not is_preview:
                if selection is None or selection["status"] != "CLAIMED": raise RenderError("render_output_selection_invalid")
                output_dir, directory_identity = self.service._directory_identity(Path(selection["private_path"]))
                if (directory_identity != snapshot["output_directory_identity"]
                        or directory_identity != json.loads(selection["directory_identity_json"])):
                    raise RenderError("render_output_directory_changed")
                destination_path = output_dir / snapshot["options"]["filename"]
                if destination_path.exists(): raise RenderError("render_output_collision")
            plan = self.service.validator.prepare(job["project_id"], snapshot["sync_plan_id"])
            if (plan.sync_plan_sha256 != snapshot["sync_plan_sha256"] or plan.source_sha256 != snapshot["source_sha256"]
                    or plan.translation_revision_id != snapshot["translation_revision_id"]
                    or plan.tts_manifest_artifact_id != snapshot["tts_manifest_artifact_id"]):
                raise RenderError("render_dependencies_stale")
            opts = snapshot["options"]
            self.jobs.update_attempt_progress(job_id, attempt_id, {"phase": "validate_dependencies"})
            if opts["replace_subtitles"]:
                subtitle_plan, subtitle_revision = self.service.subtitle_reviews.active_plan(
                    job["project_id"], snapshot["sync_plan_id"])
                if (subtitle_revision["revision_id"] != snapshot.get("subtitle_review_revision_id")
                        or subtitle_revision["plan_sha256"] != snapshot.get("subtitle_review_plan_sha256")):
                    raise RenderError("subtitle_review_stale")
            else:
                subtitle_plan = None
            plan = __import__("dataclasses").replace(plan, options=RenderOptions(
                horizontal_flip=opts["horizontal_flip"], mute_original_audio=opts["mute_original_audio"],
                subtitle_replacement_enabled=opts["replace_subtitles"], subtitle_region_plan=subtitle_plan))
            if self._cancelled(job_id): raise RenderError("render_cancelled")
            self.jobs.update_attempt_progress(job_id, attempt_id, {"phase": "preview_encode" if is_preview else "encode_video_audio"})
            scratch = self.artifacts._ensure_directory(PurePosixPath(f"scratch/render-{job_id}"))
            if is_preview:
                plan = prefix_render_plan(plan, snapshot["preview_duration_us"], scratch)
            if opts["mute_original_audio"]:
                evidence = self.service.engine.render(plan, scratch, cancelled=lambda: self._cancelled(job_id))
            else:
                evidence = self.service.engine.render_with_original_audio(plan, scratch, cancelled=lambda: self._cancelled(job_id))
            if self._cancelled(job_id): raise RenderError("render_cancelled")
            self.jobs.update_attempt_progress(job_id, attempt_id, {"phase": "verify_encoded_output"})
            # Revalidate authoritative dependencies immediately before artifact publication.
            current = self.service.validator.prepare(job["project_id"], snapshot["sync_plan_id"])
            if (current.sync_plan_sha256 != plan.sync_plan_sha256 or current.source_sha256 != plan.source_sha256
                    or current.source_generation != snapshot["source_generation"]
                    or current.translation_generation != snapshot["translation_generation"]
                    or current.active_plan_generation != snapshot["active_plan_generation"]):
                raise RenderError("render_dependencies_stale")
            if opts["replace_subtitles"]:
                _current_subtitles, current_revision = self.service.subtitle_reviews.active_plan(
                    job["project_id"], snapshot["sync_plan_id"])
                if (current_revision["revision_id"] != snapshot.get("subtitle_review_revision_id")
                        or current_revision["plan_sha256"] != snapshot.get("subtitle_review_plan_sha256")):
                    raise RenderError("subtitle_review_stale")
            content_fp = hashlib.sha256(json.dumps({"snapshot": snapshot, "output_sha256": evidence.sha256}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            self.jobs.update_attempt_progress(job_id, attempt_id, {"phase": "publish_verified_artifact"})
            with evidence.output_path.open("rb") as output_stream:
                published = self.artifacts.publish(project_id=job["project_id"], job_id=job_id, attempt_id=attempt_id,
                    kind="render_preview_mp4" if is_preview else "render_mp4", input_fingerprint=job["input_fingerprint"], content_fingerprint=content_fp,
                    fingerprint_version=1, source=output_stream, validator_cancelled=lambda: self._cancelled(job_id),
                    ready_hook=None if is_preview else self._persist_run(job, plan, opts, evidence, snapshot, str(destination_path),
                                                  json.loads(selection["directory_identity_json"])))
            completion = self.artifacts.completion_evidence(job_id, attempt_id, [published["id"]])
            completed_job = self.jobs.complete_attempt(job_id, attempt_id, completion,
                activation_guard=None if is_preview else lambda conn: self._dependencies_current(conn, job["project_id"], snapshot))
            if completed_job.get("status") == "READY" and not is_preview:
                self._publish_export(job["project_id"], job_id, published["id"])
        except (RenderError, ArtifactError, JobConflict, OSError, ValueError, KeyError, sqlite3.Error) as exc:
            self.jobs.fail_attempt(job_id, attempt_id, getattr(exc, "code", "render_worker_failed"),
                                   retryable=getattr(exc, "code", "") in {"render_ffmpeg_timeout", "render_worker_failed"})
        finally:
            if scratch is not None:
                shutil.rmtree(scratch, ignore_errors=True)

    @staticmethod
    def _dependencies_current(connection: sqlite3.Connection, project_id: str, snapshot: dict[str, Any]) -> bool:
        row = connection.execute("SELECT plan_id FROM project_active_sync_plans WHERE project_id=?", (project_id,)).fetchone()
        plan = connection.execute("SELECT status,plan_sha256 FROM sync_plans WHERE project_id=? AND id=?", (project_id, snapshot["sync_plan_id"])).fetchone()
        return bool(row and row["plan_id"] == snapshot["sync_plan_id"] and plan and plan["status"] == "APPROVED" and plan["plan_sha256"] == snapshot["sync_plan_sha256"])

    def _persist_run(self, job, plan, options, evidence, snapshot, destination_path, directory_identity):
        def persist(connection, artifact_id):
            render_id = str(uuid.uuid4())
            stamp = utc_now()
            connection.execute("""INSERT INTO render_runs(id,project_id,job_id,attempt_id,artifact_id,sync_plan_id,
                input_snapshot,options_json,encoder,planned_duration_us,actual_duration_us,width,height,verification_json,
                output_sha256,output_size,status,created_at,completed_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'READY',?,?)""",
                (render_id, job["project_id"], job["id"], job["attempt"]["id"], artifact_id,
                 plan.sync_plan_id, json.dumps({"sync_plan_sha256": plan.sync_plan_sha256, "source_sha256": plan.source_sha256,
                 "translation_revision_id": plan.translation_revision_id, "tts_manifest_artifact_id": plan.tts_manifest_artifact_id,
                 "subtitle_review_revision_id": snapshot.get("subtitle_review_revision_id"),
                 "subtitle_review_plan_sha256": snapshot.get("subtitle_review_plan_sha256")}, sort_keys=True),
                 json.dumps(options, sort_keys=True), evidence.encoder, evidence.planned_duration_us, evidence.output_duration_us,
                 evidence.output_width, evidence.output_height, json.dumps({"frame_count": evidence.output_frame_count,
                 "decoded_frames": evidence.output_frame_count, "audio_samples": evidence.output_audio_decoded_sample_count,
                 "audio_sample_rate": evidence.output_audio_sample_rate, "loudness_lufs": evidence.output_audio_loudness_lufs,
                 "true_peak_dbtp": evidence.output_audio_true_peak_dbfs, "max_frame_timing_error_us": str(evidence.max_frame_pts_error_us),
                 "encoder_selection_reason": evidence.encoder_selection_reason}, sort_keys=True),
                 evidence.sha256, evidence.file_size, stamp, stamp))
            connection.execute("""INSERT INTO render_export_records(id,project_id,job_id,artifact_id,selection_id_hash,
                filename,destination_path,directory_identity_json,status,created_at)
                VALUES(?,?,?,?,?,?,?,?, 'PENDING',?)""",
                (str(uuid.uuid4()), job["project_id"], job["id"], artifact_id,
                 snapshot["output_selection_id_hash"], options["filename"], destination_path,
                 json.dumps(directory_identity, sort_keys=True), stamp))
        return persist

    def _publish_export(self, project_id: str, job_id: str, artifact_id: str, *, export_record_id: str | None = None) -> None:
        temporary: Path | None = None
        row = None
        try:
            with closing(self.database.connect()) as connection:
                row = (connection.execute("SELECT * FROM render_export_records WHERE project_id=? AND id=? AND job_id=?",
                        (project_id, export_record_id, job_id)).fetchone() if export_record_id else
                    connection.execute("SELECT * FROM render_export_records WHERE project_id=? AND job_id=? ORDER BY created_at,id LIMIT 1",
                        (project_id, job_id)).fetchone())
            if row is None:
                raise RenderError("render_export_record_missing")
            destination = Path(row["destination_path"])
            output_dir, identity = self.service._directory_identity(destination.parent)
            if identity != json.loads(row["directory_identity_json"]):
                raise RenderError("render_output_directory_changed")
            if destination.exists():
                raise RenderError("render_output_collision")
            artifact = self.artifacts.verify_ready(artifact_id, project_id)
            source = self.artifacts._path(artifact["managed_relative_path"])
            expected_hash, expected_size = artifact["sha256"], artifact["file_size"]
            if not source.is_file() or source.stat().st_size != expected_size:
                raise RenderError("render_artifact_missing")
            temporary = output_dir / f".{destination.name}.autodub-{uuid.uuid4().hex}.tmp"
            digest = hashlib.sha256()
            copied = 0
            with source.open("rb") as incoming, temporary.open("xb") as outgoing:
                while True:
                    chunk = incoming.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    outgoing.write(chunk)
                    digest.update(chunk)
                    copied += len(chunk)
                outgoing.flush()
                os.fsync(outgoing.fileno())
            actual_hash = digest.hexdigest()
            if copied != expected_size or actual_hash != expected_hash:
                raise RenderError("render_export_integrity_failed")
            current_dir, current_identity = self.service._directory_identity(output_dir)
            if current_dir != output_dir or current_identity != identity or destination.exists():
                raise RenderError("render_output_collision" if destination.exists() else "render_output_directory_changed")
            # On Windows os.rename is atomic on the same volume and refuses to replace an existing target.
            if os.name == "nt":
                os.rename(temporary, destination)
            else:
                os.link(temporary, destination)
                temporary.unlink()
            temporary = None
            if destination.stat().st_size != expected_size:
                raise RenderError("render_export_integrity_failed")
            with closing(self.database.connect()) as connection:
                connection.execute("UPDATE render_export_records SET status='EXPORTED',output_sha256=?,output_size=?,error_code=NULL,completed_at=? WHERE id=? AND status IN ('PENDING','FAILED')",
                                   (actual_hash, copied, utc_now(), row["id"]))
        except (RenderError, OSError, ArtifactError, sqlite3.Error) as exc:
            error_code = getattr(exc, "code", "render_export_io_failed")
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            if row is not None:
                try:
                    with closing(self.database.connect()) as connection:
                        connection.execute("UPDATE render_export_records SET status='FAILED',error_code=?,completed_at=? WHERE id=? AND status IN ('PENDING','FAILED')",
                                           (error_code, utc_now(), row["id"]))
                except sqlite3.Error:
                    pass
