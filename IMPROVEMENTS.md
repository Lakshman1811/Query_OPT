# Improvements & Roadmap

Your two test runs are actually a great demo of the system working as
designed — including the "failure" case, which wasn't really a failure.
This doc covers three things:

1. What actually happened in your runs (so you understand it, not just fix it)
2. Concrete improvements, grouped by theme
3. How to package this as a reusable CLI tool
4. How to position this project for SDE placements

---

## 1. What actually happened in your test runs

**Run 1 (Germany orders):** Worked perfectly. The agent drafted a join,
checked the plan, saw a fast hash join with no sequential-scan problem on
this data size, and correctly said "no issues" instead of inventing a fix.
That restraint is a feature, not a bug — it proves the critique step isn't
just rubber-stamping "add an index" on every query.

**Run 2 (table lineage question), attempt 1:** Empty response. This was a
model-behavior quirk, not a logic bug — `gpt-oss-20b`, a reasoning model,
sometimes spends its whole response budget on the hidden reasoning trace
and returns nothing in the visible answer for prompts it finds ambiguous.

**Run 2, attempt 2 (after your debug line):** It actually worked — and
worked *impressively*. The model wrote a correct, non-trivial query
against Postgres's system catalogs (`pg_constraint`, `pg_class`,
`pg_attribute`) to reconstruct foreign-key lineage, and the optimizer loop
ran normally against it (index scans, fast execution, no issues found).

So the real lesson isn't "the pipeline is broken" — it's "LLM output is
occasionally empty or malformed, and the system needs to handle that
without crashing or silently proceeding with garbage." That's the theme
of most of the improvements below.

---

## 2. Concrete improvements

### A. Reliability (handle flaky LLM output)

- **Retry on empty/unparseable output.** In `draft_query`, `critique`,
  and `rewrite`, if `sql` or the parsed JSON comes back empty, retry the
  same prompt once or twice (with a stronger instruction like *"You did
  not produce output last time. Return ONLY the SQL, nothing else."*)
  before giving up.
- **Use `.with_structured_output()` instead of manual `json.loads`.**
  LangChain's chat models support schema-constrained output via Pydantic
  models. This removes the fragile `strip("```json")` parsing entirely
  and eliminates most of the `JSONDecodeError` fallbacks.
- **Swap models per node if needed.** Reasoning-heavy models like
  `gpt-oss-20b` are good at `rewrite` (needs actual reasoning about
  indexes/joins) but can be flaky for simple, fast tasks like `draft_query`.
  Consider a cheaper/faster model (or `gemini-1.5-flash`) for drafting,
  and reserve the reasoning model for `critique`/`rewrite`.

### B. Handle non-data-query questions gracefully

- **Add an intent-classification step before `draft_query`.** A tiny LLM
  call that answers "is this a request for data (SELECT) or a request
  about schema/metadata (tables, relationships, keys)?" and routes
  accordingly. You've already seen the model *can* answer schema
  questions with valid SQL against `pg_catalog` — the fix isn't
  "reject it," it's "recognize the question type and adjust the prompt
  template" (e.g. explicitly allow `pg_catalog`/`information_schema`
  queries in the schema-question prompt).
- **Add a dedicated `--schema` / `--lineage` CLI flag** that runs a fixed,
  no-LLM-needed foreign-key query directly (fast, free, no chance of
  hallucination) for the common case of "what tables exist and how do
  they relate." Reserve the LLM path for genuinely open-ended questions.

### C. Safety hardening

- **Replace the regex-based `is_select_only()` check with `sqlparse`.**
  Regex can be fooled by clever formatting or comments; a real SQL
  parser (the `sqlparse` library) can reliably detect statement type and
  count statements.
- **Validate table/column names against the real schema** before
  executing any LLM-drafted SQL — reject queries that reference tables
  or columns that don't exist in `get_schema_info()`. This also catches
  hallucinated column names before they hit Postgres as a runtime error.
- **Log every LLM-proposed `CREATE INDEX` to a separate audit file**
  before executing it, so you have a paper trail of every DDL change
  the agent ever made — useful both for debugging and as a "look, I
  thought about auditability" talking point.

### D. Observability

- **Replace `print()` with Python's `logging` module**, with levels
  (`DEBUG` for the raw LLM responses you were just eyeballing, `INFO` for
  the iteration log, `WARNING`/`ERROR` for failures). Makes it trivial to
  turn debug output on/off with an env var instead of editing code.
- **Emit structured JSON logs** (one line per node execution) so the
  iteration history could later be fed into a dashboard or saved as a
  run report.
- **Track and report execution time before vs. after** each optimization
  — pull `Execution Time: X ms` out of the `EXPLAIN ANALYZE` text with a
  small regex, and print "3.1ms → 0.4ms (87% faster)" in the final
  summary instead of just prose.

### E. Multi-provider / rate-limit resilience

- **Provider abstraction.** Wrap `ChatOpenAI` / `ChatGroq` /
  `ChatGoogleGenerativeAI` behind one `get_llm()` factory function that
  reads `LLM_PROVIDER` from `.env` and returns the right client. Makes
  switching providers (or A/B testing them) a one-line config change
  instead of an edit to `optimizer_graph.py`.
- **Key rotation with backoff.** Keep a list of API keys per provider;
  on a rate-limit exception, rotate to the next key and retry with
  exponential backoff (the `tenacity` library does this cleanly with a
  decorator — no need to hand-roll retry loops).

### F. Testing & CI

- **Add `pytest` tests** against a disposable test Postgres (spun up via
  `docker compose` in CI) covering: `is_select_only()` edge cases, schema
  introspection returning expected tables, and a mocked LLM response
  flowing correctly through the graph.
- **GitHub Actions workflow** that runs the test suite on every push —
  this alone is a strong resume signal ("CI/CD pipeline") for very
  little effort.

### G. Portability

- **Support MySQL/other DBs via SQLAlchemy** instead of raw `psycopg2`,
  so the same agent logic works against multiple database engines with
  only the connection string changing.
- **Dockerize the whole app**, not just Postgres — add the Python app as
  a second service in `docker-compose.yml` so `docker compose up` is the
  entire setup, no local venv needed.

---

## 3. Packaging this as a CLI tool anyone can install

Right now it's a folder of scripts you run with `python main.py`. To make
it a real installable CLI (like `pip install pg-query-optimizer` then
running `pgoptimize "question"` from anywhere), you'd add:

1. **`pyproject.toml`** replacing `requirements.txt`, defining the
   package metadata and a console-script entry point:
   ```toml
   [project]
   name = "pg-query-optimizer-agent"
   version = "0.1.0"
   dependencies = [
       "langgraph>=0.2.0",
       "langchain>=0.3.0",
       "langchain-groq>=0.2.0",
       "psycopg2-binary>=2.9.9",
       "python-dotenv>=1.0.1",
   ]

   [project.scripts]
   pgoptimize = "pg_query_optimizer.main:cli"
   ```

2. **Restructure into a package** (`pg_query_optimizer/` folder with
   `__init__.py`, moving `db_utils.py`, `optimizer_graph.py`, `main.py`
   inside it) so it's importable, not just runnable as a loose script.

3. **Read all config from environment variables only** (no hardcoded
   defaults pointing at *your* database) — you've basically already done
   this with `.env` / `os.getenv()`, which is exactly the right pattern.
   Document the required variables clearly in the README (you have this).

4. **Use `argparse` or `click` in `main.py`** instead of raw `sys.argv`,
   so you get `--help`, flags like `--max-iterations`, `--provider groq`,
   `--dry-run` (show the SQL without executing), for free.

5. **Publish to PyPI** (or just keep it installable via
   `pip install git+https://github.com/you/repo.git`) once it's packaged
   — this is the difference between "a script I wrote" and "a tool I
   shipped," which matters more than people expect in interviews.

---

## 4. Framing this for an SDE placement CV

A few honest, non-inflated angles this project actually supports well —
pick 2-3 for your resume, and have the *runs you just did* ready to talk
through in an interview, especially the empty-response and lineage-query
cases, because they show you debugging a real system rather than a
happy-path demo.

**Resume bullet options** (tune wording to what you actually built):

> Built a multi-agent LangGraph pipeline that drafts SQL, analyzes
> Postgres query plans via `EXPLAIN ANALYZE`, and iteratively rewrites
> queries or creates indexes to reduce execution cost — with hard
> safety boundaries limiting the agent to read-only queries and a single
> whitelisted DDL operation.

> Designed a provider-agnostic LLM layer (OpenAI / Groq / Gemini) with
> key rotation and retry logic to handle rate limits and inconsistent
> structured-output reliability across models.

> Packaged the system as an installable CLI tool with Docker-based local
> environment setup, environment-variable-driven configuration, and a
> CI pipeline running automated tests against a disposable database.

**What to actually emphasize in interviews:**

- **Systems thinking over "I called an LLM":** the interesting part isn't
  "the agent writes SQL," it's the *state machine* (draft → analyze →
  critique → rewrite → loop), the *stopping condition*, and the
  *guardrails* that stop it from doing something destructive.
- **DB fundamentals you can speak to fluently:** seq scan vs index scan,
  what a hash join / nested loop join is and when each is chosen, how
  Postgres estimates cost vs actual cost, why `EXPLAIN ANALYZE` executes
  the query (and why that matters for side effects).
- **Debugging a probabilistic system:** your actual conversation history
  here — empty response, then a correct-but-unexpected fix, then working
  — is a genuinely good story about handling non-determinism in a system,
  which is a very live topic in interviews right now (agentic systems,
  LLM reliability engineering).
- **Don't oversell "AI agent" as magic.** If asked, be ready to explain
  exactly where the LLM can go wrong (hallucinated columns, empty
  output, over-eager "optimizations") and what you did about each — this
  reads as far more senior than claiming it "just works."

**Nice-to-have polish before you put it on your resume/GitHub:**

- A short README demo GIF or a couple of pasted before/after
  `EXPLAIN ANALYZE` outputs showing a real query getting faster.
- A one-paragraph "Design decisions & tradeoffs" section in the README —
  why SQLite wasn't used, why only `CREATE INDEX` is allowed, why the
  loop is capped at 3 iterations. Interviewers read that section closely.
- Pin this repo on GitHub with a clear name and description — "Multi-agent
  Postgres query optimizer built with LangGraph" reads well on a resume
  even before anyone opens the code.
