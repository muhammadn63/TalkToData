"""Agent version of TalkToData.

Instead of one call (question in, SQL out), the model gets tools. It can look up
tables, check real values in a column, and test queries, then fix them before
it submits a final answer. Every query still goes through the same read-only
guardrail in nl2sql.run_query.

Usage from code:
    from agent import agent_generate_sql
    sql, steps = agent_generate_sql("Which customer has the largest single invoice?")
"""
import json

from nl2sql import (
    DB_PATH, MODEL, UnsafeQueryError, clean_sql, connect_readonly, db_notes, get_client,
    run_query,
)

MAX_STEPS = 8          # tool calls allowed before we stop the agent
PREVIEW_ROWS = 10      # rows shown to the model when it tests a query

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_tables",
            "description": "List every table in the database.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "describe_table",
            "description": "Show a table's columns, primary key and foreign keys.",
            "parameters": {
                "type": "object",
                "properties": {"table": {"type": "string"}},
                "required": ["table"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sample_values",
            "description": "Show up to 10 distinct values from a column, to check "
                           "spelling and format (e.g. 'USA' vs 'United States').",
            "parameters": {
                "type": "object",
                "properties": {"table": {"type": "string"}, "column": {"type": "string"}},
                "required": ["table", "column"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_query",
            "description": "Test a read-only SELECT query. Returns the columns, the "
                           "row count and the first 10 rows, or the error message.",
            "parameters": {
                "type": "object",
                "properties": {"sql": {"type": "string"}},
                "required": ["sql"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_sql",
            "description": "Submit the final SQL query that answers the question. "
                           "Call this exactly once, after testing the query.",
            "parameters": {
                "type": "object",
                "properties": {"sql": {"type": "string"}},
                "required": ["sql"],
            },
        },
    },
]

SYSTEM_PROMPT = (
    "You answer questions about a SQLite database by writing one read-only SELECT query.\n"
    "Work step by step: look up the tables you need, check column values when a filter "
    "depends on exact spelling, test your query with run_query, and fix it if the "
    "result looks wrong or empty. When you are confident, call submit_sql.\n"
    "- When grouping by an entity, GROUP BY its primary key and also SELECT its readable "
    "name (e.g. Playlist.Name, an employee's FirstName and LastName).\n"
    "- When grouping by a plain value column (a category, a city, a borough), GROUP BY that column only, never by the primary key of the rows being counted."
)


def schema_map(db_path=DB_PATH):
    """A short map of the database for the hybrid agent: every table and how the
    tables connect (foreign keys), but no column details. The agent looks those
    up with describe_table when it needs them."""
    conn = connect_readonly(db_path)
    try:
        lines = []
        for table in _table_names(db_path):
            fks = [f"{fk[3]} -> {fk[2]}.{fk[4]}"
                   for fk in conn.execute(f'PRAGMA foreign_key_list("{table}")')]
            lines.append(f"{table}" + (f"  (links: {'; '.join(fks)})" if fks else ""))
    finally:
        conn.close()
    return "\n".join(lines)


# --- Tools (all read-only) ---------------------------------------------------

def _table_names(db_path=DB_PATH):
    conn = connect_readonly(db_path)
    try:
        return [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )]
    finally:
        conn.close()


def _check_table(table, db_path=DB_PATH):
    """Only allow real table names, so nothing odd gets into the PRAGMA/SELECT text."""
    if table not in _table_names(db_path):
        raise ValueError(f"Unknown table '{table}'. Call list_tables to see the options.")


def tool_list_tables(db_path=DB_PATH):
    return {"tables": _table_names(db_path)}


def tool_describe_table(table, db_path=DB_PATH):
    _check_table(table, db_path)
    conn = connect_readonly(db_path)
    try:
        columns = [
            {"name": name, "type": col_type, "primary_key": bool(pk)}
            for _, name, col_type, _, _, pk in conn.execute(f'PRAGMA table_info("{table}")')
        ]
        foreign_keys = [
            f"{fk[3]} -> {fk[2]}.{fk[4]}"
            for fk in conn.execute(f'PRAGMA foreign_key_list("{table}")')
        ]
    finally:
        conn.close()
    return {"table": table, "columns": columns, "foreign_keys": foreign_keys}


def tool_sample_values(table, column, db_path=DB_PATH):
    _check_table(table, db_path)
    valid_columns = [c["name"] for c in tool_describe_table(table, db_path)["columns"]]
    if column not in valid_columns:
        raise ValueError(f"Unknown column '{column}' in {table}. Columns: {valid_columns}")
    _, rows = run_query(
        f'SELECT DISTINCT "{column}" AS value FROM "{table}" '
        f'WHERE "{column}" IS NOT NULL LIMIT 10',
        db_path,
    )
    return {"table": table, "column": column, "values": [r["value"] for r in rows]}


def tool_run_query(sql, db_path=DB_PATH):
    columns, rows = run_query(clean_sql(sql), db_path)
    return {"columns": columns, "row_count": len(rows), "first_rows": rows[:PREVIEW_ROWS]}


def call_tool(name, args, db_path=DB_PATH):
    """Run one tool and return a JSON string. Errors go back to the model as text,
    so it can read them and correct itself."""
    try:
        if name == "list_tables":
            result = tool_list_tables(db_path)
        elif name == "describe_table":
            result = tool_describe_table(args["table"], db_path)
        elif name == "sample_values":
            result = tool_sample_values(args["table"], args["column"], db_path)
        elif name == "run_query":
            result = tool_run_query(args["sql"], db_path)
        else:
            result = {"error": f"Unknown tool '{name}'."}
    except (UnsafeQueryError, ValueError, KeyError) as e:
        result = {"error": str(e)}
    except Exception as e:  # e.g. sqlite3 errors such as "no such column"
        result = {"error": f"{type(e).__name__}: {e}"}
    return json.dumps(result, default=str)


# --- Agent loop --------------------------------------------------------------

def agent_generate_sql(question, max_steps=MAX_STEPS, hybrid=False, db_path=DB_PATH):
    """Let the model use the tools, then return (final_sql, steps).

    steps is a list of (tool_name, arguments) so you can see what the agent did.
    hybrid=True also puts a short map of all tables and their links in the prompt,
    so the agent can't miss a join path, and still uses tools for the details.
    """
    system = SYSTEM_PROMPT
    notes = db_notes(db_path)
    if notes:
        system += "\n" + notes
    if hybrid:
        system += ("\n\nDatabase map (every table and its foreign-key links; use "
                   "describe_table for columns):\n" + schema_map(db_path))
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": question},
    ]
    steps = []
    last_good_sql = ""   # last query that ran without an error


    for step in range(max_steps):
        last_step = step == max_steps - 1
        response = get_client().chat.completions.create(
            model=MODEL, messages=messages, tools=TOOLS, temperature=0,
            # Must call a tool every turn, never reply in prose. On the last
            # allowed step it must submit, so it never runs out with no answer.
            tool_choice=({"type": "function", "function": {"name": "submit_sql"}}
                         if last_step else "required"),
        )
        msg = response.choices[0].message

        if not msg.tool_calls:
            # Safety net: if the model still answers in text, never treat that
            # text as SQL. Use the last query that ran successfully instead.
            break

        messages.append({
            "role": "assistant",
            "content": msg.content,
            "tool_calls": [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                for tc in msg.tool_calls
            ],
        })

        for tc in msg.tool_calls:
            name = tc.function.name
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            steps.append((name, args))

            if name == "submit_sql":
                return clean_sql(args.get("sql", "") or last_good_sql), steps

            result = call_tool(name, args, db_path)
            if name == "run_query" and "error" not in json.loads(result):
                last_good_sql = args.get("sql", "")
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": result,
            })

    # Ran out of steps or answered in text: fall back to the last query that
    # ran successfully, if any.
    return clean_sql(last_good_sql), steps
