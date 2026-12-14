const isRecord = (value) => typeof value === "object" && value !== null && !Array.isArray(value);
const isNullableString = (value) => value === null || typeof value === "string";

function isHistoryItem(value) {
  if (!isRecord(value)) return false;
  const requiredStrings = ["id", "job_id", "artifact_id", "sync_plan_id", "encoder", "status", "created_at", "completed_at", "output_sha256", "options_json", "verification_json", "job_status"];
  const requiredNumbers = ["planned_duration_us", "actual_duration_us", "width", "height", "output_size"];
  if (!requiredStrings.every((key) => typeof value[key] === "string")
    || !requiredNumbers.every((key) => typeof value[key] === "number" && Number.isFinite(value[key]))) return false;
  if (value.export_status !== undefined && value.export_status !== null
    && !["PENDING", "EXPORTED", "FAILED", "MISSING"].includes(value.export_status)) return false;
  return ["export_id", "export_filename", "export_path", "export_sha256", "export_error_code"].every((key) => value[key] === undefined || isNullableString(value[key]))
    && (value.export_size === undefined || value.export_size === null || (typeof value.export_size === "number" && Number.isFinite(value.export_size)));
}

export function isRenderReadinessResponse(value) {
  return isRecord(value) && typeof value.ready === "boolean"
    && (value.code === null || typeof value.code === "string")
    && (value.sync_plan_id === null || typeof value.sync_plan_id === "string");
}

export function isRenderHistoryResponse(value) {
  return isRecord(value) && Array.isArray(value.items) && value.items.every(isHistoryItem);
}

export function isSubtitleReviewResponse(value) {
  if (!isRecord(value)) return false;
  return ["draft", "active"].every((key) => {
    const revision = value[key];
    if (revision === null) return true;
    if (!isRecord(revision) || typeof revision.id !== "string" || !isRecord(revision.plan)) return false;
    return (revision.status === "DRAFT" || revision.status === "REVIEWED")
      && Array.isArray(revision.plan.events)
      && Array.isArray(revision.plan.calibration_metadata)
      && Array.isArray(revision.plan.manual_mask_intervals);
  });
}

export async function readRenderResponse(responsePromise) {
  const response = await responsePromise;
  let body;
  try { body = await response.json(); }
  catch { throw new Error("render_response_invalid"); }
  if (!response.ok) {
    const errorBody = isRecord(body) && isRecord(body.error) ? body.error : null;
    throw new Error(typeof errorBody?.code === "string" ? errorBody.code : "render_request_failed");
  }
  return body;
}
