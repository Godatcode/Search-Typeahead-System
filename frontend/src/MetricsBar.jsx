import React, { useCallback, useEffect, useState } from "react";
import { fetchMetrics } from "./api.js";

// Small live metrics strip so cache hit rate / write reduction / p95 latency are
// visible during the demo (spec 10 non-functional reporting).
export default function MetricsBar({ refreshKey }) {
  const [m, setM] = useState(null);

  const load = useCallback(async () => {
    try {
      setM(await fetchMetrics());
    } catch {
      /* ignore */
    }
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, 2000);
    return () => clearInterval(id);
  }, [load, refreshKey]);

  if (!m) return null;
  const wr = m.batching.write_reduction_ratio;
  return (
    <div className="metrics-bar">
      <span>cache hit rate <b>{(m.cache.hit_rate * 100).toFixed(0)}%</b></span>
      <span>p95 suggest <b>{m.suggest_latency_ms.p95} ms</b></span>
      <span>raw events <b>{m.batching.raw_search_events}</b></span>
      <span>db writes <b>{m.batching.db_writes}</b></span>
      <span>write reduction <b>{wr ? `${wr}×` : "—"}</b></span>
      <span>dataset <b>{m.dataset_size.toLocaleString()}</b></span>
    </div>
  );
}
