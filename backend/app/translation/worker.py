"""Single-job Local Translation worker with durable cursor and batch commits."""
import json
import threading
import time
import uuid
from contextlib import closing

from app.artifacts import ArtifactError
from app.database import utc_now
from app.jobs import JobConflict
from .artifacts import manifest_for
from .batch import POLICY_V2, next_batch, next_fallback_limit
from .client import LocalClient, LocalClientError
from .prompt import build_prompt
from .repository import LocalTranslationRepository
from .runtime import RuntimeManager, RuntimeErrorCode
from .validation import parse_labeled_response

class LocalTranslationService:
    def __init__(self, database, jobs, artifacts, runtime_factory=RuntimeManager, client_factory=LocalClient, gpu_lock=None):
        self.database, self.jobs, self.artifacts = database, jobs, artifacts
        self.runtime_factory, self.client_factory = runtime_factory, client_factory
        self.repository = LocalTranslationRepository(database)
        self.active_lock = threading.Lock()
        self.active_job_id = None
        self.runtime = None
        self.client = None
        self.cleanup_blocked = False
        self.gpu_lock = gpu_lock or threading.Lock()

    def _cancelled(self, job_id):
        with closing(self.database.connect()) as c:
            row=c.execute("SELECT status FROM jobs WHERE id=?",(job_id,)).fetchone()
        return row is None or row[0] != "RUNNING"

    def _update_progress(self, job, attempt, completed, total, *, batch_limit=None, fallback_reason=None, phase="translating"):
        progress={"phase":phase,"completed_units":completed,"total_units":total,
            "fraction":completed/total if total else 1.0}
        if batch_limit is not None: progress["batch_limit"]=batch_limit
        if fallback_reason: progress["fallback_reason"]=fallback_reason
        self.jobs.update_attempt_progress(job["id"],attempt["id"],progress)

    def _finish_run(self, run_id, status, code=None):
        with closing(self.database.connect()) as c:
            c.execute("UPDATE translation_runs SET status=?,error_code=?,completed_at=? WHERE id=? AND status NOT IN ('READY','STALE')",(status,code,utc_now(),run_id))

    def _close_resources(self):
        failed=False
        if self.client:
            try:
                self.client.close()
                self.client=None
            except Exception:
                failed=True
        if self.runtime:
            try:
                self.runtime.close()
                self.runtime=None
            except Exception:
                failed=True
        if failed:
            self.cleanup_blocked=True
            raise RuntimeErrorCode("local_runtime_cleanup_failed")

    def _publish(self, job, attempt, run):
        with closing(self.database.connect()) as c:
            rows=c.execute("SELECT * FROM translation_units WHERE run_id=? ORDER BY position",(run["id"],)).fetchall()
            state=c.execute("SELECT next_position FROM local_translation_state WHERE run_id=?",(run["id"],)).fetchone()
            snapshot=json.loads(c.execute("SELECT input_snapshot FROM jobs WHERE id=?",(job["id"],)).fetchone()[0])
        if state is None or state[0] != len(rows) or any(r["status"]!="READY" or not r["final_text"] for r in rows):
            raise RuntimeError("local_translation_coverage_invalid")
        units=[]
        for r in rows:
            u=dict(r); u["revision_segment_ids"]=json.loads(u.pop("revision_segment_ids_json")); u["source_segment_ids"]=json.loads(u.pop("source_segment_ids_json")); units.append(u)
        artifact_value=manifest_for(run,units,snapshot)
        raw=json.dumps(artifact_value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode("utf-8")
        artifact=self.artifacts.publish(project_id=job["project_id"],job_id=job["id"],attempt_id=attempt["id"],kind="translation_json",
            input_fingerprint=job["input_fingerprint"],fingerprint_version=1,source=raw)
        evidence=self.artifacts.completion_evidence(job["id"],attempt["id"],[artifact["id"]])
        def finish(connection):
            job_status = connection.execute("SELECT status FROM jobs WHERE id=?", (job["id"],)).fetchone()[0]
            pointer = connection.execute("""SELECT active_artifact_id FROM stage_pointers
                WHERE project_id=? AND stage='translation'""", (job["project_id"],)).fetchone()
            if job_status == "CANCELLED":
                status, error = "CANCELLED", "job_cancelled"
            elif pointer and pointer[0] == artifact["id"]:
                status, error = "READY", None
            else:
                status, error = "STALE", "translation_input_stale"
            connection.execute("""UPDATE translation_runs SET artifact_id=?,status=?,completed_at=?,error_code=?
                WHERE id=? AND status='RUNNING'""", (artifact["id"], status, utc_now(), error, run["id"]))
        # Completion hook runs in the same transaction as stage CAS and Job success.
        result=self.jobs.complete_attempt(job["id"],attempt["id"],evidence,completion_hook=finish)
        return result["status"]

    def run_once(self):
        if not self.gpu_lock.acquire(blocking=False):
            return False
        try:
            return self._run_once()
        finally:
            self.gpu_lock.release()

    def _run_once(self):
        if self.cleanup_blocked:
            return False
        job=self.jobs.claim_next_job("local_translation")
        if job is None: return False
        with closing(self.database.connect()) as c:
            row=c.execute("SELECT * FROM translation_runs WHERE producer_job_id=?",(job["id"],)).fetchone()
            snapshot=json.loads(c.execute("SELECT input_snapshot FROM jobs WHERE id=?",(job["id"],)).fetchone()[0])
        if row is None:
            self._fail(job,"local_translation_run_missing"); return True
        run=dict(row)
        attempt=job["attempt"]
        with self.active_lock: self.active_job_id=job["id"]
        try:
            self.jobs.update_attempt_progress(job["id"],attempt["id"],{"phase":"starting_local_ai"})
            with closing(self.database.connect()) as c:
                c.execute("UPDATE translation_runs SET status='RUNNING' WHERE id=? AND provider='local' AND status IN ('QUEUED','FAILED')",(run["id"],))
            self.runtime=self.runtime_factory()
            base=self.runtime.start(expected_model_sha256=snapshot["model_sha256"],expected_runtime_identity=snapshot["runtime_identity"])
            self.client=self.client_factory(base,self.runtime.api_key)
            self.jobs.update_attempt_progress(job["id"],attempt["id"],{"phase":"checking_input_budget"})
            with closing(self.database.connect()) as c:
                units=[dict(r) for r in c.execute("SELECT * FROM translation_units WHERE run_id=? ORDER BY position",(run["id"],)).fetchall()]
                state=c.execute("SELECT next_position FROM local_translation_state WHERE run_id=?",(run["id"],)).fetchone()
            cursor=state["next_position"] if state else -1
            if (cursor < 0 or sum(u["status"]=="READY" for u in units)!=cursor
                    or any((u["status"]=="READY") != (u["position"]<cursor) for u in units)):
                raise RuntimeError("local_recovery_state_invalid")
            fallback_notice=None
            while True:
                if self._cancelled(job["id"]):
                    self._finish_run(run["id"],"CANCELLED","job_cancelled"); return self._cancel(job,attempt)
                with closing(self.database.connect()) as c:
                    state=dict(c.execute("SELECT * FROM local_translation_state WHERE run_id=?",(run["id"],)).fetchone())
                cursor,limit=state["next_position"],state["batch_limit"]
                if cursor>=len(units): break
                batch=next_batch(units,cursor,limit); prompt=build_prompt(batch)
                legacy = snapshot.get("batch_policy", {}).get("version") != POLICY_V2
                self._update_progress(job,attempt,cursor,len(units),batch_limit=limit,fallback_reason=fallback_notice,phase="checking_input_budget")
                request=self.repository.begin_request(run["id"],attempt["id"],cursor,len(batch),limit); start=time.monotonic()
                input_tokens=output_tokens=budget=http_status=finish=None
                expected_lines,actual_lines,diagnostic_reason=None,None,None
                try:
                    input_tokens=self.client.input_tokens(prompt,lambda:self._cancelled(job["id"]))
                    budget=max(0,4096-input_tokens-32)
                    if input_tokens > 4096:
                        raise LocalClientError("local_context_limit",phase="tokenization",fallback_eligible=True,diagnostic_reason="tokenized_input_exceeds_context")
                    if budget <= 0 or input_tokens + budget + 32 > 4096:
                        raise LocalClientError("local_translation_insufficient_output_budget", phase="preflight", fallback_eligible=True, diagnostic_reason="insufficient_output_token_budget")
                    self._update_progress(job,attempt,cursor,len(units),batch_limit=limit,phase="translating")
                    response,output_tokens,finish=self.client.translate(prompt,budget,lambda:self._cancelled(job["id"]))
                    elapsed=round((time.monotonic()-start)*1000)
                    actual_lines=len(response.strip().splitlines()) if response.strip() else 0
                    if finish=="length": raise LocalClientError("local_response_truncated", phase="inference", fallback_eligible=True, diagnostic_reason="truncated_response")
                    if finish not in ("stop",): raise LocalClientError("local_response_invalid", phase="response_envelope", diagnostic_reason="unexpected_finish_reason")
                    outputs=parse_labeled_response(response,len(batch))
                    if self._cancelled(job["id"]):
                        self.repository.finish_request(request,"CANCELLED",error_code="job_cancelled",input_tokens=input_tokens,output_tokens=output_tokens,
                            finish_reason=finish,elapsed_ms=elapsed,output_token_budget=budget,expected_line_count=len(batch),
                            actual_line_count=actual_lines,diagnostic_reason="cancelled_before_commit")
                        self._finish_run(run["id"],"CANCELLED","job_cancelled"); return self._cancel(job,attempt)
                    try:
                        self.repository.commit_batch(job["id"],attempt["id"],run["id"],request,cursor,outputs,input_tokens,output_tokens,finish,elapsed,budget)
                    except Exception as exc:
                        self.repository.finish_request(request,"FAILED",error_code="local_translation_persistence_failed",input_tokens=input_tokens,
                            output_tokens=output_tokens,finish_reason=finish,elapsed_ms=elapsed,output_token_budget=budget,
                            diagnostic_reason="database_commit_failure")
                        raise RuntimeError("local_translation_persistence_failed") from exc
                    self._update_progress(job,attempt,cursor+len(batch),len(units),batch_limit=limit)
                    fallback_notice=None
                except LocalClientError as exc:
                    code=exc.code
                    elapsed=round((time.monotonic()-start)*1000)
                    if code=="local_job_cancelled":
                        self.repository.finish_request(request,"CANCELLED",error_code="job_cancelled",input_tokens=input_tokens,output_tokens=output_tokens,
                            finish_reason=finish,elapsed_ms=elapsed,output_token_budget=budget,diagnostic_reason="cancelled_during_request")
                        self._finish_run(run["id"],"CANCELLED","job_cancelled")
                        return self._cancel(job,attempt)
                    next_limit = next_fallback_limit(len(batch),limit,legacy=legacy) if (code=="local_context_limit" or exc.fallback_eligible) else None
                    if next_limit is not None:
                        self.repository.finish_request(request,"CONTEXT_LIMIT" if "context" in code or "output_budget" in code else "INVALID",error_code=code,
                            input_tokens=input_tokens,output_tokens=output_tokens,finish_reason=finish,elapsed_ms=elapsed,
                            output_token_budget=budget,http_status=exc.http_status,expected_line_count=len(batch),actual_line_count=actual_lines,diagnostic_reason=exc.diagnostic_reason or code,
                            fallback_decision="reduce_batch",next_batch_limit=next_limit,
                            runtime_restart_decision="restart_once" if exc.runtime_restart_required and not state["timeout_restart_used"] else None)
                        with closing(self.database.connect()) as c:
                            c.execute("UPDATE local_translation_state SET batch_limit=?,updated_at=? WHERE run_id=? AND next_position=?",(next_limit,utc_now(),run["id"],cursor))
                            if exc.runtime_restart_required and not state["timeout_restart_used"]:
                                c.execute("UPDATE local_translation_state SET timeout_restart_used=1,updated_at=? WHERE run_id=? AND next_position=? AND timeout_restart_used=0",(utc_now(),run["id"],cursor))
                        if exc.runtime_restart_required and not state["timeout_restart_used"]:
                            self._close_resources()
                            self.runtime=self.runtime_factory()
                            base=self.runtime.start(expected_model_sha256=snapshot["model_sha256"],expected_runtime_identity=snapshot["runtime_identity"])
                            self.client=self.client_factory(base,self.runtime.api_key)
                        fallback_notice=exc.diagnostic_reason or code
                        self._update_progress(job,attempt,cursor,len(units),batch_limit=next_limit,fallback_reason=fallback_notice)
                        continue
                    if code=="local_inference_timeout" and not state["timeout_restart_used"]:
                        self.repository.finish_request(request,"TIMEOUT",error_code=code,input_tokens=input_tokens,output_tokens=output_tokens,
                            finish_reason=finish,elapsed_ms=elapsed,output_token_budget=budget,http_status=exc.http_status,
                            diagnostic_reason="inference_timeout",runtime_restart_decision="restart_once")
                        with closing(self.database.connect()) as c: c.execute("UPDATE local_translation_state SET timeout_restart_used=1,updated_at=? WHERE run_id=? AND next_position=?",(utc_now(),run["id"],cursor))
                        self._close_resources()
                        self.runtime=self.runtime_factory(); base=self.runtime.start(expected_model_sha256=snapshot["model_sha256"],expected_runtime_identity=snapshot["runtime_identity"])
                        self.client=self.client_factory(base,self.runtime.api_key)
                        continue
                    self.repository.finish_request(request,"TIMEOUT" if "timeout" in code else "INVALID" if "invalid" in code or "truncated" in code else "CONTEXT_LIMIT" if "context" in code or "output_budget" in code else "FAILED",error_code=code,
                        input_tokens=input_tokens,output_tokens=output_tokens,finish_reason=finish,elapsed_ms=elapsed,
                        output_token_budget=budget,http_status=exc.http_status,expected_line_count=len(batch),actual_line_count=actual_lines,diagnostic_reason=exc.diagnostic_reason or exc.phase or code,
                        fallback_decision="stop_minimum_batch" if exc.fallback_eligible or code=="local_context_limit" else None,
                        runtime_restart_decision=None)
                    raise
                except Exception as exc:
                    from app.translation.service import TranslationError
                    if isinstance(exc, TranslationError):
                        expected_lines,actual_lines,diagnostic_reason=exc.expected_line_count,exc.actual_line_count,exc.diagnostic_reason
                        next_limit=next_fallback_limit(len(batch),limit,legacy=legacy) if exc.fallback_eligible else None
                        self.repository.finish_request(request,"INVALID",error_code=exc.code,input_tokens=input_tokens,output_tokens=output_tokens,
                            finish_reason=finish,elapsed_ms=round((time.monotonic()-start)*1000),output_token_budget=budget,
                            expected_line_count=expected_lines or len(batch),actual_line_count=actual_lines,diagnostic_reason=diagnostic_reason,
                            fallback_decision="reduce_batch" if next_limit else "stop",next_batch_limit=next_limit)
                        if next_limit is not None:
                            with closing(self.database.connect()) as c:
                                c.execute("UPDATE local_translation_state SET batch_limit=?,updated_at=? WHERE run_id=? AND next_position=?",(next_limit,utc_now(),run["id"],cursor))
                            fallback_notice=diagnostic_reason
                            self._update_progress(job,attempt,cursor,len(units),batch_limit=next_limit,fallback_reason=fallback_notice)
                            continue
                        raise
                    # A database/progress/programming failure is never a response-validation failure.
                    try:
                        self.repository.finish_request(request,"FAILED",error_code="local_translation_internal_failure",input_tokens=input_tokens,
                            output_tokens=output_tokens,finish_reason=finish,elapsed_ms=round((time.monotonic()-start)*1000),
                            output_token_budget=budget,diagnostic_reason="database_or_internal_failure")
                    except Exception:
                        pass
                    raise
            self._close_resources()
            self._publish(job,attempt,run)
            return True
        except (RuntimeErrorCode,LocalClientError,ArtifactError,JobConflict,Exception) as exc:
            code=getattr(exc,"code",None) or (str(exc) if str(exc).startswith("local_") else "local_translation_failed")
            try:
                current=self.jobs.get_job(job["id"])
                if current["status"] in {"CANCEL_REQUESTED","CANCELLED"}:
                    self._finish_run(run["id"],"CANCELLED","job_cancelled")
                    self._cancel(job,attempt)
                    return True
            except Exception:
                pass
            self._finish_run(run["id"],"FAILED",code)
            self._fail(job,code,attempt)
            return True
        finally:
            try: self._close_resources()
            except RuntimeErrorCode: pass
            with self.active_lock: self.active_job_id=None

    def _fail(self, job, code, attempt=None):
        try:
            attempt=attempt or job.get("attempt")
            if attempt and attempt.get("status")=="RUNNING": self.jobs.fail_attempt(job["id"],attempt["id"],code,retryable=code in {
                "local_runtime_start_timeout","local_inference_timeout","local_runtime_request_failed",
                "local_runtime_cleanup_failed","local_response_invalid","local_response_truncated","local_context_limit","local_translation_insufficient_output_budget"})
        except Exception: pass

    def _cancel(self, job, attempt):
        try: return self.jobs.fail_attempt(job["id"],attempt["id"],"job_cancelled",retryable=False)
        except Exception: return None

class LocalTranslationWorker:
    def __init__(self, service):
        self.service=service; self.stop_event=threading.Event(); self.thread=None
    def start(self):
        self.thread=threading.Thread(target=self._run,name="autodub-local-translation",daemon=True); self.thread.start()
    def stop(self):
        self.stop_event.set()
        with self.service.active_lock: active=self.service.active_job_id
        if active:
            try: self.service.jobs.request_cancel(active,f"shutdown-{uuid.uuid4().hex}")
            except Exception: pass
        if self.thread: self.thread.join(timeout=12)
    def _run(self):
        while not self.stop_event.is_set():
            try: worked=self.service.run_once()
            except Exception: worked=False
            if not worked: self.stop_event.wait(.25)
