function api(path: string): string {
  const clean = path.replace(/^\//, "");
  return new URL(clean, new URL(import.meta.env.BASE_URL, document.baseURI)).toString();
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(api(path), {
    ...init,
    headers: {
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
      ...(init?.headers || {}),
    },
  });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      /* keep status text */
    }
    throw new Error(detail || "Request failed");
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}
