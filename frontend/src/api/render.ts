import { currentCsrfToken } from "./session";
import { isRenderHistoryResponse, isRenderReadinessResponse, isSubtitleReviewResponse, readRenderResponse } from "./renderResponse.js";

export type RenderReadiness = { ready: boolean; code: string | null; sync_plan_id: string | null; source_width?: number; source_height?: number; planned_duration_us?: number; output_sample_count?: number };
export type RenderHistoryItem = { id: string; job_id: string; artifact_id: string; sync_plan_id: string; encoder: string; planned_duration_us: number; actual_duration_us: number; width: number; height: number; status: string; created_at: string; completed_at: string; output_sha256: string; output_size: number; job_status: string; options_json: string; verification_json: string; export_id?: string | null; export_filename?: string | null; export_path?: string | null; export_status?: "PENDING" | "EXPORTED" | "FAILED" | "MISSING" | null; export_sha256?: string | null; export_size?: number | null; export_error_code?: string | null };
export type SubtitleReviewRevision = { id: string; revision_no: number; status: "DRAFT" | "REVIEWED"; lock_version?: number; generation?: number; is_current?: boolean; plan: { detection_mode: "FIXED_REGION" | "DYNAMIC_REGION"; source_display_width: number; source_display_height: number; calibration_metadata: [string, string][]; manual_mask_intervals: { polygon: number[][]; source_start_us: number; source_end_us: number }[]; events: { event_id: string; source_start_us: number; source_end_us: number; source_display_width: number; source_display_height: number; polygon: number[][]; recognized_source_text: string; translation_unit_ids: string[] }[] } };
export type SubtitleReviewState = { draft: SubtitleReviewRevision | null; active: SubtitleReviewRevision | null };
export type SubtitleReviewMutation = { revision_id: string; revision_no: number; status: "DRAFT" | "REVIEWED"; lock_version?: number; generation?: number; plan_sha256: string; plan?: SubtitleReviewRevision["plan"] };
export type SubtitlePreparationResult = { job: { id: string; status: string; progress?: { phase?: string; fraction?: number } }; artifact_id: string | null; result: { detection_mode: string; sampled_frame_count: number; fixed_calibration?: { anchor?: { x: number; y: number } | null }; observations: { pts_us: number; text: string; polygon: number[][]; recognition_confidence: number }[] } | null };

async function readJson<T>(response: Response): Promise<T> {
  return await readRenderResponse(response) as T;
}

export async function fetchRenderReadiness(projectId: string): Promise<RenderReadiness> {
  const result: unknown = await readJson(await fetch(`/api/v1/projects/${projectId}/render/readiness`, { credentials: "same-origin", cache: "no-store" }));
  if (!isRenderReadinessResponse(result)) throw new Error("render_readiness_response_invalid");
  return result;
}

export async function fetchRenderHistory(projectId: string): Promise<RenderHistoryItem[]> {
  const result: unknown = await readJson(await fetch(`/api/v1/projects/${projectId}/render/history`, { credentials: "same-origin", cache: "no-store" }));
  if (!isRenderHistoryResponse(result)) throw new Error("render_history_response_invalid");
  return result.items;
}

export async function fetchSubtitleReview(projectId: string): Promise<SubtitleReviewState> {
  const result: unknown = await readJson(await fetch(`/api/v1/projects/${projectId}/render/subtitle-review`, { credentials: "same-origin", cache: "no-store" }));
  if (!isSubtitleReviewResponse(result)) throw new Error("subtitle_review_response_invalid");
  return result;
}

export async function createSubtitlePreparation(projectId: string, syncPlanId: string, detectionMode: "FIXED_REGION" | "DYNAMIC_REGION"): Promise<{ id: string; status: string }> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("session_not_ready");
  return readJson(await fetch(`/api/v1/projects/${projectId}/render/subtitle-preparation`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify({ sync_plan_id: syncPlanId, detection_mode: detectionMode }) }));
}

export async function fetchSubtitlePreparation(projectId: string, jobId: string): Promise<SubtitlePreparationResult> {
  return readJson(await fetch(`/api/v1/projects/${projectId}/render/subtitle-preparation/${jobId}`, { credentials: "same-origin", cache: "no-store" }));
}

export async function createDynamicSubtitleDraft(projectId: string, syncPlanId: string, preparationJobId: string, expectedLockVersion: number): Promise<SubtitleReviewMutation> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("session_not_ready");
  return readJson(await fetch(`/api/v1/projects/${projectId}/render/subtitle-review/dynamic-draft`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify({ sync_plan_id: syncPlanId, preparation_job_id: preparationJobId, expected_lock_version: expectedLockVersion }) }));
}

export async function saveDynamicSubtitleDecisions(projectId: string, body: { sync_plan_id: string; expected_revision_id: string; expected_lock_version: number; decisions: { event_id: string; decision: "ACCEPT" | "REJECT"; polygon?: number[][]; translation_unit_ids?: string[] }[] }): Promise<SubtitleReviewMutation> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("session_not_ready");
  return readJson(await fetch(`/api/v1/projects/${projectId}/render/subtitle-review/dynamic-decisions`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify(body) }));
}

export async function saveManualFixedSubtitleReview(projectId: string, body: { sync_plan_id: string; expected_lock_version: number; rectangle: { left: number; top: number; right: number; bottom: number }; intervals?: { start_us: number; end_us: number }[] }): Promise<SubtitleReviewMutation> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("session_not_ready");
  return readJson(await fetch(`/api/v1/projects/${projectId}/render/subtitle-review/manual-fixed`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify(body) }));
}

export async function approveSubtitleReview(projectId: string, revisionId: string, body: { expected_lock_version: number; expected_active_generation: number }): Promise<SubtitleReviewMutation> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("session_not_ready");
  return readJson(await fetch(`/api/v1/projects/${projectId}/render/subtitle-review/${revisionId}/approve`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify(body) }));
}

export async function chooseRenderOutputDirectory(projectId: string): Promise<{ selection_id: string; directory_name: string; display_path: string; expires_in_seconds: number }> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("session_not_ready");
  return readJson(await fetch(`/api/v1/projects/${projectId}/render/output-directory-selections`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf }, body: "{}" }));
}

export async function renewRenderOutputDirectory(projectId: string, selectionId: string): Promise<{ selection_id: string; directory_name: string; display_path: string; expires_in_seconds: number }> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("session_not_ready");
  return readJson(await fetch(`/api/v1/projects/${projectId}/render/output-directory-selections/renew`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf }, body: JSON.stringify({ selection_id: selectionId }) }));
}

export async function createRenderJob(projectId: string, body: { sync_plan_id: string; output_directory_selection_id: string; filename: string; horizontal_flip: boolean; mute_original_audio: boolean; replace_subtitles: boolean }, idempotencyKey: string = crypto.randomUUID()): Promise<{ id: string; status: string }> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("session_not_ready");
  return readJson(await fetch(`/api/v1/projects/${projectId}/render/jobs`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "Idempotency-Key": idempotencyKey }, body: JSON.stringify(body) }));
}

export async function createRenderPreview(projectId: string, body: { sync_plan_id: string; horizontal_flip: boolean; mute_original_audio: boolean; replace_subtitles: boolean }, idempotencyKey: string = crypto.randomUUID()): Promise<{ id: string; status: string }> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("session_not_ready");
  return readJson(await fetch(`/api/v1/projects/${projectId}/render/previews`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "Idempotency-Key": idempotencyKey }, body: JSON.stringify(body) }));
}

export async function fetchRenderPreview(projectId: string, jobId: string): Promise<{ job: { id: string; status: string; retry_available?: boolean }; artifact_id: string | null; verification: { duration_us: number; width: number; height: number } | null }> {
  return readJson(await fetch(`/api/v1/projects/${projectId}/render/previews/${jobId}`, { credentials: "same-origin", cache: "no-store" }));
}

export async function openRenderExport(projectId: string, exportId: string, folder = false): Promise<void> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("session_not_ready");
  await readJson(await fetch(`/api/v1/projects/${projectId}/render/exports/${exportId}/${folder ? "open-folder" : "open"}`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf }, body: "{}" }));
}

export async function retryRenderExport(projectId: string, exportId: string, selectionId: string, filename: string): Promise<{ id: string; status: string; filename: string; output_sha256: string | null; output_size: number | null; error_code: string | null }> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("session_not_ready");
  return readJson(await fetch(`/api/v1/projects/${projectId}/render/exports/${exportId}/retry`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify({ output_directory_selection_id: selectionId, filename }) }));
}

export async function fetchRenderJob(jobId: string): Promise<{ id: string; project_id: string; kind: string; status: string; error_code?: string | null; retry_available?: boolean; attempt?: { started_at?: string }; progress?: { phase?: string; fraction?: number } }> {
  return readJson(await fetch(`/api/v1/jobs/${jobId}`, { credentials: "same-origin", cache: "no-store" }));
}

export async function retryRenderJob(projectId: string, jobId: string, expectedStatus: "FAILED" | "INTERRUPTED"): Promise<{ id: string; status: string; retry_available?: boolean }> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("session_not_ready");
  return readJson(await fetch(`/api/v1/jobs/${jobId}/retry?project_id=${projectId}`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify({ expected_status: expectedStatus }) }));
}

export function renderVideoUrl(projectId: string, artifactId: string): string {
  return `/api/v1/projects/${projectId}/render/artifacts/${artifactId}/video`;
}
