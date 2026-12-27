export function workspaceHeaders(initial?: HeadersInit): Headers {
  const headers = new Headers(initial);
  if (typeof window !== "undefined") {
    const workspaceId = window.localStorage.getItem("gateway-workspace-id");
    if (workspaceId) headers.set("X-Workspace-ID", workspaceId);
  }
  return headers;
}

export function workspaceFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  return fetch(input, {
    ...init,
    credentials: init.credentials || "include",
    headers: workspaceHeaders(init.headers),
    cache: "no-store",
  });
}
