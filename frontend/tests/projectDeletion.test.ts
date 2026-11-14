import assert from "node:assert/strict";
import test from "node:test";
import { deleteProjectRequest } from "../src/projectDeletion.ts";

test("canceling confirmation does not call the delete API", async () => {
  let requestCount = 0;
  const result = await deleteProjectRequest("project-1", false, async () => {
    requestCount += 1;
    return new Response(null, { status: 204 });
  });
  assert.equal(result, false);
  assert.equal(requestCount, 0);
});

test("confirmed deletion sends only the project-scoped DELETE request", async () => {
  let requestedUrl = "";
  let requestedMethod = "";
  const result = await deleteProjectRequest("project/1", true, async (input, init) => {
    requestedUrl = String(input);
    requestedMethod = String(init?.method);
    return new Response(null, { status: 204 });
  });
  assert.equal(result, true);
  assert.equal(requestedUrl, "/api/projects/project%2F1");
  assert.equal(requestedMethod, "DELETE");
});

test("API deletion errors are surfaced to the caller", async () => {
  await assert.rejects(
    deleteProjectRequest("project-1", true, async () =>
      Response.json({ detail: "Project is processing." }, { status: 409 }),
    ),
    /Project is processing\./,
  );
});
