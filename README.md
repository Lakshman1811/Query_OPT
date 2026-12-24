# QueryOPT

A multi-agent Postgres query optimizer built with [LangGraph](https://github.com/langchain-ai/langgraph).

You ask a question in plain English. The pipeline drafts a SQL query, runs
`EXPLAIN (ANALYZE, BUFFERS)` against a real database, critiques the plan,
and then either rewrites the query or creates an index. It repeats this
until the plan looks reasonable or a maximum number of iterations is reached.

```
draft_query -> analyze_plan -> critique -> rewrite -> analyze_plan -> ... -> finish
```

## Features

- **Natural language to SQL** using a Groq-hosted LLM.
- **Plan-driven optimization:** decisions are based on real `EXPLAIN ANALYZE` output, not guesses.
- **Two kinds of fix:** a new `CREATE INDEX`, or a rewritten `SELECT`.
- **Safety boundaries:** the agent can only run read-only queries and a single DDL type (`CREATE INDEX`).
- **Full audit log:** every query, plan, critique and fix is printed at the end of a run.
- **Reproducible demo:** a seed script builds a deliberately under-indexed dataset.

## How it works

| Node | What it does |
|---|---|
| `draft_query` | Asks the LLM for one `SELECT` that answers the question, given the schema. |
| `analyze_plan` | Runs `EXPLAIN (ANALYZE, BUFFERS)` in a transaction that is always rolled back. |
| `critique` | Asks the LLM whether the plan has real problems at this data size, returning JSON. |
| `rewrite` | Asks the LLM for one fix: `index` (a `CREATE INDEX`) or `query` (a rewritten `SELECT`). Applies it. |
| `finish` | Asks the LLM for a plain-English summary of the session. |

The loop stops when the critique finds nothing to fix, or after
`MAX_ITERATIONS` (3) rewrites, whichever comes first.

## Prerequisites

- Python 3.10 or newer
- Docker Desktop (to run Postgres)
- A [Groq API key](https://console.groq.com/)

## Setup

### 1. Start Postgres

```powershell
docker compose up -d
docker ps
```

This starts Postgres 16 on `localhost:5432` with user `optimizer`,
password `optimizer` and database `optimizer_db`.

### 2. Create a virtual environment and install dependencies

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

On macOS or Linux, activate with `source venv/bin/activate`.

### 3. Configure environment variables

```powershell
copy env.example .env
```

Open `.env` and set `GROQ_API_KEY`. The Postgres values already match the
Docker defaults, so leave them unless you changed `docker-compose.yml`.

| Variable | Default | Purpose |
|---|---|---|
| `GROQ_API_KEY` | (required) | API key for the LLM |
| `GROQ_MODEL` | `openai/gpt-oss-20b` | Groq model name |
| `PG_HOST` | `localhost` | Postgres host |
| `PG_PORT` | `5432` | Postgres port |
| `PG_DB` | `optimizer_db` | Database name |
| `PG_USER` | `optimizer` | Database user |
| `PG_PASSWORD` | `optimizer` | Database password |

`OPENAI_API_KEY` and `OPENAI_MODEL` appear in `env.example`, but the
current code does not use them. See [Switching LLM providers](#switching-llm-providers).

### 4. Seed the database

```powershell
python seed_data.py
```

This drops and recreates four tables and loads roughly:

- 2,000 customers
- 500 products
- 50,000 orders
- 1–3 line items per order

It takes about 30–60 seconds. The `orders` table has **no index** on
`customer_id` or `order_date`. Finding and fixing that gap is the optimizer's job.

## Usage

```powershell
python main.py "Show me all orders placed by customers from Germany in 2023, with the customer name"
```

More questions to try:

```powershell
python main.py "How many orders has each customer placed, sorted by most orders first?"
python main.py "List the 10 most expensive products in the Electronics category"
python main.py "Find all cancelled orders from the last 6 months"
```

Each run prints:

1. The debug output from the LLM calls (raw response and draft SQL)
2. The iteration log: each step's SQL, plan, issues, and fix
3. The final SQL
4. Any indexes created during the run
5. A plain-English summary

### Resetting the demo

Re-running the seed script drops every table and therefore removes any
indexes the agent created.

```powershell
python seed_data.py
```

## Project structure

```
QueryOPT/
├── main.py              CLI entry point
├── optimizer_graph.py   LangGraph state machine (the agent logic)
├── db_utils.py          Postgres access: schema, EXPLAIN, safe SELECT, CREATE INDEX
├── seed_data.py         Schema and synthetic data (intentionally under-indexed)
├── docker-compose.yml   Postgres container definition
├── requirements.txt     Python dependencies
├── env.example          Environment variable template
└── IMPROVEMENTS.md      Roadmap and design notes
```

## Safety model

The agent runs LLM-written SQL against your database, so several layers
limit what it can do:

- **`is_select_only()`** (`db_utils.py`) accepts only a single `SELECT` or `WITH`
  statement. It rejects semicolons and a list of write keywords.
- **`run_explain_analyze()`** executes `EXPLAIN ANALYZE` inside a transaction
  and always rolls back, because `EXPLAIN ANALYZE` really runs the query.
- **`apply_index()`** is the only write path. It accepts only statements that
  start with `CREATE [UNIQUE] INDEX`.
- **Rewrites** that are not `SELECT` statements are rejected.

These checks are a regex and a prefix match, not a SQL parser. Run the
tool against a development database, not production.

## Switching LLM providers

The LLM is created once at the top of `optimizer_graph.py`:

```python
llm = ChatGroq(model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"), temperature=0)
```

To use OpenAI instead, `langchain-openai` is already in `requirements.txt`.
Replace the `ChatGroq` block with the commented-out `ChatOpenAI(...)` block in the same file,
and set `OPENAI_API_KEY` and `OPENAI_MODEL` in `.env`.

## Known limitations

- The SQL safety checks are keyword and statement-count checks, not a full SQL parser.
- LLM output is not validated against the schema before it runs.
- Reasoning models can occasionally return an empty response; the pipeline does not retry.
- There are no automated tests yet.

See [IMPROVEMENTS.md](IMPROVEMENTS.md) for the full roadmap.

## Troubleshooting

- **`password authentication failed` or connection refused:** check that
  `docker ps` shows `optimizer_pg` running, and that the `PG_*` values in `.env` match `docker-compose.yml`.
- **Empty LLM response:** run the question again. Rephrasing it often helps.
- **Schema or table not found:** run `python seed_data.py` to create the tables.
- **`GROQ_API_KEY` missing or invalid:** check `.env` and that `load_dotenv()` can find it in the project folder.
