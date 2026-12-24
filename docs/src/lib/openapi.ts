import { createOpenAPI } from "fumadocs-openapi/server";

// Generated MDX uses this ID for both preload and rendering, even with a local spec.
const documentId = "https://api.fragapi.com/openapi.json";
const openapiUrl = process.env.OPENAPI_URL || documentId;

export async function fetchDocument() {
  const res = await fetch(openapiUrl);
  if (!res.ok) throw new Error(`OpenAPI spec responded ${res.status}`);
  return res.json();
}

export const openapi = createOpenAPI({
  input: { [documentId]: fetchDocument },
  proxyUrl: "/api/proxy",
});
