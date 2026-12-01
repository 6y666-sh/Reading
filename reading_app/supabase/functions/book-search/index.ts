// Book search proxy: keeps the Kakao and Google Books keys on the server.
// The app calls this with the logged-in user's JWT (verify_jwt is on by default),
// so only signed-in users can spend the shared API quota.
//
// Deploy:  supabase secrets set KAKAO_REST_API_KEY=... GOOGLE_BOOKS_API_KEY=...
//          supabase functions deploy book-search

const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { ...cors, "Content-Type": "application/json" },
  });

async function search(query: string): Promise<Response> {
  const key = Deno.env.get("KAKAO_REST_API_KEY");
  if (!key) return json({ error: "not_configured" }, 500);
  if (!query) return json({ documents: [] });
  const params = new URLSearchParams({ query, size: "10" });
  const res = await fetch(`https://dapi.kakao.com/v3/search/book?${params}`, {
    headers: { Authorization: `KakaoAK ${key}` },
  });
  if (!res.ok) return json({ error: "upstream" }, 502);
  return json(await res.json());
}

async function pages(isbn: string): Promise<Response> {
  if (!isbn) return json({ pages: null });
  const params = new URLSearchParams({
    q: `isbn:${isbn}`,
    fields: "items(volumeInfo/pageCount)",
    maxResults: "5",
  });
  const key = Deno.env.get("GOOGLE_BOOKS_API_KEY");
  if (key) params.set("key", key);
  const res = await fetch(`https://www.googleapis.com/books/v1/volumes?${params}`);
  if (!res.ok) return json({ pages: null });
  const payload = await res.json();
  const found = (payload.items ?? [])
    .map((item: { volumeInfo?: { pageCount?: unknown } }) => item.volumeInfo?.pageCount)
    .find((count: unknown) => typeof count === "number" && count > 0);
  return json({ pages: found ?? null });
}

// The gateway accepts the publishable key alone, and that key ships inside the app,
// so check the caller's user token here: it must belong to a signed-in user.
async function isSignedIn(req: Request): Promise<boolean> {
  const auth = req.headers.get("Authorization") ?? "";
  if (!auth.startsWith("Bearer ")) return false;
  const base = Deno.env.get("SUPABASE_URL");
  const apikey = Deno.env.get("SUPABASE_ANON_KEY");
  if (!base || !apikey) return false;
  const res = await fetch(`${base}/auth/v1/user`, {
    headers: { Authorization: auth, apikey },
  });
  return res.ok;
}

Deno.serve(async (req: Request) => {
  if (req.method === "OPTIONS") return new Response(null, { headers: cors });
  if (req.method !== "POST") return json({ error: "method_not_allowed" }, 405);
  if (!(await isSignedIn(req))) return json({ error: "unauthorized" }, 401);

  let body: { action?: string; query?: string; isbn?: string };
  try {
    body = await req.json();
  } catch {
    return json({ error: "bad_json" }, 400);
  }

  if (body.action === "search") return search(String(body.query ?? "").trim());
  if (body.action === "pages") return pages(String(body.isbn ?? "").trim());
  return json({ error: "unknown_action" }, 400);
});
