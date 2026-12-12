"""Durable local TTS and historical audio playback."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import threading
import time
from contextlib import closing
from typing import Any, Callable
import uuid

from app.artifacts import ArtifactError, ArtifactPublicationService
from app.database import Database, utc_now
from app.jobs import JobConflict, JobInputError, JobNotFound, JobService
from app.translation_revisions import TranslationRevisionService
from app.vieneu_runtime import TTSError, VieNeuRuntime
from app.vieneu_worker import DEFAULT_VOICE, SDK_VERSION

TTS_ADAPTER_VERSION = "vieneu-sdk-stdio-v1"
TTS_SYNTHESIS_VERSION = "vieneu-infer-batch-defaults-pcm16-v1"
TTS_FINGERPRINT_VERSION = 2
TTS_TEMPO_VERSION = "ffmpeg-atempo-pcm16-v1"
TTS_MAX_PREVIEW_TEXT = 4000
TTS_AUDIO_VERIFIER_VERSION = "ffmpeg-ffprobe-mp3-speech-v1"
TTS_AUDIO_MAX_DECODE_SECONDS = 300


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value: Any) -> str:
    return hashlib.sha256(value if isinstance(value, bytes) else _canonical(value).encode("utf-8")).hexdigest()


def _raw_fingerprint(text_hash, config, identity, logical_unit_key=None):
    return _hash({"provider": "vieneu-local", "engine": identity, "voice": config["voice"],
                  "text_sha256": text_hash, "logical_unit_key": logical_unit_key, "generation": TTS_SYNTHESIS_VERSION,
                  "fingerprint_version": TTS_FINGERPRINT_VERSION})


def _effective_fingerprint(raw_fingerprint, config, processor):
    return _hash({"raw": raw_fingerprint, "speed": config["speed"], "processor": processor})


class TTSAudioValidator:
    """Validates provider MP3 and measures decoded PCM samples, not metadata duration."""

    version = TTS_AUDIO_VERIFIER_VERSION

    codec, container, sample_rate = "mp3", "mp3", 24000

    def __init__(self, ffmpeg: str | None = None, ffprobe: str | None = None):
        self.ffmpeg = ffmpeg or os.environ.get("FFMPEG_PATH") or shutil.which("ffmpeg")
        self.ffprobe = ffprobe or os.environ.get("FFPROBE_PATH") or shutil.which("ffprobe")

    def validate(self, path: Path, cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
        if not self.ffmpeg or not self.ffprobe:
            raise ArtifactError("tts_media_tools_unavailable")
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                raise ArtifactError("tts_audio_empty")
            probe = subprocess.run([self.ffprobe, "-v", "error", "-show_entries",
                "format=format_name:stream=codec_type,codec_name,sample_rate,channels", "-of", "json", str(path)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=False)
            if probe.returncode:
                raise ArtifactError("tts_audio_corrupt")
            value = json.loads(probe.stdout.decode("utf-8", errors="strict"))
            streams = value.get("streams", [])
            stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
            container = str(value.get("format", {}).get("format_name", ""))
            if stream is None or stream.get("codec_name") != self.codec or self.container not in container.split(","):
                raise ArtifactError("tts_audio_format_invalid")
            sample_rate, channels = int(stream.get("sample_rate", 0)), int(stream.get("channels", 0))
            if sample_rate != self.sample_rate or channels != 1:
                raise ArtifactError("tts_audio_format_invalid")
            if self.container == "wav" and len(streams) != 1:
                raise ArtifactError("tts_audio_format_invalid")
        except ArtifactError:
            raise
        except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            raise ArtifactError("tts_audio_corrupt") from exc

        with tempfile.TemporaryFile() as decoded:
            try:
                process = subprocess.Popen([self.ffmpeg, "-nostdin", "-v", "error", "-i", str(path),
                    "-map", "0:a:0", "-f", "s16le", "-acodec", "pcm_s16le", "-ar", str(self.sample_rate), "-ac", "1", "pipe:1"],
                    stdout=decoded, stderr=subprocess.DEVNULL)
                deadline = time.monotonic() + TTS_AUDIO_MAX_DECODE_SECONDS
                while process.poll() is None:
                    if cancelled and cancelled():
                        process.kill()
                        process.communicate()
                        raise ArtifactError("job_cancelled")
                    if time.monotonic() >= deadline:
                        process.kill()
                        process.communicate()
                        raise ArtifactError("tts_audio_decode_timeout")
                    time.sleep(0.05)
                process.communicate()
            except subprocess.TimeoutExpired as exc:
                process.kill()
                process.communicate()
                raise ArtifactError("tts_audio_decode_timeout") from exc
            except OSError as exc:
                raise ArtifactError("tts_media_tools_unavailable") from exc
            if process.returncode != 0:
                raise ArtifactError("tts_audio_decode_failed")
            decoded.seek(0)
            count = 0
            sum_squares = 0
            peak = 0
            while raw := decoded.read(128 * 1024):
                if cancelled and cancelled():
                    raise ArtifactError("job_cancelled")
                usable = len(raw) - (len(raw) % 2)
                for (sample,) in struct.iter_unpack("<h", raw[:usable]):
                    count += 1
                    sum_squares += sample * sample
                    peak = max(peak, abs(sample))
            rms = math.sqrt(sum_squares / count) if count else 0.0
        if count <= 0:
            raise ArtifactError("tts_audio_no_samples")
        # -60 dBFS speech-energy floor; this rejects encoded silence, not quiet speech.
        if peak < 32 or rms < 32:
            raise ArtifactError("tts_audio_silent")
        duration_us = count * 1_000_000 // sample_rate
        return {"container": self.container, "codec": self.codec, "sample_rate": sample_rate,
            "channels": channels, "sample_count": count, "duration_us": duration_us,
            "non_silent": True, "verification_version": self.version, **self.legacy_metadata}

    legacy_metadata = {
        "provider_version": "7.3.1", "adapter_version": "edge-tts-python-async-v1",
        "synthesis_version": "edge-tts-mp3-24k-mono-v1",
        "text_policy_version": "edge-incompatible-controls-to-space-v1",
    }


class VieNeuWavValidator(TTSAudioValidator):
    version = "ffmpeg-ffprobe-wav-s16le-48k-speech-v1"
    codec, container, sample_rate = "pcm_s16le", "wav", 48000
    legacy_metadata = {}


class TTSService:
    def __init__(self, database: Database, jobs: JobService, artifacts: ArtifactPublicationService,
                 revisions: TranslationRevisionService, runtime_factory=VieNeuRuntime, gpu_lock=None):
        self.database, self.jobs, self.artifacts, self.revisions = database, jobs, artifacts, revisions
        self.runtime_factory = runtime_factory
        self.validator = VieNeuWavValidator()
        legacy = TTSAudioValidator()
        self.artifacts.validators.update({
            "tts_audio": legacy, "tts_preview": legacy, "tts_run_manifest": TTSManifestValidator(),
            "vieneu_raw": self.validator, "vieneu_audio": self.validator, "vieneu_preview": self.validator,
        })
        self._probe_lock = threading.Lock()
        self.gpu_lock = gpu_lock or threading.Lock()
        self._probed = None
        self._probe_at = 0.0

    @staticmethod
    def validate_config(config: dict[str, Any]) -> dict[str, Any]:
        if set(config) - {"voice", "speed", "batch_size"}:
            raise TTSError("invalid_tts_config")
        voice = config.get("voice", DEFAULT_VOICE)
        speed = config.get("speed", 1.2)
        batch = config.get("batch_size", 16)
        if (not isinstance(voice, str) or not 1 <= len(voice) <= 128
                or type(speed) not in (int, float) or not 0.8 <= speed <= 1.5
                or abs(speed * 20 - round(speed * 20)) > 1e-8
                or type(batch) is not int or not 1 <= batch <= 16):
            raise TTSError("invalid_tts_config")
        return {"voice": voice, "speed": round(speed, 2), "batch_size": batch}

    def scratch_root(self):
        return self.artifacts._ensure_directory(PurePosixPath("staging/tts"))

    def engine_status(self, *, refresh=False):
        with self._probe_lock:
            if not refresh and self._probed is not None and time.monotonic() - self._probe_at < 60:
                return self._probed
            # Idle workers briefly take this lock to check for a queued Job.
            if not self.gpu_lock.acquire(timeout=0.75):
                return {"ready": False, "error_code": "tts_gpu_busy", "voices": [],
                        "cuda": None, "default_voice": DEFAULT_VOICE}
            try:
                with tempfile.TemporaryDirectory(dir=self.scratch_root()) as work:
                    runtime = self.runtime_factory(Path(work), lambda: False)
                    try:
                        self._probed = runtime.start("probe")
                    except TTSError as exc:
                        self._probed = {"ready": False, "error_code": exc.code, "voices": [],
                                        "cuda": False, "default_voice": DEFAULT_VOICE}
                    finally:
                        runtime.close()
            finally:
                self.gpu_lock.release()
            self._probe_at = time.monotonic()
            return self._probed

    def _engine_identity(self, voice):
        status = self.engine_status()
        if not status["ready"]:
            raise TTSError(status["error_code"])
        if not any(item["id"] == voice for item in status["voices"]):
            raise TTSError("tts_voice_unavailable")
        if not self.validator.ffmpeg or not self.validator.ffprobe:
            raise TTSError("tts_media_tools_unavailable")
        return status["identity"]

    def get_settings(self, project_id):
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT config_json FROM tts_project_settings WHERE project_id=?",
                                     (project_id,)).fetchone()
        return json.loads(row[0]) if row else self.validate_config({})

    def _tempo_identity(self, config):
        if config["speed"] == 1.0:
            return TTS_TEMPO_VERSION + ":passthrough"
        if not self.validator.ffmpeg:
            raise TTSError("tts_media_tools_unavailable")
        try:
            result = subprocess.run([self.validator.ffmpeg, "-version"], capture_output=True, timeout=10, check=True)
            version = result.stdout.decode("utf-8", errors="replace").splitlines()[0].split()
            if len(version) >= 3 and version[:2] == ["ffmpeg", "version"]:
                return f"{TTS_TEMPO_VERSION}:{version[2]}"
        except (OSError, subprocess.SubprocessError, IndexError):
            pass
        raise TTSError("tts_media_tools_unavailable")

    @staticmethod
    def _save_settings(connection, project_id, config):
        connection.execute("""INSERT INTO tts_project_settings(project_id,config_json) VALUES (?,?)
            ON CONFLICT(project_id) DO UPDATE SET config_json=excluded.config_json""",
            (project_id, _canonical(config)))

    def _snapshot(self, project_id: str, revision_id: str, config: dict[str, Any], identity: dict) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        processor = self._tempo_identity(config)
        with closing(self.database.connect()) as connection:
            revision = connection.execute("""SELECT r.project_id,r.run_id,r.status,r.fingerprint,tr.source_asset_id,tr.transcript_revision_id
                FROM translation_revisions r JOIN translation_runs tr ON tr.project_id=r.project_id AND tr.id=r.run_id
                WHERE r.id=?""", (revision_id,)).fetchone()
            if revision is None or revision["project_id"] != project_id or revision["status"] != "ACCEPTED":
                raise TTSError("accepted_translation_revision_required")
            state = self.revisions.editor_state(project_id, revision["run_id"])
            accepted = state["accepted"]
            if (not state["run_is_current"] or accepted is None or accepted["id"] != revision_id or
                    accepted["status"] != "ACCEPTED" or not accepted["is_active"]):
                raise TTSError("translation_revision_stale")
            asset = connection.execute("""SELECT m.id,m.sha256,m.file_size,m.status,ps.generation AS source_generation,
                    ps.media_asset_id AS selected_asset FROM media_assets m LEFT JOIN project_processing_sources ps
                    ON ps.project_id=m.project_id WHERE m.project_id=? AND m.id=?""",
                (project_id, revision["source_asset_id"])).fetchone()
            active = connection.execute("SELECT generation FROM project_active_translation_revisions WHERE project_id=? AND revision_id=?",
                (project_id, revision_id)).fetchone()
            if asset is None or asset["status"] != "READY" or asset["selected_asset"] != asset["id"] or active is None:
                raise TTSError("translation_revision_stale")
        units = accepted["units"]
        if not units:
            raise TTSError("translation_coverage_invalid")
        seen_unit, seen_logical, seen_revision = set(), set(), set()
        snapshot_units = []
        for index, unit in enumerate(units):
            unit_id, logical = unit.get("unit_id"), unit.get("logical_unit_key")
            source_ids, revision_ids = unit.get("source_segment_ids"), unit.get("revision_segment_ids")
            text, source_text = unit.get("final_text"), unit.get("source_text")
            start_us, end_us = unit.get("start_us"), unit.get("end_us")
            if (type(unit.get("position")) is not int or unit.get("position") != index or not isinstance(text, str) or not text.strip() or
                    not isinstance(source_text, str) or type(start_us) is not int or type(end_us) is not int or start_us < 0 or end_us <= start_us or
                    not isinstance(unit_id, str) or not unit_id or not isinstance(logical, str) or not logical or
                    not isinstance(source_ids, list) or not source_ids or any(not isinstance(item, str) or not item for item in source_ids) or
                    not isinstance(revision_ids, list) or not revision_ids or any(not isinstance(item, str) or not item for item in revision_ids) or
                    len(set(source_ids)) != len(source_ids) or len(set(revision_ids)) != len(revision_ids) or
                    unit_id in seen_unit or logical in seen_logical or seen_revision.intersection(revision_ids)):
                raise TTSError("translation_coverage_invalid")
            seen_unit.add(unit_id); seen_logical.add(logical); seen_revision.update(revision_ids)
            text_hash = _hash(text.encode("utf-8", errors="strict"))
            synthesis_fingerprint = _effective_fingerprint(_raw_fingerprint(text_hash, config, identity, logical), config, processor)
            snapshot_units.append({"unit_id": unit_id, "logical_unit_key": logical, "position": index,
                "source_segment_ids": source_ids, "revision_segment_ids": revision_ids,
                "source_text": source_text, "accepted_text": text, "text_sha256": text_hash,
                "start_us": start_us, "end_us": end_us,
                "source_window_duration_us": end_us - start_us,
                "synthesis_fingerprint": synthesis_fingerprint})
        snapshot = {"schema_version": 1, "kind": "vieneu_batch", "project_id": project_id,
            "source_asset_id": asset["id"], "source_sha256": asset["sha256"], "source_size": asset["file_size"],
            "source_generation": asset["source_generation"], "translation_run_id": revision["run_id"],
            "translation_revision_id": revision_id, "revision_fingerprint": revision["fingerprint"],
            "translation_revision_generation": active["generation"], "config": config, "tempo_processor": processor,
            "provider": "vieneu-local", "engine_identity": identity, "provider_version": SDK_VERSION,
            "adapter_version": TTS_ADAPTER_VERSION, "synthesis_version": TTS_SYNTHESIS_VERSION,
            "fingerprint_version": TTS_FINGERPRINT_VERSION,
            "unit_count": len(snapshot_units), "units_sha256": _hash(snapshot_units)}
        return snapshot, snapshot_units

    def create_batch(self, project_id: str, revision_id: str, config_raw: dict[str, Any],
                     idempotency_key: str) -> dict[str, Any]:
        try:
            project_id = str(uuid.UUID(project_id)); revision_id = str(uuid.UUID(revision_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise TTSError("invalid_tts_id") from exc
        config = self.validate_config(config_raw)
        identity = self._engine_identity(config["voice"])
        snapshot, units = self._snapshot(project_id, revision_id, config, identity)
        proposed_run_id = str(uuid.uuid4())
        now = utc_now()

        def create_rows(connection: sqlite3.Connection, job_id: str) -> None:
            active = connection.execute("""SELECT ap.generation FROM project_active_translation_revisions ap
                JOIN project_processing_sources ps ON ps.project_id=ap.project_id
                WHERE ap.project_id=? AND ap.revision_id=? AND ps.media_asset_id=? AND ps.generation=?""",
                (project_id, revision_id, snapshot["source_asset_id"], snapshot["source_generation"])).fetchone()
            if not active or active["generation"] != snapshot["translation_revision_generation"]:
                raise TTSError("translation_revision_stale")
            self._save_settings(connection, project_id, config)
            job = connection.execute("SELECT expected_input_generation,expected_pointer_generation FROM jobs WHERE id=?", (job_id,)).fetchone()
            connection.execute("""INSERT INTO tts_runs(id,project_id,source_asset_id,translation_run_id,translation_revision_id,
                producer_job_id,input_fingerprint,revision_fingerprint,config_json,provider_version,adapter_version,synthesis_version,
                expected_input_generation,expected_pointer_generation,status,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'QUEUED',?)""", (proposed_run_id,project_id,snapshot["source_asset_id"],
                snapshot["translation_run_id"],revision_id,job_id,_hash(snapshot),snapshot["revision_fingerprint"],
                _canonical(config),SDK_VERSION,TTS_ADAPTER_VERSION,TTS_SYNTHESIS_VERSION,
                job["expected_input_generation"],job["expected_pointer_generation"],now))
            for unit in units:
                connection.execute("""INSERT INTO tts_run_units(project_id,tts_run_id,unit_id,logical_unit_key,position,
                    source_segment_ids_json,revision_segment_ids_json,source_text,accepted_text,text_sha256,start_us,end_us,
                    source_window_duration_us,synthesis_fingerprint,status,artifact_id,cache_hit,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, ?,?,?)""", (project_id,proposed_run_id,unit["unit_id"],unit["logical_unit_key"],
                    unit["position"],_canonical(unit["source_segment_ids"]),_canonical(unit["revision_segment_ids"]),
                    unit["source_text"],unit["accepted_text"],unit["text_sha256"],unit["start_us"],unit["end_us"],
                    unit["source_window_duration_us"],unit["synthesis_fingerprint"],
                    "QUEUED",None,0,now))

        job = self.jobs.create_job(project_id,"vieneu_batch",snapshot,idempotency_key,
            activation_stage="tts",update_stage_input="tts",creation_hook=create_rows)
        # On idempotent replay JobService does not invoke creation_hook.
        with closing(self.database.connect()) as connection:
            persisted = connection.execute("SELECT id FROM tts_runs WHERE producer_job_id=? AND project_id=?",
                (job["id"], project_id)).fetchone()
        if persisted is None:
            raise TTSError("tts_run_persistence_failed")
        run_id = persisted["id"]
        return {"run_id":run_id,"job":job,"status":self.get_run(project_id,run_id)}

    def _find_cached_artifact(self, project_id, fingerprint, kind):
        with closing(self.database.connect()) as connection:
            candidates = connection.execute("""SELECT id FROM artifacts
                WHERE project_id=? AND content_fingerprint=? AND kind=? AND status='READY'
                ORDER BY published_at DESC LIMIT 4""", (project_id, fingerprint, kind)).fetchall()
        for candidate in candidates:
            try:
                return self.artifacts.verify_ready(candidate["id"], project_id)
            except ArtifactError:
                continue
        return None

    def _run_is_current(self, project_id: str, run_id: str, connection=None) -> bool:
        if connection is None:
            with closing(self.database.connect()) as current:
                return self._run_is_current(project_id, run_id, current)
        run = connection.execute("""SELECT r.translation_revision_id,r.source_asset_id,
            json_extract(j.input_snapshot,'$.translation_revision_generation') AS revision_generation,
            json_extract(j.input_snapshot,'$.source_generation') AS source_generation
            FROM tts_runs r JOIN jobs j ON j.id=r.producer_job_id WHERE r.project_id=? AND r.id=?""",
            (project_id,run_id)).fetchone()
        if run is None:
            return False
        row = connection.execute("""SELECT ar.status AS revision_status,ap.revision_id AS active_revision,
                ap.generation AS active_revision_generation,ps.generation AS active_source_generation,
                ps.media_asset_id AS selected_asset,m.status AS media_status,tr.status AS translation_status,
                tr.artifact_id AS translation_artifact,sp.active_artifact_id AS active_translation_artifact,
                tj.status AS translation_job_status,tj.input_fingerprint AS translation_job_fingerprint,
                sp.input_fingerprint AS active_translation_fingerprint
                FROM translation_revisions ar JOIN translation_runs tr ON tr.id=ar.run_id AND tr.project_id=ar.project_id
                JOIN jobs tj ON tj.id=tr.producer_job_id AND tj.project_id=tr.project_id
                LEFT JOIN project_active_translation_revisions ap ON ap.project_id=ar.project_id
                LEFT JOIN project_processing_sources ps ON ps.project_id=ar.project_id
                LEFT JOIN media_assets m ON m.project_id=ar.project_id AND m.id=?
                LEFT JOIN stage_pointers sp ON sp.project_id=ar.project_id AND sp.stage='translation'
                WHERE ar.project_id=? AND ar.id=?""",(run["source_asset_id"],project_id,run["translation_revision_id"])).fetchone()
        return bool(row and row["revision_status"]=="ACCEPTED" and row["active_revision"]==run["translation_revision_id"]
            and row["selected_asset"]==run["source_asset_id"] and row["media_status"]=="READY"
            and (run["revision_generation"] is None or run["revision_generation"] == row["active_revision_generation"])
            and (run["source_generation"] is None or run["source_generation"] == row["active_source_generation"])
            and row["translation_status"]=="READY" and row["translation_artifact"]==row["active_translation_artifact"]
            and row["translation_job_status"]=="READY" and row["translation_job_fingerprint"]==row["active_translation_fingerprint"])

    def get_run(self, project_id: str, run_id: str) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT * FROM tts_runs WHERE project_id=? AND id=?",(project_id,run_id)).fetchone()
            if row is None:
                raise JobNotFound
            units = connection.execute("""SELECT u.*,a.sha256,a.file_size,a.verification_metadata_json,a.status AS artifact_status,
                l.raw_artifact_id,l.speed AS effective_speed,r.verification_metadata_json AS raw_metadata_json
                FROM tts_run_units u LEFT JOIN artifacts a ON a.project_id=u.project_id AND a.id=u.artifact_id
                LEFT JOIN vieneu_audio_lineage l ON l.artifact_id=a.id
                LEFT JOIN artifacts r ON r.id=l.raw_artifact_id AND r.status='READY'
                WHERE u.tts_run_id=? ORDER BY u.position""",(run_id,)).fetchall()
            pointer = connection.execute("SELECT active_artifact_id,input_fingerprint FROM stage_pointers WHERE project_id=? AND stage='tts'",(project_id,)).fetchone()
            unit_values=[]
            ready=reused=running=queued=failed=review=cancelled=0
            for unit in units:
                value=dict(unit)
                value["source_segment_ids"]=json.loads(value.pop("source_segment_ids_json"))
                value["revision_segment_ids"]=json.loads(value.pop("revision_segment_ids_json"))
                value["artifact"] = None
                raw_metadata = json.loads(value.pop("raw_metadata_json") or "{}")
                value["raw_duration_us"] = raw_metadata.get("duration_us")
                if value.get("artifact_id") and value.get("artifact_status")=="READY":
                    meta=json.loads(value.pop("verification_metadata_json") or "{}")
                    value["artifact"]={"id":value["artifact_id"],"sha256":value["sha256"],"file_size":value["file_size"],**meta}
                else:
                    value.pop("verification_metadata_json",None)
                    if value["status"] == "READY":
                        value["status"], value["error_code"] = "FAILED", "tts_artifact_unavailable"
                value.pop("sha256",None); value.pop("file_size",None); value.pop("artifact_status",None)
                unit_values.append(value)
                ready += value["status"]=="READY"; reused += value["cache_hit"]==1
                running += value["status"]=="RUNNING"; queued += value["status"]=="QUEUED"
                failed += value["status"]=="FAILED"; review += value["status"]=="REVIEW_REQUIRED"
                cancelled += value["status"]=="CANCELLED"
            value=dict(row)
            value["config"]=json.loads(value.pop("config_json"))
            value["units"]=unit_values
            value["progress"]={"total_units":len(unit_values),"ready_units":ready,"reused_units":reused,
                "running_units":running,"queued_units":queued,"failed_units":failed,"review_required_units":review,
                "cancelled_units":cancelled}
            value["is_active"]=bool(value["adapter_version"].startswith("vieneu-") and pointer
                and pointer["active_artifact_id"] == value["manifest_artifact_id"] and pointer["input_fingerprint"] == value["input_fingerprint"]
                and value["status"]=="READY" and ready == len(unit_values) and self._run_is_current(project_id,run_id,connection))
            job_detail=self.jobs.get_job(value["producer_job_id"],project_id)
            value["job_status"]=job_detail["status"]
            value["job_error_code"]=job_detail["error_code"]
            value["retry_available"]=job_detail["retry_available"]
            value["retry_block_reason"]=job_detail["retry_block_reason"]
            value["job_progress"]=job_detail["progress"]
            value["retry_after_at"]=(job_detail["attempt"] or {}).get("retry_after_at")
            return value

    def latest_run(self, project_id: str) -> dict[str, Any] | None:
        with closing(self.database.connect()) as connection:
            row=connection.execute("SELECT id FROM tts_runs WHERE project_id=? AND manifest_artifact_id=(SELECT active_artifact_id FROM stage_pointers WHERE project_id=? AND stage='tts')",(project_id,project_id)).fetchone()
        run = self.get_run(project_id,row["id"]) if row else None
        return run if run and run["is_active"] else None

    def current_activity_run(self,project_id:str)->dict[str,Any]|None:
        with closing(self.database.connect()) as connection:
            row=connection.execute("""SELECT r.id FROM tts_runs r JOIN jobs j ON j.id=r.producer_job_id
                WHERE r.project_id=? ORDER BY CASE WHEN j.status IN ('QUEUED','RUNNING','CANCEL_REQUESTED') THEN 0 ELSE 1 END,
                  j.updated_at DESC,r.created_at DESC LIMIT 1""",(project_id,)).fetchone()
        return self.get_run(project_id,row["id"]) if row else None

    def history(self, project_id):
        with closing(self.database.connect()) as connection:
            rows = connection.execute("""SELECT id,translation_revision_id,adapter_version,status,created_at
                FROM tts_runs WHERE project_id=? ORDER BY created_at DESC,id DESC""", (project_id,)).fetchall()
        return [dict(row) for row in rows]

    def active_preview(self, project_id:str)->dict[str,Any]|None:
        with closing(self.database.connect()) as connection:
            row=connection.execute("SELECT id,status,input_snapshot FROM jobs WHERE project_id=? AND kind='vieneu_preview' AND status IN ('QUEUED','RUNNING','CANCEL_REQUESTED') ORDER BY created_at DESC LIMIT 1",(project_id,)).fetchone()
        if not row:return None
        snapshot=json.loads(row["input_snapshot"])
        detail=self.jobs.get_job(row["id"],project_id)
        return {"job_id":row["id"],"status":row["status"],"config":snapshot.get("config",{}),"job":detail}

    def reconcile_cancelled_job(self, job_id: str) -> None:
        """Close queued TTS units when the shared Job API cancels before claim."""
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT r.id,j.status FROM tts_runs r JOIN jobs j ON j.id=r.producer_job_id WHERE j.id=?", (job_id,)).fetchone()
            if row is None or row["status"] != "CANCELLED":
                return
            connection.execute("UPDATE tts_run_units SET status='CANCELLED',updated_at=? WHERE tts_run_id=? AND status='QUEUED'", (utc_now(), row["id"]))
            connection.execute("UPDATE tts_runs SET status='CANCELLED',completed_at=COALESCE(completed_at,?) WHERE id=?", (utc_now(), row["id"]))

    def audio_artifact(self, project_id: str, run_id: str, unit_id: str) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            row=connection.execute("""SELECT u.status,u.artifact_id FROM tts_run_units u JOIN tts_runs r ON r.id=u.tts_run_id
                WHERE r.project_id=? AND r.id=? AND u.unit_id=?""",(project_id,run_id,unit_id)).fetchone()
        if row is None or row["status"]!="READY" or not row["artifact_id"]:
            raise TTSError("tts_audio_not_ready")
        return self.artifacts.verify_ready(row["artifact_id"],project_id)

    def open_audio(self, project_id: str, artifact_id: str):
        artifact=self.artifacts.get_artifact(artifact_id,project_id)
        if artifact["kind"] not in {"tts_audio","tts_preview","vieneu_audio","vieneu_preview"} or artifact["status"]!="READY":
            raise TTSError("tts_audio_not_ready")
        with closing(self.database.connect()) as connection:
            linked=connection.execute("""SELECT 1 FROM tts_run_units WHERE project_id=? AND artifact_id=? AND status='READY'
                UNION ALL SELECT 1 FROM tts_preview_cache WHERE project_id=? AND artifact_id=? LIMIT 1""",
                (project_id,artifact_id,project_id,artifact_id)).fetchone()
        if linked is None:
            raise TTSError("tts_audio_not_ready")
        artifact=self.artifacts.verify_ready(artifact_id,project_id)
        path=self.artifacts._path(artifact["managed_relative_path"])
        info=path.lstat()
        if not path.is_file() or path.is_symlink() or info.st_size!=artifact["file_size"]:
            raise TTSError("tts_audio_not_ready")
        handle=path.open("rb")
        opened=os.fstat(handle.fileno())
        if (opened.st_dev,opened.st_ino,opened.st_size)!=(info.st_dev,info.st_ino,info.st_size):
            handle.close()
            raise TTSError("tts_audio_not_ready")
        return handle,artifact["file_size"],artifact["sha256"], ("audio/wav" if artifact["kind"].startswith("vieneu_") else "audio/mpeg")

    def preview_result(self, project_id: str, job_id: str) -> dict[str, Any]:
        job=self.jobs.get_job(job_id,project_id)
        if job["kind"] not in {"vieneu_preview", "edge_tts_preview"}:
            raise JobNotFound
        artifact=None
        if job["status"]=="READY":
            with closing(self.database.connect()) as connection:
                row=connection.execute("SELECT id FROM artifacts WHERE producer_job_id=? AND project_id=? AND kind IN ('tts_preview','vieneu_preview') AND status='READY'",(job_id,project_id)).fetchone()
            if row:
                try: artifact=self.artifacts.verify_ready(row["id"],project_id)
                except ArtifactError: artifact=None
        return {"job":job,"artifact_id":artifact["id"] if artifact else None}

    def create_preview(self, project_id: str, text: str, config_raw: dict[str, Any],
                       idempotency_key: str) -> dict[str, Any]:
        if not isinstance(text,str) or not text.strip() or len(text)>TTS_MAX_PREVIEW_TEXT:
            raise TTSError("invalid_tts_preview_text")
        config=self.validate_config(config_raw)
        identity = self._engine_identity(config["voice"])
        text_hash = _hash(text.encode("utf-8"))
        processor = self._tempo_identity(config)
        preview_fp = _effective_fingerprint(_raw_fingerprint(text_hash, config, identity), config, processor)
        # The original preview cache has a global primary key. Scope the key to this Project.
        cache_key = _hash({"project_id": project_id, "effective": preview_fp})
        with closing(self.database.connect()) as connection:
            cached = connection.execute("SELECT artifact_id FROM tts_preview_cache WHERE project_id=? AND fingerprint=?",
                                        (project_id, cache_key)).fetchone()
        if cached:
            try:
                artifact = self.artifacts.verify_ready(cached["artifact_id"], project_id)
                with closing(self.database.connect()) as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    active = connection.execute("""SELECT 1 FROM jobs WHERE project_id=?
                        AND kind IN ('vieneu_batch','vieneu_preview')
                        AND status IN ('QUEUED','RUNNING','CANCEL_REQUESTED')""", (project_id,)).fetchone()
                    if active:
                        raise JobConflict("tts_job_already_active")
                    self._save_settings(connection, project_id, config)
                    connection.commit()
                return {"cached": True, "artifact_id": artifact["id"], "status": "READY"}
            except ArtifactError:
                pass
        snapshot = {"schema_version": 1, "kind": "vieneu_preview", "project_id": project_id,
            "text": text, "text_sha256": text_hash, "config": config, "engine_identity": identity, "tempo_processor": processor,
            "preview_fingerprint": preview_fp, "cache_key": cache_key}
        job = self.jobs.create_job(project_id, "vieneu_preview", snapshot, idempotency_key,
            creation_hook=lambda connection, _: self._save_settings(connection, project_id, config))
        return {"cached": False, "job": job, "status": job["status"]}


class TTSManifestValidator:
    version="tts-run-manifest-v1"
    def validate(self,path:Path)->dict[str,Any]:
        try:
            value=json.loads(path.read_text(encoding="utf-8"))
            if (value.get("schema_version")!=1 or not isinstance(value.get("tts_run_id"),str)
                    or not isinstance(value.get("units"),list) or len(value["units"])>10000):
                raise ValueError
            ids=[item.get("unit_id") for item in value["units"]]
            if any(not isinstance(item,str) for item in ids) or len(ids)!=len(set(ids)):
                raise ValueError
            return {"artifact_type":"tts_run_manifest","schema_version":1,
                "tts_run_id":value["tts_run_id"],"unit_count":len(ids),"manifest_fingerprint":value["input_fingerprint"]}
        except (OSError,ValueError,TypeError,AttributeError,json.JSONDecodeError) as exc:
            raise ArtifactError("tts_manifest_invalid") from exc




class TTSWorker:
    def __init__(self, service: TTSService, gpu_lock=None, gpu_blocked=lambda: False):
        self.service = service
        self.database, self.jobs, self.artifacts = service.database, service.jobs, service.artifacts
        self.gpu_lock = gpu_lock or service.gpu_lock
        self.gpu_blocked = gpu_blocked
        self.stop_event = threading.Event()
        self.thread = None
        self.active_lock = threading.Lock()
        self.active_job_id = None

    def start(self):
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._loop, name="autodub-vieneu", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        with self.active_lock:
            job_id = self.active_job_id
        if job_id:
            try:
                self.jobs.request_cancel(job_id, f"tts-shutdown-{uuid.uuid4().hex}")
            except JobConflict:
                pass
        if self.thread:
            self.thread.join(timeout=35)

    def _loop(self):
        while not self.stop_event.is_set():
            try:
                worked = self.run_once()
            except (sqlite3.Error, JobConflict):
                worked = False
            if not worked:
                self.stop_event.wait(0.25)

    def _cancelled(self, job_id):
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self.stop_event.is_set() or not row or row["status"] != "RUNNING"

    def run_once(self):
        if not self.gpu_lock.acquire(blocking=False):
            return False
        try:
            if self.stop_event.is_set():
                return False
            job = self.jobs.claim_next_job("vieneu_batch") or self.jobs.claim_next_job("vieneu_preview")
            if not job:
                return False
            with self.active_lock:
                self.active_job_id = job["id"]
            try:
                self._process(job)
            finally:
                with self.active_lock:
                    self.active_job_id = None
            return True
        finally:
            self.gpu_lock.release()

    def _process(self, job):
        job_id, attempt_id = job["id"], job["attempt"]["id"]
        run_id = None
        metrics = {}
        cancelled = lambda: self._cancelled(job_id)
        try:
            with closing(self.database.connect()) as connection:
                snapshot = json.loads(connection.execute("SELECT input_snapshot FROM jobs WHERE id=?", (job_id,)).fetchone()[0])
                run = connection.execute("SELECT id FROM tts_runs WHERE producer_job_id=?", (job_id,)).fetchone()
            if run:
                run_id = run["id"]
            if job["kind"] == "vieneu_batch" and not run_id:
                raise TTSError("tts_run_or_attempt_missing")
            if _hash(snapshot) != job["input_fingerprint"]:
                raise TTSError("tts_unit_mapping_invalid")
            if self.service._tempo_identity(snapshot["config"]) != snapshot["tempo_processor"]:
                raise TTSError("tts_tempo_processor_changed")
            with tempfile.TemporaryDirectory(dir=self.service.scratch_root()) as work:
                runtime = self.service.runtime_factory(Path(work), cancelled)
                try:
                    if run_id:
                        self._batch(job, run_id, snapshot, runtime)
                    else:
                        artifact = self._preview(job, snapshot, runtime)
                finally:
                    metrics = {"inference_calls": runtime.inference_calls, "peak_torch_bytes": runtime.peak_torch_bytes}
                    runtime.close()
            self._check_live(job, run_id)
            if run_id:
                artifact = self._publish_manifest(job, run_id, snapshot)
            else:
                self.jobs.update_attempt_progress(job_id, attempt_id, {"phase": "verifying_preview", **metrics})
            self._complete(job, run_id, artifact)
        except (ArtifactError, TTSError, JobConflict) as exc:
            self._fail(job, run_id, exc.code, metrics)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, JobInputError):
            self._fail(job, run_id, "tts_worker_failed", metrics)

    def _check_live(self, job, run_id=None):
        if self._cancelled(job["id"]):
            raise TTSError("job_cancelled")
        if run_id and not self.service._run_is_current(job["project_id"], run_id):
            raise TTSError("translation_revision_stale")

    def _ensure_engine(self, runtime, snapshot):
        if self.gpu_blocked():
            raise TTSError("tts_translation_gpu_cleanup_blocked")
        if not getattr(runtime, "engine_started", False):
            status = runtime.start("infer")
            if status.get("identity") != snapshot["engine_identity"]:
                raise TTSError("tts_engine_identity_changed")
            runtime.engine_started = True

    def _batch(self, job, run_id, snapshot, runtime):
        with closing(self.database.connect()) as connection:
            rows = connection.execute("SELECT * FROM tts_run_units WHERE tts_run_id=? ORDER BY position", (run_id,)).fetchall()
        values = []
        for row in rows:
            value = {key: row[key] for key in (
                "unit_id", "logical_unit_key", "position", "source_text", "accepted_text", "text_sha256",
                "start_us", "end_us", "source_window_duration_us", "synthesis_fingerprint")}
            for key in ("source_segment_ids", "revision_segment_ids"):
                value[key] = json.loads(row[key + "_json"])
            values.append(value)
        if len(values) != snapshot["unit_count"] or _hash(values) != snapshot["units_sha256"]:
            raise TTSError("tts_unit_mapping_invalid")
        self._check_live(job, run_id)
        with closing(self.database.connect()) as connection:
            connection.execute("UPDATE tts_runs SET status='RUNNING' WHERE id=?", (run_id,))
        self._progress(job, run_id, runtime)
        config = snapshot["config"]
        missing = []
        for unit in rows:
            self._check_live(job, run_id)
            artifact = self.service._find_cached_artifact(job["project_id"], unit["synthesis_fingerprint"], "vieneu_audio")
            if artifact:
                if unit["status"] != "READY" or artifact["id"] != unit["artifact_id"]:
                    self._link_cached(job, run_id, unit["unit_id"], artifact["id"])
            else:
                if unit["status"] == "READY":
                    self._fail_unit(run_id, unit["unit_id"], "tts_artifact_unavailable")
                raw_fp = _raw_fingerprint(unit["text_sha256"], config, snapshot["engine_identity"], unit["logical_unit_key"])
                raw = self.service._find_cached_artifact(job["project_id"], raw_fp, "vieneu_raw")
                if raw:
                    try:
                        self._publish_unit(job, snapshot, runtime.scratch, raw, run_id, unit)
                    except (TTSError, ArtifactError) as exc:
                        if exc.code in {"job_cancelled", "translation_revision_stale"}:
                            raise
                        self._fail_unit(run_id, unit["unit_id"], exc.code)
                else:
                    missing.append((unit, raw_fp))
            if artifact or raw:
                self._progress(job, run_id, runtime)

        if not missing:
            return
        self._ensure_engine(runtime, snapshot)
        size = config["batch_size"]
        offset = 0
        while offset < len(missing):
            self._check_live(job, run_id)
            group = missing[offset:offset + size]
            with closing(self.database.connect()) as connection:
                connection.executemany("""UPDATE tts_run_units SET status='RUNNING',
                    attempt_count=attempt_count+1,updated_at=? WHERE tts_run_id=? AND unit_id=?""",
                    [(utc_now(), run_id, unit["unit_id"]) for unit, _ in group])
            try:
                outputs = runtime.synthesize([unit["accepted_text"] for unit, _ in group], config["voice"], size)
            except TTSError as exc:
                if exc.code == "tts_cuda_oom" and size > 1:
                    size = max(1, size // 2)
                    continue
                if exc.code in {"tts_inference_failed", "tts_cuda_oom"}:
                    outputs = [exc] * len(group)
                else:
                    raise
            for (unit, raw_fp), output in zip(group, outputs, strict=True):
                self._check_live(job, run_id)
                try:
                    if isinstance(output, TTSError):
                        raise output
                    raw = self._publish_audio(job, output, "vieneu_raw", raw_fp, self._guard(job, run_id))
                    self._publish_unit(job, snapshot, runtime.scratch, raw, run_id, unit)
                except (ArtifactError, TTSError) as exc:
                    if exc.code in {"job_cancelled", "translation_revision_stale"}:
                        raise
                    self._fail_unit(run_id, unit["unit_id"], exc.code)
                finally:
                    if isinstance(output, Path):
                        output.unlink(missing_ok=True)
                self._progress(job, run_id, runtime)
            offset += len(group)

    def _guard(self, job, run_id=None, action=None):
        def guard(connection, artifact_id):
            if not connection.execute("SELECT 1 FROM jobs WHERE id=? AND status='RUNNING'", (job["id"],)).fetchone():
                raise ArtifactError("job_cancelled")
            if run_id and not self.service._run_is_current(job["project_id"], run_id, connection):
                raise ArtifactError("translation_revision_stale")
            if action:
                action(connection, artifact_id)
        return guard

    @staticmethod
    def _set_ready(connection, run_id, unit_id, artifact_id, cached):
        connection.execute("""UPDATE tts_run_units SET status='READY',artifact_id=?,cache_hit=?,
            error_code=NULL,retryable=0,updated_at=? WHERE tts_run_id=? AND unit_id=?""",
            (artifact_id, int(cached), utc_now(), run_id, unit_id))

    def _link_cached(self, job, run_id, unit_id, artifact_id):
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._guard(job, run_id, lambda c, a: self._set_ready(c, run_id, unit_id, a, True))(connection, artifact_id)
            connection.commit()

    def _fail_unit(self, run_id, unit_id, code):
        with closing(self.database.connect()) as connection:
            connection.execute("""UPDATE tts_run_units SET status='FAILED',retryable=1,
                error_code=?,updated_at=? WHERE tts_run_id=? AND unit_id=?""",
                (code, utc_now(), run_id, unit_id))

    def _progress(self, job, run_id, runtime):
        with closing(self.database.connect()) as connection:
            counts = connection.execute("""SELECT count(*) total,sum(status='READY') ready,
                sum(status='FAILED') failed FROM tts_run_units WHERE tts_run_id=?""", (run_id,)).fetchone()
        self.jobs.update_attempt_progress(job["id"], job["attempt"]["id"], {
            "phase": "synthesizing_units", "completed_units": counts["ready"], "total_units": counts["total"],
            "failed_units": counts["failed"], "fraction": counts["ready"] / counts["total"],
            "inference_calls": runtime.inference_calls, "peak_torch_bytes": runtime.peak_torch_bytes,
        })

    def _publish_audio(self, job, path, kind, fingerprint, hook):
        with path.open("rb") as audio:
            return self.artifacts.publish(project_id=job["project_id"], job_id=job["id"], attempt_id=job["attempt"]["id"],
                kind=kind, input_fingerprint=job["input_fingerprint"], content_fingerprint=fingerprint,
                fingerprint_version=TTS_FINGERPRINT_VERSION, source=audio, ready_hook=hook,
                validator_cancelled=lambda: self._cancelled(job["id"]))

    def _tempo(self, job, raw, speed, target):
        path = self.artifacts._path(raw["managed_relative_path"])
        if speed == 1.0:
            return path
        executable = self.service.validator.ffmpeg
        if not executable:
            raise TTSError("tts_media_tools_unavailable")
        with subprocess.Popen([executable, "-nostdin", "-v", "error", "-i", str(path),
            "-af", f"atempo={speed:.2f}", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "1", str(target)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            until = time.monotonic() + 300
            while process.poll() is None:
                if self._cancelled(job["id"]) or time.monotonic() > until:
                    process.kill()
                    raise TTSError("job_cancelled" if self._cancelled(job["id"]) else "tts_tempo_timeout")
                time.sleep(0.05)
            if process.returncode:
                raise TTSError("tts_tempo_failed")
        return target

    def _effective(self, job, snapshot, scratch, raw, kind, fingerprint, run_id, action):
        speed = snapshot["config"]["speed"]
        target = scratch / f"tempo-{uuid.uuid4().hex}.wav"

        def link(connection, artifact_id):
            connection.execute("""INSERT INTO vieneu_audio_lineage
                (artifact_id,project_id,raw_artifact_id,speed,processor_version) VALUES(?,?,?,?,?)""",
                (artifact_id, job["project_id"], raw["id"], speed, snapshot["tempo_processor"]))
            action(connection, artifact_id)

        try:
            path = self._tempo(job, raw, speed, target)
            return self._publish_audio(job, path, kind, fingerprint, self._guard(job, run_id, link))
        finally:
            target.unlink(missing_ok=True)

    def _publish_unit(self, job, snapshot, scratch, raw, run_id, unit):
        self._effective(job, snapshot, scratch, raw, "vieneu_audio", unit["synthesis_fingerprint"], run_id,
            lambda c, a: self._set_ready(c, run_id, unit["unit_id"], a, False))

    def _preview(self, job, snapshot, runtime):
        config = snapshot["config"]
        raw_fp = _raw_fingerprint(snapshot["text_sha256"], config, snapshot["engine_identity"])
        raw = self.service._find_cached_artifact(job["project_id"], raw_fp, "vieneu_raw")
        if not raw:
            self._ensure_engine(runtime, snapshot)
            output, = runtime.synthesize([snapshot["text"]], config["voice"], config["batch_size"])
            if isinstance(output, TTSError):
                raise output
            raw = self._publish_audio(job, output, "vieneu_raw", raw_fp, self._guard(job))

        def link(connection, artifact_id):
            connection.execute("""INSERT INTO tts_preview_cache
                (fingerprint,project_id,artifact_id,text_sha256,created_at,last_used_at) VALUES(?,?,?,?,?,?)
                ON CONFLICT(fingerprint) DO UPDATE SET artifact_id=excluded.artifact_id,last_used_at=excluded.last_used_at""",
                (snapshot["cache_key"], job["project_id"], artifact_id, snapshot["text_sha256"], utc_now(), utc_now()))

        return self._effective(job, snapshot, runtime.scratch, raw, "vieneu_preview",
                               snapshot["preview_fingerprint"], None, link)

    def _publish_manifest(self, job, run_id, snapshot):
        with closing(self.database.connect()) as connection:
            rows = connection.execute("""SELECT u.unit_id,u.position,u.logical_unit_key,u.status,u.synthesis_fingerprint,
                u.artifact_id,a.content_fingerprint,a.verification_metadata_json,l.raw_artifact_id
                FROM tts_run_units u LEFT JOIN artifacts a ON a.id=u.artifact_id AND a.status='READY'
                LEFT JOIN vieneu_audio_lineage l ON l.artifact_id=a.id WHERE u.tts_run_id=? ORDER BY u.position""", (run_id,)).fetchall()
        if len(rows) != snapshot["unit_count"] or any(row["status"] != "READY" or
            row["synthesis_fingerprint"] != row["content_fingerprint"] or not row["raw_artifact_id"] for row in rows):
            raise TTSError("tts_units_incomplete")
        units = []
        for row in rows:
            metadata = json.loads(row["verification_metadata_json"])
            units.append({key: row[key] for key in ("unit_id", "position", "logical_unit_key",
                "artifact_id", "raw_artifact_id", "synthesis_fingerprint")} | {
                "duration_us": metadata["duration_us"], "sample_count": metadata["sample_count"],
                "sample_rate": metadata["sample_rate"]})
        manifest = {"schema_version": 1, "tts_run_id": run_id, "input_fingerprint": job["input_fingerprint"],
                    "engine_identity": snapshot["engine_identity"], "config": snapshot["config"], "units": units}
        return self.artifacts.publish(project_id=job["project_id"], job_id=job["id"], attempt_id=job["attempt"]["id"],
            kind="tts_run_manifest", input_fingerprint=job["input_fingerprint"],
            fingerprint_version=TTS_FINGERPRINT_VERSION, source=_canonical(manifest).encode("utf-8"),
            ready_hook=self._guard(job, run_id))

    def _complete(self, job, run_id, artifact):
        job_id, attempt_id = job["id"], job["attempt"]["id"]
        evidence = self.artifacts.completion_evidence(job_id, attempt_id, [artifact["id"]])

        def finish(connection):
            if not run_id:
                return
            status = connection.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
            pointer = connection.execute("SELECT active_artifact_id FROM stage_pointers WHERE project_id=? AND stage='tts'",
                                         (job["project_id"],)).fetchone()
            run_status = "STALE"
            if status == "CANCELLED":
                run_status = "CANCELLED"
            elif pointer and pointer[0] == artifact["id"]:
                run_status = "READY"
            connection.execute("UPDATE tts_runs SET status=?,manifest_artifact_id=?,completed_at=? WHERE id=?",
                               (run_status, artifact["id"], utc_now(), run_id))

        self.jobs.complete_attempt(job_id, attempt_id, evidence, completion_hook=finish,
            activation_guard=lambda connection: self.service._run_is_current(job["project_id"], run_id, connection))

    def _fail(self, job, run_id, code, metrics):
        job_id = job["id"]
        if self.stop_event.is_set() and self.jobs.get_job(job_id)["status"] == "RUNNING":
            self.jobs.request_cancel(job_id, f"tts-shutdown-{uuid.uuid4().hex}")
        retryable = code not in {"job_cancelled", "translation_revision_stale", "tts_unit_mapping_invalid",
                                 "tts_engine_identity_changed", "tts_tempo_processor_changed"}

        def finish(connection):
            attempt_id = job["attempt"]["id"]
            progress = connection.execute("SELECT progress_json FROM job_attempts WHERE id=?",
                                          (attempt_id,)).fetchone()[0]
            connection.execute("UPDATE job_attempts SET progress_json=? WHERE id=?",
                               (_canonical({**json.loads(progress or "{}"), **metrics}), attempt_id))
            if not run_id:
                return
            cancelled = connection.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()[0] == "CANCELLED"
            unit_status = "CANCELLED" if cancelled else "STALE" if code == "translation_revision_stale" else "FAILED"
            stamp = utc_now()
            connection.execute("""UPDATE tts_run_units SET status=?,retryable=?,error_code=?,updated_at=?
                WHERE tts_run_id=? AND status IN ('RUNNING','QUEUED')""",
                (unit_status, int(retryable and not cancelled), "job_cancelled" if cancelled else code, stamp, run_id))
            has_ready = connection.execute("SELECT 1 FROM tts_run_units WHERE tts_run_id=? AND status='READY'", (run_id,)).fetchone()
            status = "PARTIAL" if unit_status == "FAILED" and has_ready else unit_status
            connection.execute("UPDATE tts_runs SET status=?,completed_at=? WHERE id=?", (status, stamp, run_id))

        self.jobs.fail_attempt(job_id, job["attempt"]["id"], code, retryable=retryable, completion_hook=finish)

