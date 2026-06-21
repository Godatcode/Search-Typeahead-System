# Search Typeahead System

A working search-typeahead (autocomplete) system, backend-focused, built for the
HLD assignment. As you type, it suggests popular queries; you can submit a
search; query popularity is tracked; suggestions are served from a distributed
cache (consistent hashing) backed by a primary store; it supports recency-aware
trending and batched writes.

**Stack:** FastAPI (Python) backend · React + Vite frontend · SQLite primary
store · in-process distributed cache with a consistent-hashing ring.

```
React SPA  ──/api──▶  FastAPI  ──▶  Distributed cache (consistent hashing)
                                ──▶  Trie (top-K per node)  ──▶  SQLite (truth)
                          POST /search ─▶ Batch writer (buffer + WAL → batched UPSERT)
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full design,
[docs/API.md](docs/API.md) for the API, [docs/PERFORMANCE.md](docs/PERFORMANCE.md)
for measured numbers, [docs/DESIGN_TRADEOFFS.md](docs/DESIGN_TRADEOFFS.md) for
the trade-offs, and [docs/VIVA_GUIDE.md](docs/VIVA_GUIDE.md) for a
component-by-component explanation.

---

## 1. Prerequisites

- Python 3.10+ (developed on 3.12)
- Node.js 18+ and npm

## 2. Setup & run (two terminals)

### Backend

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Load the dataset (synthetic, 150k rows — see Dataset section below)
python ../data/load_dataset.py --source synth --n 150000

# Start the API on port 8077
uvicorn app:app --port 8077
```

### Frontend

```bash
cd frontend
npm install
npm run dev
# open the printed URL (http://localhost:5173)
```

The frontend calls the backend through a `/api` prefix that Vite proxies to
`http://127.0.0.1:8077` (see `frontend/vite.config.js`), so there's nothing to
configure and no CORS issues.

## 3. Dataset

**Format required by the assignment:** a `query,count` dataset with ≥100,000 rows.

This project supports two sources via `data/load_dataset.py`:

### a) Synthetic (default, recommended for grading — always works offline)

```bash
python data/load_dataset.py --source synth --n 150000
```

Generates 150,000 unique, realistic queries (brand × product × modifier × color
combinations plus common search topics) with **Zipf-distributed counts** (a few
very popular queries, a long tail) — mirroring real search traffic. Deterministic
(`seed=42`) so it's reproducible. This guarantees the ≥100k requirement with no
network dependency.

### b) Real open-source dataset

The loader also ingests any real `query,count` CSV you download. A good no-auth
public source:

- **English Word Frequency** (Kaggle, `rtatman/english-word-frequency`) —
  ~333k `word,count` rows. Download `unigram_freq.csv`, then:
  ```bash
  python data/load_dataset.py --source real --file unigram_freq.csv
  ```
- Any dataset of search queries / product names / page titles works. If it has
  **no count column**, derive counts by aggregating duplicate rows:
  ```bash
  python data/load_dataset.py --source real --file queries_raw.csv --aggregate
  ```

Both paths write a normalized `data/queries.csv` and ingest into the SQLite
primary store at `data/typeahead.db`.

## 4. Try it (curl)

```bash
curl "http://127.0.0.1:8077/suggest?q=ip"
curl -X POST "http://127.0.0.1:8077/search" -H 'Content-Type: application/json' -d '{"q":"iphone 15"}'
curl "http://127.0.0.1:8077/trending?mode=basic"
curl "http://127.0.0.1:8077/trending?mode=recency"
curl "http://127.0.0.1:8077/cache/debug?prefix=ip"
curl "http://127.0.0.1:8077/metrics"
```

## 5. Performance benchmark & demos

```bash
# with the backend running:
python benchmarks/benchmark.py --base http://127.0.0.1:8077   # writes docs/PERFORMANCE.md
python benchmarks/consistent_hash_demo.py                      # key-distribution / remap proof
```

## 6. Screenshots / demo

| Typeahead suggestions | Recency-aware trending | Basic (count) trending |
|---|---|---|
| ![suggestions](docs/screenshots/02-suggestions.png) | ![recency](docs/screenshots/04-trending-recency.png) | ![basic](docs/screenshots/05-trending-basic.png) |

Notice the trending difference: `iphone 15` (just searched a few times) is **#1 in
recency mode** — above million-count queries — but **not even top-10 in basic
mode**. That is the recency ranking working.

Screenshots are auto-generated with Playwright (system Chrome):

```bash
cd frontend && npm i --no-save playwright
node frontend/screenshots.mjs   # writes docs/screenshots/*.png
```

## 7. Repository layout

```
backend/      FastAPI app + all backend modules (see docs/ARCHITECTURE.md)
data/         dataset loader (synthetic + real); generated db/csv/wal live here
frontend/     React + Vite UI (search box, dropdown, trending, metrics)
benchmarks/   performance benchmark + consistent-hashing demo
docs/         architecture, API, performance, trade-offs, viva guide
```

## 8. Configuration

All tunables (cache nodes, TTL, batch size, flush interval, trending decay, etc.)
live in `backend/config.py` and can be overridden with environment variables.
