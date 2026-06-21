import React, { useCallback, useEffect, useRef, useState } from "react";
import { fetchSuggestions, fetchCacheDebug, submitSearch } from "./api.js";

const DEBOUNCE_MS = 250; // avoid a backend call on every keystroke (spec 4.1)

export default function SearchBox({ onSearched }) {
  const [query, setQuery] = useState("");
  const [suggestions, setSuggestions] = useState([]);
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [active, setActive] = useState(-1); // highlighted suggestion index
  const [source, setSource] = useState(null); // 'cache' | 'trie' for the demo
  const [cacheInfo, setCacheInfo] = useState(null);
  const [searchedMsg, setSearchedMsg] = useState(null);

  const debounceRef = useRef(null);
  const abortRef = useRef(null);
  const boxRef = useRef(null);

  // --- debounced suggestion fetching --------------------------------------
  useEffect(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
    const prefix = query.trim();
    if (!prefix) {
      setSuggestions([]);
      setOpen(false);
      setSource(null);
      return;
    }
    debounceRef.current = setTimeout(async () => {
      if (abortRef.current) abortRef.current.abort();
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      setLoading(true);
      setError(null);
      try {
        const data = await fetchSuggestions(prefix, ctrl.signal);
        setSuggestions(data.suggestions || []);
        setSource(data.source);
        setOpen(true);
        setActive(-1);
      } catch (e) {
        if (e.name !== "AbortError") setError("Could not load suggestions.");
      } finally {
        setLoading(false);
      }
    }, DEBOUNCE_MS);
    return () => clearTimeout(debounceRef.current);
  }, [query]);

  // close the dropdown when clicking outside
  useEffect(() => {
    function onClick(e) {
      if (boxRef.current && !boxRef.current.contains(e.target)) setOpen(false);
    }
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, []);

  const runSearch = useCallback(
    async (text) => {
      const q = (text ?? query).trim();
      if (!q) return;
      setQuery(q);
      setOpen(false);
      try {
        const res = await submitSearch(q);
        setSearchedMsg(`${res.message}: "${q}"`);
        // show which cache node owns this prefix (debug endpoint, for the demo)
        try {
          setCacheInfo(await fetchCacheDebug(q.slice(0, 2)));
        } catch {
          /* non-fatal */
        }
        if (onSearched) onSearched(q);
        setTimeout(() => setSearchedMsg(null), 2500);
      } catch {
        setError("Search submission failed.");
      }
    },
    [query, onSearched]
  );

  // --- keyboard navigation (spec 9: keyboard support) ---------------------
  function onKeyDown(e) {
    if (!open || suggestions.length === 0) {
      if (e.key === "Enter") runSearch();
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((i) => Math.min(i + 1, suggestions.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((i) => Math.max(i - 1, -1));
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (active >= 0 && active < suggestions.length) {
        runSearch(suggestions[active].query);
      } else {
        runSearch();
      }
    } else if (e.key === "Escape") {
      setOpen(false);
    }
  }

  return (
    <div className="searchbox" ref={boxRef}>
      <div className="input-row">
        <input
          type="text"
          className="search-input"
          placeholder="Search… (try 'ip', 'sam', 'python')"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={onKeyDown}
          onFocus={() => suggestions.length > 0 && setOpen(true)}
          aria-label="Search"
          autoFocus
        />
        <button className="search-btn" onClick={() => runSearch()}>
          Search
        </button>
      </div>

      {loading && <div className="hint">Loading…</div>}
      {error && <div className="error">{error}</div>}

      {open && suggestions.length > 0 && (
        <ul className="dropdown">
          {source && (
            <li className="source-tag">
              served from <strong>{source}</strong>
            </li>
          )}
          {suggestions.map((s, i) => (
            <li
              key={s.query}
              className={`suggestion ${i === active ? "active" : ""}`}
              onMouseEnter={() => setActive(i)}
              onMouseDown={(e) => {
                e.preventDefault();
                runSearch(s.query);
              }}
            >
              <span className="s-query">{s.query}</span>
              <span className="s-count">{s.count.toLocaleString()}</span>
            </li>
          ))}
        </ul>
      )}

      {open && !loading && query.trim() && suggestions.length === 0 && (
        <div className="hint">No suggestions for “{query.trim()}”.</div>
      )}

      {searchedMsg && <div className="searched">{searchedMsg}</div>}
      {cacheInfo && (
        <div className="cache-info">
          prefix “{cacheInfo.normalized_prefix}” → owner{" "}
          <strong>{cacheInfo.owner_node}</strong> ({cacheInfo.status})
        </div>
      )}
    </div>
  );
}
