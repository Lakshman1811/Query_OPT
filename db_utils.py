"""
Thin wrapper around psycopg2 for everything the agent graph needs:
  - reading the schema
  - running EXPLAIN ANALYZE
  - running a read-only SELECT safely
  - applying an index (the only DDL the agent is allowed to run)
"""

import os
import psycopg2
from dotenv import load_dotenv

from sql_guards import is_select_only, validate_index_ddl

load_dotenv()

PG_CONFIG = dict(
    host=os.getenv("PG_HOST", "localhost"),
    port=os.getenv("PG_PORT", "5432"),
    dbname=os.getenv("PG_DB", "optimizer_db"),
    user=os.getenv("PG_USER", "optimizer"),
    password=os.getenv("PG_PASSWORD", "optimizer"),
)


def get_connection():
    return psycopg2.connect(**PG_CONFIG)


def get_schema_info() -> str:
    """Return a human-readable description of every table + column, for the LLM prompt."""
    query = """
        SELECT table_name, column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'public'
        ORDER BY table_name, ordinal_position;
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(query)
    rows = cur.fetchall()
    cur.close()
    conn.close()

    tables = {}
    for table_name, column_name, data_type in rows:
        tables.setdefault(table_name, []).append(f"{column_name} ({data_type})")

    lines = []
    for table, cols in tables.items():
        lines.append(f"TABLE {table}: " + ", ".join(cols))
    return "\n".join(lines)


def get_existing_indexes() -> str:
    """List current indexes so the agent doesn't propose duplicates."""
    query = """
        SELECT tablename, indexname, indexdef
        FROM pg_indexes
        WHERE schemaname = 'public'
        ORDER BY tablename;
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(query)
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return "\n".join(f"{t}.{i}: {d}" for t, i, d in rows)


def run_explain_analyze(sql: str) -> str:
    """Run EXPLAIN (ANALYZE, BUFFERS) on a read-only query and return the plan as text."""
    if not is_select_only(sql):
        raise ValueError("Refusing to EXPLAIN a non-SELECT statement.")

    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) {sql}")
        plan_lines = [row[0] for row in cur.fetchall()]
    finally:
        conn.rollback()  # EXPLAIN ANALYZE actually executes the query; roll back any side effects
        cur.close()
        conn.close()
    return "\n".join(plan_lines)


def run_select(sql: str, limit: int = 20):
    """Execute a SELECT and return up to `limit` rows, for sanity-checking results."""
    if not is_select_only(sql):
        raise ValueError("Refusing to execute a non-SELECT statement.")

    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(sql)
        cols = [desc[0] for desc in cur.description]
        rows = cur.fetchmany(limit)
    finally:
        conn.rollback()
        cur.close()
        conn.close()
    return cols, rows


def apply_index(ddl: str) -> str:
    """
    The ONLY write operation the agent is allowed to perform.
    Accepts exactly one CREATE INDEX [CONCURRENTLY] statement (see sql_guards.py).
    """
    cleaned, concurrent = validate_index_ddl(ddl)

    conn = get_connection()
    try:
        # CREATE INDEX CONCURRENTLY cannot run inside a transaction block.
        conn.autocommit = concurrent
        cur = conn.cursor()
        cur.execute(cleaned)
        if not concurrent:
            conn.commit()
        return f"Applied: {cleaned}"
    finally:
        conn.close()  # closing without commit rolls back any uncommitted work
