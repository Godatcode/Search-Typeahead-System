import React, { useState } from "react";
import SearchBox from "./SearchBox.jsx";
import TrendingPanel from "./TrendingPanel.jsx";
import MetricsBar from "./MetricsBar.jsx";

export default function App() {
  // bump on each submitted search so trending + metrics refresh promptly
  const [refreshKey, setRefreshKey] = useState(0);

  return (
    <div className="app">
      <header>
        <h1>🔎 Search Typeahead System</h1>
        <p className="subtitle">
          Prefix suggestions over a 150k-query dataset · distributed cache with
          consistent hashing · recency-aware trending · batched writes
        </p>
      </header>

      <MetricsBar refreshKey={refreshKey} />

      <main>
        <SearchBox onSearched={() => setRefreshKey((k) => k + 1)} />
        <TrendingPanel refreshKey={refreshKey} />
      </main>

      <footer>
        <p>
          Type to get suggestions (debounced). Press Enter or click Search to
          submit — the count update is batched, then reflected in suggestions and
          trending.
        </p>
      </footer>
    </div>
  );
}
