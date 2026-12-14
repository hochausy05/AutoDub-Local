import { currentCsrfToken } from "./session";

export type SyncPolicy = {
  normal_max_audio_rate_centi: number;
  normal_min_video_rate_centi: number;
  extended_limits_enabled: boolean;
  extended_max_audio_rate_centi: number;
  extended_min_video_rate_centi: number;
  max_gap_usage_us: number;
  video_balance_weight_milli: number;
};
export type SyncPlanSummary = { id: string; job_id: string; status: string; plan_generation: number; plan_sha256: string; conflict_count: number; created_at: string; approved_at?: string | null; stale_at?: string | null };
export type SyncPlan = SyncPlanSummary & { lock_version: number; plan: { units: Array<Record<string, any>>; time_map: Array<Record<string, any>>; source: Record<string, any>; source_duration_us: number; output_duration_us: number; total_extension_us: number; conflicts: Array<{ unit_id: string; code: string | null }>; conflict_count: number; policy: SyncPolicy }; policy: SyncPolicy };
export type SyncStatus = { readiness: { ready: boolean; error_code?: string | null; unit_count?: number; tts_run_id?: string; source_duration_us?: number }; current_plan: SyncPlanSummary | null; latest_job: { id: string; status: string; error_code?: string | null; progress?: { phase?: string; completed_units?: number; total_units?: number } | null } | null };

async function checked(response: Response) {
  if (response.ok) return;
  let message = `API trả HTTP ${response.status}.`;
  try { const body = await response.json() as { error?: { message?: string; code?: string } }; message = body.error?.message ?? body.error?.code ?? message; } catch { /* retain status */ }
  throw new Error(message);
}

async function mutate<T>(url: string, method: "POST" | "PATCH", body: unknown, idempotencyKey: string = crypto.randomUUID()): Promise<T> {
  const csrf = currentCsrfToken();
  if (!csrf) throw new Error("Phiên cục bộ chưa sẵn sàng.");
  const response = await fetch(url, { method, credentials: "same-origin", cache: "no-store",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "Idempotency-Key": idempotencyKey },
    body: JSON.stringify(body) });
  await checked(response); return await response.json() as T;
}

async function read<T>(url: string): Promise<T> {
  const response = await fetch(url, { credentials: "same-origin", cache: "no-store" });
  await checked(response); return await response.json() as T;
}

export const fetchSyncStatus = (projectId: string) => read<SyncStatus>(`/api/v1/projects/${projectId}/sync/status`);
export const fetchSyncPlans = async (projectId: string) => (await read<{ items: SyncPlanSummary[] }>(`/api/v1/projects/${projectId}/sync/plans`)).items;
export const fetchSyncPlan = (projectId: string, planId: string) => read<SyncPlan>(`/api/v1/projects/${projectId}/sync/plans/${planId}`);
export const createSyncJob = (projectId: string, policy: SyncPolicy, idempotencyKey: string = crypto.randomUUID()) => mutate<{ job: { id: string; status: string } }>(`/api/v1/projects/${projectId}/sync/jobs`, "POST", { policy }, idempotencyKey);
export const patchSyncPlan = (projectId: string, planId: string, expected_lock_version: number, overrides: Array<{ unit_id: string; audio_rate_centi: number | null; video_rate_centi: number | null; offset_us: number | null; reset?: boolean }>) => mutate<{ job: { id: string; status: string } }>(`/api/v1/projects/${projectId}/sync/plans/${planId}`, "PATCH", { expected_lock_version, overrides });
export const approveSyncPlan = (projectId: string, planId: string, expected_lock_version: number) => mutate<SyncPlan>(`/api/v1/projects/${projectId}/sync/plans/${planId}/approve`, "POST", { expected_lock_version });
export const syncAudioUrl = (projectId: string, planId: string, unitId: string) => `/api/v1/projects/${projectId}/sync/plans/${planId}/units/${unitId}/audio`;
