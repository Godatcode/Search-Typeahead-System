import React, { useCallback, useEffect, useState } from "react";
import { fetchTrending } from "./api.js";

// Trending panel with a basic <-> recency toggle so the difference between the
// two ranking approaches is visible live (spec 7: "demonstrate the difference").
export default function TrendingPanel({ refreshKey }) {
  const [mode, setMode] = useState("recency");
  const [items, setItems] = useState([]);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    try {
      const data = await fetchTrending(mode);
      setItems(data.items || []);
      setError(null);
    } catch {
      setError("Could not load trending.");
    }
  }, [mode]);

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  // light polling so newly submitted searches show up in trending
  useEffect(() => {
    const id = setInterval(load, 3000);
    return () => clearInterval(id);
  }, [load]);

  return (
    <div className="trending">
      <div className="trending-head">
        <h2>Trending searches</h2>
        <div className="toggle">
          <button
            className={mode === "basic" ? "on" : ""}
            onClick={() => setMode("basic")}
          >
            Basic (count)
          </button>
          <button
            className={mode === "recency" ? "on" : ""}
            onClick={() => setMode("recency")}
          >
            Recency-aware
          </button>
        </div>
      </div>

      {error && <div className="error">{error}</div>}

      <ol className="trending-list">
        {items.map((it) => (
          <li key={it.query}>
            <span className="t-query">{it.query}</span>
            <span className="t-meta">
              {it.count.toLocaleString()}
              {mode === "recency" && it.recency_score > 0 && (
                <em className="t-recent"> +{it.recency_score} recent</em>
              )}
            </span>
          </li>
        ))}
      </ol>
      <p className="trending-note">
        {mode === "basic"
          ? "Ranked purely by all-time search count."
          : "Ranked by all-time count blended with time-decayed recent activity."}
      </p>
    </div>
  );
}
