export function belongsToCurrentRender(current, job) {
  return current != null && job != null && typeof job.id === "string" && current.job_id === job.id;
}
