"""
Pure-Python checks and parsing helpers for LLM output.

Nothing in this module touches the database, so it can be unit-tested
without Postgres or an API key.
"""

import json
import re

# Keywords that must never appear in a read-only query. Checked after string
# literals are blanked out, so a value like 'cancelled' cannot trigger a false match.
_SELECT_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|GRANT|REVOKE|CREATE|COPY|CALL|INTO)\b",
    re.IGNORECASE,
)

# The only DDL the agent may run: CREATE [UNIQUE] INDEX [CONCURRENTLY] [IF NOT EXISTS] [name] ON table
_INDEX_DDL = re.compile(
    r"^CREATE\s+(UNIQUE\s+)?INDEX\s+(CONCURRENTLY\s+)?(IF\s+NOT\s+EXISTS\s+)?"
    r"(\w+\s+)?ON\s+[\w.\"]+",
    re.IGNORECASE,
)
_CONCURRENTLY = re.compile(r"^CREATE\s+(UNIQUE\s+)?INDEX\s+CONCURRENTLY\b", re.IGNORECASE)


def strip_string_literals(sql: str) -> str:
    """Replace the contents of '...' literals with nothing, so their text is not scanned."""
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def strip_code_fences(text: str) -> str:
    """Remove a surrounding ```lang ... ``` fence from LLM output, if there is one."""
    t = text.strip()
    m = re.match(r"^```[A-Za-z]*\s*\n?(.*?)\n?```$", t, re.DOTALL)
    if m:
        t = m.group(1)
    return t.strip()


def parse_llm_json(text: str, default: dict) -> dict:
    """Parse a JSON object from LLM output, tolerating a code fence or surrounding prose."""
    candidate = strip_code_fences(text)
    for attempt in (candidate, (re.search(r"\{.*\}", candidate, re.DOTALL) or [None])[0]):
        if not attempt:
            continue
        try:
            parsed = json.loads(attempt)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return default


def is_single_statement(sql: str) -> bool:
    """True if the text is one statement (an optional trailing semicolon is allowed)."""
    cleaned = strip_string_literals(sql.strip()).rstrip().rstrip(";")
    return ";" not in cleaned


def is_select_only(sql: str) -> bool:
    """Accept only a single read-only SELECT or WITH statement."""
    if not is_single_statement(sql):
        return False
    body = strip_string_literals(sql.strip()).rstrip().rstrip(";").strip()
    if _SELECT_FORBIDDEN.search(body):
        return False
    return body.upper().startswith(("SELECT", "WITH"))


def validate_index_ddl(ddl: str) -> tuple[str, bool]:
    """
    Check that the text is exactly one CREATE INDEX statement.

    Returns (cleaned_sql, is_concurrent). Raises ValueError otherwise.
    """
    cleaned = ddl.strip().rstrip(";").strip()
    if not is_single_statement(cleaned):
        raise ValueError(f"Refusing multiple statements in DDL: {ddl}")
    if not _INDEX_DDL.match(cleaned):
        raise ValueError(f"Refusing non-CREATE-INDEX DDL: {ddl}")
    return cleaned, bool(_CONCURRENTLY.match(cleaned))
