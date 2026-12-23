// Share links for Slippi Replay Hub: the app uploads a zip of replays here, anyone with the link downloads it.
//
//   POST   /uploads?name=Set.zip&days=30          start an upload        -> { id, uploadId, deleteToken }
//   PUT    /uploads/:id/:uploadId/:part           one part, 5-50 MB      -> { partNumber, etag }
//   POST   /uploads/:id/:uploadId/complete        { parts: [...] }       -> { id, url, size }
//   GET    /:id                                   the zip (public)
//   DELETE /:id   (x-delete-token header)         revoke a link
//
// Uploading needs the x-share-key header (SHARE_KEY secret). That key ships inside the app, so it only
// keeps casual traffic out; the real limits are below: zips only, a size cap, and every link expiring.

const MAX_PART = 50 * 1024 * 1024;           // under the 100 MB request limit of the free plan
const MAX_PARTS = 40;                        // so at most 2 GB per link
const MAX_DAYS = 30;
const ID = /^[A-Za-z0-9_-]{16}$/;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname.split("/").filter(Boolean);
    try {
      if (path[0] === "uploads") {
        if (request.headers.get("x-share-key") !== env.SHARE_KEY) return json({ error: "bad share key" }, 401);
        if (request.method === "POST" && path.length === 1) return start(url, env);
        if (request.method === "PUT" && path.length === 4) return part(request, env, path);
        if (request.method === "POST" && path.length === 4 && path[3] === "complete") return complete(request, env, url, path);
        return json({ error: "not found" }, 404);
      }
      if (path.length === 1 && ID.test(path[0])) {
        if (request.method === "GET" || request.method === "HEAD") return download(request, env, path[0]);
        if (request.method === "DELETE") return revoke(request, env, path[0]);
      }
      if (path.length === 0) return new Response("Slippi Replay Hub share links", { headers: { "content-type": "text/plain" } });
      return json({ error: "not found" }, 404);
    } catch (e) {
      return json({ error: String(e && e.message || e) }, 500);
    }
  },
};

const json = (body, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

function token(bytes) {
  const b = crypto.getRandomValues(new Uint8Array(bytes));
  return btoa(String.fromCharCode(...b)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function sha256(text) {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(d)].map(x => x.toString(16).padStart(2, "0")).join("");
}

// a filename safe for Content-Disposition, ASCII fallback plus the real name
function disposition(name) {
  const clean = (name || "replays.zip").replace(/[\r\n"\\/]/g, "_").slice(0, 120);
  const ascii = clean.replace(/[^\x20-\x7e]/g, "_");
  return `attachment; filename="${ascii}"; filename*=UTF-8''${encodeURIComponent(clean)}`;
}

async function start(url, env) {
  const id = token(12);                                // 16 characters
  const deleteToken = token(24);
  const days = Math.min(Math.max(parseInt(url.searchParams.get("days") || "30", 10) || 30, 1), MAX_DAYS);
  const name = (url.searchParams.get("name") || "replays").replace(/\.zip$/i, "") + ".zip";
  const up = await env.BUCKET.createMultipartUpload(`${id}.zip`, {
    httpMetadata: { contentType: "application/zip", contentDisposition: disposition(name) },
    customMetadata: { expires: String(Date.now() + days * 86400000), deleteHash: await sha256(deleteToken) },
  });
  return json({ id, uploadId: up.uploadId, deleteToken, maxPart: MAX_PART });
}

async function part(request, env, [, id, uploadId, n]) {
  const partNumber = parseInt(n, 10);
  if (!ID.test(id) || !(partNumber >= 1 && partNumber <= MAX_PARTS)) return json({ error: "bad part" }, 400);
  const body = await request.arrayBuffer();
  if (body.byteLength === 0 || body.byteLength > MAX_PART) return json({ error: "part too big" }, 413);
  if (partNumber === 1) {                              // a zip starts with "PK\x03\x04"
    const b = new Uint8Array(body, 0, 4);
    if (b[0] !== 0x50 || b[1] !== 0x4b || b[2] !== 0x03 || b[3] !== 0x04) return json({ error: "zips only" }, 415);
  }
  const up = env.BUCKET.resumeMultipartUpload(`${id}.zip`, uploadId);
  const done = await up.uploadPart(partNumber, body);
  return json({ partNumber: done.partNumber, etag: done.etag });
}

async function complete(request, env, url, [, id, uploadId]) {
  if (!ID.test(id)) return json({ error: "bad id" }, 400);
  const { parts } = await request.json();
  if (!Array.isArray(parts) || !parts.length || parts.length > MAX_PARTS) return json({ error: "bad parts" }, 400);
  const up = env.BUCKET.resumeMultipartUpload(`${id}.zip`, uploadId);
  const obj = await up.complete(parts);
  return json({ id, url: `${url.origin}/${id}`, size: obj.size });
}

async function download(request, env, id) {
  const obj = request.method === "HEAD" ? await env.BUCKET.head(`${id}.zip`) : await env.BUCKET.get(`${id}.zip`);
  if (!obj || Date.now() > Number(obj.customMetadata?.expires || 0)) {
    return new Response("This link is invalid or has expired", { status: 404, headers: { "content-type": "text/plain" } });
  }
  const headers = new Headers();
  obj.writeHttpMetadata(headers);
  headers.set("content-length", String(obj.size));
  headers.set("cache-control", "private, no-store");
  return new Response(request.method === "HEAD" ? null : obj.body, { headers });
}

async function revoke(request, env, id) {
  const obj = await env.BUCKET.head(`${id}.zip`);
  if (!obj) return json({ ok: true });                // already gone
  const given = request.headers.get("x-delete-token") || "";
  if (!given || (await sha256(given)) !== obj.customMetadata?.deleteHash) return json({ error: "bad delete token" }, 403);
  await env.BUCKET.delete(`${id}.zip`);
  return json({ ok: true });
}
