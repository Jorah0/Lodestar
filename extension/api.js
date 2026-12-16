/* The extension's one network path, shared by the popup and the background worker: POST 127.0.0.1:<port>/api/ext/<route>,
   signed with X-Lodestar-Ext (HMAC of ts, method, the port dialled, path and body) unless pairing. The secret comes in
   as an argument and never reaches a page. */
"use strict";
const LodestarApi = (() => {
  const enc = new TextEncoder();

  async function hmac(secret, msg) {
    const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
    const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, enc.encode(msg)));
    return Array.from(sig, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  async function post(cred, port, path, obj, signed = true) {
    if (!/^\/api\/ext\/[a-z]+$/.test(path)) throw new Error("not an extension route");
    const body = JSON.stringify(obj || {});
    const headers = { "Content-Type": "application/json" };
    if (signed) {
      const ts = Math.floor(Date.now() / 1000);
      headers["X-Lodestar-Ext"] = `${cred.id}.${ts}.${await hmac(cred.secret, `${ts}\nPOST\n${port}\n${path}\n${body}`)}`;
    }
    const r = await fetch(`http://127.0.0.1:${port}${path}`, {
      method: "POST", headers, body, signal: AbortSignal.timeout(path === "/api/ext/ping" ? 2000 : 60000),
    });
    let data = {};
    try { data = await r.json(); } catch (e) { /* not Lodestar */ }
    return { status: r.status, data };
  }

  async function ping(cred, port) {  // {version} when this port proved it holds our secret; {status: 401}; else null
    try {
      const { status, data } = await post(cred, port, "/api/ext/ping", {});
      if (status === 401) return { status };
      const fresh = status === 200 && Number.isInteger(data.ts) && Math.abs(Date.now() / 1000 - data.ts) <= 120;
      return fresh && data.proof === await hmac(cred.secret, `pong\n${data.ts}\n${port}`) ? { version: String(data.version || "") } : null;
    } catch (e) {
      return null;
    }
  }

  return { hmac, post, ping };
})();
