"""
The core multi-agent pipeline, built as a LangGraph state machine.

Flow:

    draft_query -> analyze_plan --(error)--> finish
                        |
                        v
                    critique -> [issues? rewrite : finish]
                        ^                    |
                        |____________________|
                              (loop, capped at MAX_ITERATIONS)

Each node only touches the shared `OptimizerState` dict, which keeps the
whole run auditable -- you can print state["history"] at the end and see
every query, plan, and critique the agent produced along the way.
"""

import os
import json
from typing import TypedDict, List

from langgraph.graph import StateGraph, END
from langchain_groq import ChatGroq
from dotenv import load_dotenv

import db_utils
from sql_guards import strip_code_fences, parse_llm_json

load_dotenv()

MAX_ITERATIONS = 3

# To use OpenAI instead, uncomment this and comment out the ChatGroq block below:
# from langchain_openai import ChatOpenAI
# llm = ChatOpenAI(model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"), temperature=0)

llm = ChatGroq(
    model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
    temperature=0,
)


class OptimizerState(TypedDict):
    question: str
    schema: str
    existing_indexes: str
    current_sql: str
    explain_output: str
    issues: List[str]
    applied_indexes: List[str]
    iteration: int
    stop: bool
    history: List[dict]
    final_sql: str
    final_explanation: str


# ---------------------------------------------------------------------------
# Node 1: draft the initial SQL from the natural language question
# ---------------------------------------------------------------------------
def draft_query(state: OptimizerState) -> OptimizerState:
    if state.get("current_sql"):
        return state  # already have a query (we're looping back after a rewrite)

    prompt = f"""You are a SQL expert. Given this Postgres schema:

{state['schema']}

Write a single SELECT query (Postgres syntax) that answers this question:
"{state['question']}"

Rules:
- Return ONLY the SQL, no explanation, no markdown fences.
- Do not use INSERT/UPDATE/DELETE/DROP.
"""
    response = llm.invoke(prompt)
    sql = strip_code_fences(response.content)
    state["current_sql"] = sql
    state["iteration"] = 0
    state["history"] = state.get("history", [])
    state["history"].append({"step": "draft_query", "sql": sql})
    return state


# ---------------------------------------------------------------------------
# Node 2: run EXPLAIN ANALYZE on the current query
# ---------------------------------------------------------------------------
def analyze_plan(state: OptimizerState) -> OptimizerState:
    try:
        plan = db_utils.run_explain_analyze(state["current_sql"])
    except Exception as e:  # ValueError for non-SELECT, psycopg2.Error for bad SQL
        state["explain_output"] = f"ERROR: {e}"
        state["stop"] = True
        state["history"].append({"step": "analyze_plan_error", "error": str(e)})
        return state
    state["explain_output"] = plan
    state["history"].append({"step": "analyze_plan", "plan": plan})
    return state


def route_after_analyze(state: OptimizerState) -> str:
    # If the query could not be explained there is nothing to critique or rewrite.
    return "finish" if state["stop"] else "critique"


# ---------------------------------------------------------------------------
# Node 3: critique the plan -- decide if it needs optimizing
# ---------------------------------------------------------------------------
def critique(state: OptimizerState) -> OptimizerState:
    prompt = f"""You are a Postgres performance expert reviewing a query plan.

Query:
{state['current_sql']}

EXPLAIN ANALYZE output:
{state['explain_output']}

Existing indexes:
{state['existing_indexes']}

Identify real performance problems ONLY if they matter at this data size
(e.g. sequential scan on a large table used in a WHERE/JOIN filter, a
nested loop over a large row estimate, sorting a large result without an
index, selecting unnecessary columns). Do not invent problems if the plan
is already reasonable for the data size shown.

Respond with strict JSON only, in this shape:
{{
  "issues": ["short description of issue 1", "..."],
  "needs_optimization": true or false
}}
"""
    response = llm.invoke(prompt)
    parsed = parse_llm_json(
        response.content,
        {"issues": ["Could not parse critique output"], "needs_optimization": False},
    )

    state["issues"] = parsed.get("issues", [])
    state["stop"] = not parsed.get("needs_optimization", False)
    state["history"].append({"step": "critique", "issues": state["issues"], "stop": state["stop"]})
    return state


# ---------------------------------------------------------------------------
# Node 4: propose a fix -- either a rewritten query or a new index
# ---------------------------------------------------------------------------
def rewrite(state: OptimizerState) -> OptimizerState:
    prompt = f"""You are a Postgres performance expert. Given this query, its
plan, and the issues found, propose ONE concrete fix.

Query:
{state['current_sql']}

Issues:
{json.dumps(state['issues'])}

Existing indexes:
{state['existing_indexes']}

You may propose EITHER:
(a) a CREATE INDEX statement (preferred if the issue is a missing index
    on a filter/join column), OR
(b) a rewritten SELECT query (if the issue is query structure, e.g.
    unnecessary SELECT *, a rewritable subquery, or a better join order).

Respond with strict JSON only:
{{
  "fix_type": "index" or "query",
  "sql": "the CREATE INDEX statement OR the rewritten SELECT query",
  "reasoning": "one or two sentences explaining why this helps"
}}
"""
    response = llm.invoke(prompt)
    parsed = parse_llm_json(
        response.content,
        {"fix_type": "none", "sql": "", "reasoning": "Could not parse rewrite output"},
    )

    state["history"].append({"step": "rewrite", **parsed})

    if parsed.get("fix_type") == "index" and parsed.get("sql"):
        try:
            result = db_utils.apply_index(parsed["sql"])
            state.setdefault("applied_indexes", []).append(parsed["sql"])
            state["existing_indexes"] += f"\n{result}"
        except Exception as e:  # rejected DDL, or Postgres error such as "already exists"
            state["history"].append({"step": "rewrite_error", "error": str(e)})
        # query text stays the same; only the index changed
    elif parsed.get("fix_type") == "query" and parsed.get("sql"):
        candidate = strip_code_fences(parsed["sql"])
        if db_utils.is_select_only(candidate):
            state["current_sql"] = candidate
        else:
            state["history"].append({"step": "rewrite_error", "error": "Rejected non-SELECT rewrite"})

    state["iteration"] += 1
    return state


# ---------------------------------------------------------------------------
# Routing: decide whether to loop or stop
# ---------------------------------------------------------------------------
def route_after_critique(state: OptimizerState) -> str:
    if state["stop"] or state["iteration"] >= MAX_ITERATIONS:
        return "finish"
    return "rewrite"


def finish(state: OptimizerState) -> OptimizerState:
    state["final_sql"] = state["current_sql"]
    summary_prompt = f"""Summarize in 3-4 plain-English sentences what was
optimized across this session and why, for a non-expert reader.

History:
{json.dumps(state['history'], indent=2, default=str)}
"""
    response = llm.invoke(summary_prompt)
    state["final_explanation"] = response.content.strip()
    return state


def build_graph():
    graph = StateGraph(OptimizerState)

    graph.add_node("draft_query", draft_query)
    graph.add_node("analyze_plan", analyze_plan)
    graph.add_node("critique", critique)
    graph.add_node("rewrite", rewrite)
    graph.add_node("finish", finish)

    graph.set_entry_point("draft_query")
    graph.add_edge("draft_query", "analyze_plan")
    graph.add_conditional_edges(
        "analyze_plan",
        route_after_analyze,
        {"critique": "critique", "finish": "finish"},
    )
    graph.add_conditional_edges(
        "critique",
        route_after_critique,
        {"rewrite": "rewrite", "finish": "finish"},
    )
    graph.add_edge("rewrite", "analyze_plan")
    graph.add_edge("finish", END)

    return graph.compile()
