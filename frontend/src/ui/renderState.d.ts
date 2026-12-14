export function belongsToCurrentRender(
  current: { job_id: string } | null | undefined,
  job: { id: string } | null | undefined,
): boolean;
