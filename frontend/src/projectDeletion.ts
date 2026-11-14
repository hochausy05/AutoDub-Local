export async function deleteProjectRequest(
  projectId: string,
  confirmed: boolean,
  request: typeof fetch = fetch,
): Promise<boolean> {
  if (!confirmed) return false;

  const response = await request(`/api/projects/${encodeURIComponent(projectId)}`, {
    method: "DELETE",
  });
  if (!response.ok) {
    let message = "Unable to delete this Project.";
    try {
      const payload = (await response.json()) as { detail?: string };
      if (payload.detail) message = payload.detail;
    } catch {
      // Keep the generic error if the API did not return safe JSON detail.
    }
    throw new Error(message);
  }
  return true;
}
