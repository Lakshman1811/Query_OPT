# Multi-Agent Postgres Query Optimizer (LangGraph)

A small LangGraph pipeline where separate "agent" steps draft a SQL query,
read its `EXPLAIN ANALYZE` plan, critique it, and rewrite it (or add an
index) — looping until the plan looks reasonable or a max iteration count
is hit.

```
draft_query -> analyze_plan -> critique -> rewrite -> analyze_plan -> ... -> finish
```

## What it demonstrates

- Sequential scan vs index scan
- When an index helps (high-cardinality filter/join columns) vs when it
  doesn't (low-cardinality columns, tiny tables)
- Reading Postgres cost/row estimates in `EXPLAIN ANALYZE`
- Using an LLM as a reasoning layer over structured DB output, with a
  hard-coded safety boundary (it can only ever run `SELECT` or
  `CREATE INDEX`, nothing else)

---

## 1. Prerequisites

- Docker (for Postgres)
- Python 3.10+
- An OpenAI API key (or swap `ChatOpenAI` in `optimizer_graph.py` for
  another LangChain chat model if you'd rather use Anthropic/local)

## 2. Start Postgres

```bash
docker compose up -d
```

This starts Postgres on `localhost:5432` with:
- user: `optimizer`
- password: `optimizer`
- db: `optimizer_db`

Check it's up:
```bash
docker ps
```

## 3. Set up Python environment

```bash
python3 -m venv venv
source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

## 4. Configure environment variables

```bash
cp .env.example .env
```

Edit `.env` and add your `OPENAI_API_KEY`. The Postgres values already
match the docker-compose defaults, so leave them unless you changed
`docker-compose.yml`.

## 5. Seed the database

```bash
python seed_data.py
```

This creates 4 tables (`customers`, `products`, `orders`, `order_items`)
and inserts ~2,000 customers, 500 products, 50,000 orders, and their line
items. **The `orders` table intentionally has no index on `customer_id`
or `order_date`** — that's the gap the optimizer agent is meant to find.

This takes roughly 30–60 seconds.

## 6. Run the optimizer agent

```bash
python main.py "Show me all orders placed by customers from Germany in 2023, with the customer name"
```

Try a few different questions to see different behavior:

```bash
python main.py "How many orders has each customer placed, sorted by most orders first?"
python main.py "List the 10 most expensive products in the Electronics category"
python main.py "Find all cancelled orders from the last 6 months"
```

You'll see:
1. The draft SQL
2. The `EXPLAIN ANALYZE` plan
3. The critique (what's wrong, if anything)
4. The proposed fix (new index or rewritten query), applied automatically
5. A second plan showing the improvement
6. A plain-English summary of what changed and why

## 7. Reset if you want to try again from a clean (unindexed) state

```bash
python seed_data.py
```

Re-running the seed script drops and recreates all tables, which also
removes any indexes the agent created in a previous run.

---

## Project structure

```
docker-compose.yml     Postgres container definition
requirements.txt       Python dependencies
.env.example            Environment variable template
seed_data.py            Creates schema + synthetic data (intentionally under-indexed)
db_utils.py              Schema introspection, EXPLAIN ANALYZE, safe query/index execution
optimizer_graph.py       The LangGraph state machine (the actual "multi-agent" logic)
main.py                  CLI entry point
```

## Safety notes (worth mentioning if this is for a report/demo)

- `db_utils.is_select_only()` rejects anything that isn't a single
  `SELECT`/`WITH` statement before it's ever run or explained.
- `db_utils.apply_index()` is the *only* write path the agent has, and it
  regex-checks that the statement starts with `CREATE INDEX` before
  executing it.
- `EXPLAIN ANALYZE` actually executes the query under the hood — the code
  wraps it in a transaction and rolls back afterward so it can't leave
  side effects even if a future SQL draft slipped past the SELECT-only
  check.

## Ideas to extend it

- Swap `FORMAT TEXT` for `FORMAT JSON` in `db_utils.run_explain_analyze`
  and render the plan tree as a diagram instead of raw text.
- Add a `DROP INDEX` cleanup step at the end of a session so repeated
  runs don't accumulate indexes.
- Track before/after `execution time` numbers from the plan output and
  print a "X% faster" line in the final summary.
- Add a second dataset with different characteristics (e.g. a table
  where indexing would *not* help, like a boolean column) to test that
  the critique agent doesn't over-recommend indexes.
