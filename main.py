"""
CLI entry point.

Usage:
    python main.py "Show me all orders placed by customers from Germany in 2023"
"""

import sys
import json

import db_utils
from optimizer_graph import build_graph


def run(question: str):
    graph = build_graph()

    initial_state = {
        "question": question,
        "schema": db_utils.get_schema_info(),
        "existing_indexes": db_utils.get_existing_indexes(),
        "current_sql": "",
        "explain_output": "",
        "issues": [],
        "applied_indexes": [],
        "iteration": 0,
        "stop": False,
        "history": [],
        "final_sql": "",
        "final_explanation": "",
    }

    print(f"\nQuestion: {question}\n")
    print("Running optimizer pipeline...\n")

    result = graph.invoke(initial_state)

    print("=" * 70)
    print("ITERATION LOG")
    print("=" * 70)
    for step in result["history"]:
        print(f"\n[{step['step']}]")
        print(json.dumps({k: v for k, v in step.items() if k != "step"}, indent=2, default=str))

    print("\n" + "=" * 70)
    print("FINAL QUERY")
    print("=" * 70)
    print(result["final_sql"])

    if result["applied_indexes"]:
        print("\nIndexes applied during this session:")
        for idx in result["applied_indexes"]:
            print(f"  - {idx}")

    print("\n" + "=" * 70)
    print("SUMMARY")
    print("=" * 70)
    print(result["final_explanation"])


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print('Usage: python main.py "your question in plain English"')
        sys.exit(1)

    run(" ".join(sys.argv[1:]))
