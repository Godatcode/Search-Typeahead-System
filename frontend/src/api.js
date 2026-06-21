// Thin API client. All calls go through the "/api" prefix which Vite proxies to
// the FastAPI backend (see vite.config.js), so the host is never hardcoded.

const BASE = "/api";

export async function fetchSuggestions(prefix, signal) {
  const res = await fetch(`${BASE}/suggest?q=${encodeURIComponent(prefix)}`, {
    signal,
  });
  if (!res.ok) throw new Error(`suggest failed: ${res.status}`);
  return res.json();
}

export async function submitSearch(query) {
  const res = await fetch(`${BASE}/search`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ q: query }),
  });
  if (!res.ok) throw new Error(`search failed: ${res.status}`);
  return res.json();
}

export async function fetchTrending(mode) {
  const res = await fetch(`${BASE}/trending?mode=${mode}`);
  if (!res.ok) throw new Error(`trending failed: ${res.status}`);
  return res.json();
}

export async function fetchCacheDebug(prefix) {
  const res = await fetch(
    `${BASE}/cache/debug?prefix=${encodeURIComponent(prefix)}`
  );
  if (!res.ok) throw new Error(`cache/debug failed: ${res.status}`);
  return res.json();
}

export async function fetchMetrics() {
  const res = await fetch(`${BASE}/metrics`);
  if (!res.ok) throw new Error(`metrics failed: ${res.status}`);
  return res.json();
}
