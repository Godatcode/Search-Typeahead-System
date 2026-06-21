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
        <h1>Search Typeahead</h1>
        <p className="subtitle">Type to search · suggestions update as you type</p>
      </header>

      <MetricsBar refreshKey={refreshKey} />

      <main>
        <SearchBox onSearched={() => setRefreshKey((k) => k + 1)} />
        <TrendingPanel refreshKey={refreshKey} />
      </main>

      <footer>
        <p>Press Enter or click Search to submit a query.</p>
      </footer>
    </div>
  );
}
