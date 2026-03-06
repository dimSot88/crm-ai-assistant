"""
CRM AI Analyst – Streamlit app.
Agentic chatbot: uses tools (get_schema, get_distinct_values, execute_read_only_query) to build target lists and run analyses like an analyst.
Supports CSV and XLSX download when the agent runs a query.
"""
import io
import streamlit as st
from dotenv import load_dotenv
from engine import build_llm_config, get_client, run_analyst_agent

load_dotenv()

MODEL_OPTIONS = {
    "openai": [
        "gpt-5",
        "gpt-4.1",
        "gpt-4o",
        "gpt-4o-mini",
    ],
    "ollama": [
        "qwen2.5-coder:7b",
        "llama3.1:8b",
        "mistral:7b",
    ],
}

st.set_page_config(
    page_title="CRM AI Analyst",
    page_icon="🎯",
    layout="centered",
    initial_sidebar_state="expanded",
)


def _build_xlsx(columns, rows):
    """Build XLSX bytes from columns and rows. Returns bytes or None if openpyxl not available."""
    try:
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.append(columns)
        for row in rows:
            ws.append(list(row))
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf.getvalue()
    except ImportError:
        return None


def _is_targeting_request(text: str) -> bool:
    t = (text or "").lower()
    cues = (
        "target list",
        "targeting",
        "audience",
        "campaign list",
        "export",
        "sfcc",
    )
    return any(c in t for c in cues)


def _is_tool_error_summary(summary: str) -> bool:
    s = (summary or "").lower().strip()
    return (
        s.startswith("error:")
        or s.startswith("bigquery error:")
        or "sql failed analyst quality checks" in s
        or "not allowed" in s
    )


def _clean_success_steps(steps):
    """Keep concise successful tool steps only (no retries/errors)."""
    out = []
    seen = set()
    label = {
        "get_schema": "Loaded schema and business rules",
        "get_distinct_values": "Validated filter values from data",
        "execute_read_only_query": "Executed analysis query",
        "execute_final_query": "Executed final query",
    }
    for s in steps or []:
        if s.get("role") != "tool":
            continue
        name = s.get("name", "")
        summary = s.get("summary", "")
        if _is_tool_error_summary(summary):
            continue
        key = (name, summary[:140])
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "name": name,
                "label": label.get(name, name),
                "preview": summary[:220] + ("..." if len(summary) > 220 else ""),
            }
        )
    return out


def main():
    st.title("🎯 CRM AI Analyst")
    st.caption("Ask for target lists, analyses, or distinct values. I'll use the schema and tools to build SQL and inspect the data.")

    if "messages" not in st.session_state:
        st.session_state.messages = [
            {
                "role": "assistant",
                "content": "Hi! I'm your CRM data analyst. I can build targeting lists, inspect distinct values for filters, and run analyses. Describe what you need (e.g. active White Caviar clients, distinct product groups, or a targeting list with SFCC ID for export).",
            },
        ]
    if "last_query_result" not in st.session_state:
        st.session_state.last_query_result = None
    if "agent_memory" not in st.session_state:
        st.session_state.agent_memory = {}
    if "last_benchmark" not in st.session_state:
        st.session_state.last_benchmark = None

    with st.sidebar:
        st.caption("Preferences")
        default_provider = build_llm_config().get("provider", "openai")
        provider = st.selectbox(
            "LLM provider",
            options=["openai", "ollama"],
            index=0 if default_provider == "openai" else 1,
            key="llm_provider",
        )
        default_model = build_llm_config(provider=provider)["model"]
        model_options = MODEL_OPTIONS.get(provider, [])
        selected_model = default_model if default_model in model_options else "Custom..."
        llm_model_choice = st.selectbox(
            "LLM model preset",
            options=model_options + ["Custom..."],
            index=(model_options + ["Custom..."]).index(selected_model),
            key=f"llm_model_preset_{provider}",
            help="Pick a preset model or choose Custom to type any model ID.",
        )
        custom_key = f"llm_model_custom_{provider}"
        if custom_key not in st.session_state:
            st.session_state[custom_key] = default_model
        if llm_model_choice == "Custom...":
            llm_model = st.text_input(
                "Custom LLM model",
                value=st.session_state[custom_key],
                key=custom_key,
                help="Examples: gpt-5 (OpenAI), qwen2.5-coder:7b (Ollama).",
            )
        else:
            llm_model = llm_model_choice
        # Keep response style simple: default prose with bullets when useful.
        st.session_state.agent_memory.pop("format_preference", None)
        use_router = st.checkbox("Use router (intent)", value=False, key="use_router")
        show_chain_of_thought = st.checkbox(
            "Show full chain of thought / logs",
            value=False,
            key="show_chain_of_thought",
            help="Expand to see LLM reasoning, each tool call (args & result), and step-by-step trace.",
        )

    llm_config = build_llm_config(provider=provider, model=llm_model)
    if llm_config["provider"] == "openai" and not get_client(llm_config):
        st.error(
            "**OpenAI API key not found.** Add `OPENAI_API_KEY` to your `.env` file or switch provider to `ollama`."
        )
        st.stop()

    tab_analyst, tab_overview = st.tabs(["AI Analyst", "How It Works"])

    with tab_analyst:
        if "pending_prompt" not in st.session_state:
            st.session_state.pending_prompt = None

        def _run_prompt(prompt: str) -> None:
            st.session_state.messages.append({"role": "user", "content": prompt})
            with st.chat_message("user"):
                st.markdown(prompt)

            with st.chat_message("assistant"):
                try:
                    st.session_state.last_query_result = None
                    st.session_state.last_benchmark = None

                    def on_query_result(columns, rows, sql, csv_data):
                        st.session_state.last_query_result = {
                            "columns": columns,
                            "rows": rows,
                            "sql": sql,
                            "csv": csv_data,
                        }

                    show_sql = _is_targeting_request(prompt)
                    with st.status("Agent workflow in progress...", expanded=True) as status:
                        live_actions_placeholder = st.empty() if show_chain_of_thought else None
                        live_action_lines = [] if show_chain_of_thought else None

                        def on_agent_event(event):
                            if not show_chain_of_thought or live_actions_placeholder is None or live_action_lines is None:
                                return

                            action = event.get("action", "")
                            if action == "run_started":
                                text = "Started run."
                            elif action == "llm_ready":
                                text = f"LLM ready: {event.get('provider', '?')} / {event.get('model', '?')}."
                            elif action == "router_start":
                                text = "Routing intent..."
                            elif action == "router_done":
                                tools = event.get("allowed_tools") or []
                                text = "Router selected tools: " + ", ".join(tools) if tools else "Router completed."
                            elif action == "precheck_start":
                                text = "Running pre-query checklist..."
                            elif action == "precheck_done":
                                text = "Pre-query checklist completed."
                            elif action == "llm_thinking":
                                text = "LLM thinking..."
                            elif action == "reasoning":
                                text = "Reasoning step updated."
                            elif action == "tool_start":
                                tool = event.get("tool", "?")
                                text = f"Calling tool: {tool}..."
                            elif action == "tool_done":
                                icon = "OK" if event.get("status") == "success" else "ERR"
                                text = f"[{icon}] Tool finished: {event.get('tool', '?')}."
                            elif action == "validator_start":
                                text = "Running validation..."
                            elif action == "validator_done":
                                passed = "pass" if event.get("passed") else "fail"
                                text = f"Validation {passed} ({event.get('action', 'proceed')})."
                            elif action == "replan_start":
                                text = "Validator requested replan."
                            elif action == "retry_start":
                                text = "Running execution retry..."
                            elif action == "clarification_required":
                                text = "Waiting for clarification before execution."
                            elif action == "timeout":
                                text = "Stopped due to timeout."
                            elif action == "handoff":
                                text = "Escalating to human handoff."
                            elif action == "run_complete":
                                text = f"Run complete (status: {event.get('status', 'success')})."
                            else:
                                text = action or "Event"

                            live_action_lines.append(f"- {text}")
                            live_actions_placeholder.markdown(
                                "**Live actions**\n" + "\n".join(live_action_lines[-15:])
                            )

                        history = [
                            {"role": m["role"], "content": m["content"]}
                            for m in st.session_state.messages[:-1]
                            if m["role"] in ("user", "assistant") and m.get("content")
                        ]
                        response, steps, extracted_sql, benchmark = run_analyst_agent(
                            prompt,
                            conversation_history=history,
                            on_query_result=on_query_result,
                            memory=st.session_state.agent_memory,
                            use_router=use_router,
                            use_validator=True,
                            enable_tool_trace=True,
                            llm_config=llm_config,
                            on_agent_event=on_agent_event,
                            return_benchmark=True,
                        )
                        st.session_state.last_benchmark = benchmark
                        clean_steps = _clean_success_steps(steps)
                        if clean_steps:
                            st.caption("Executed tool steps")
                            for i, s in enumerate(clean_steps, start=1):
                                st.write(f"{i}. {s['label']}")
                        status.update(label="Workflow complete", state="complete")
                    st.markdown(response)
                    if st.session_state.last_benchmark:
                        bm = st.session_state.last_benchmark
                        if bm.get("validation_action") == "ask_clarification":
                            st.info(f"Clarification required: {bm.get('validation_reason', 'Missing required inputs.')}")
                        elif bm.get("validation_action") == "replan" and bm.get("validation_reason"):
                            st.warning(f"Validation triggered replan: {bm.get('validation_reason')}")
                        if bm.get("status") in {"handoff", "timeout", "clarification_required"}:
                            st.warning(f"Run status: {bm.get('status')}")
                    if clean_steps:
                        with st.expander("Steps followed"):
                            for i, s in enumerate(clean_steps, start=1):
                                st.write(f"{i}. {s['label']}")
                    if show_sql and extracted_sql and "```" not in response:
                        with st.expander("SQL (targeting only)"):
                            st.code(extracted_sql, language="sql")
                    qr = st.session_state.last_query_result
                    run_status = (st.session_state.last_benchmark or {}).get("status")
                    if qr and run_status not in {"handoff", "timeout", "clarification_required"}:
                        st.caption("Result table")
                        rows = qr.get("rows") or []
                        cols = qr.get("columns") or []
                        if rows and cols:
                            table_rows = [
                                {cols[i]: row[i] for i in range(min(len(cols), len(row)))}
                                for row in rows
                            ]
                            st.dataframe(table_rows, use_container_width=True)
                        else:
                            st.info("Query returned no rows.")
                        if show_sql and qr.get("sql"):
                            with st.expander("Executed SQL (targeting only)"):
                                st.code(qr["sql"], language="sql")
                        col1, col2 = st.columns(2)
                        with col1:
                            st.download_button(
                                "Download CSV",
                                data=qr["csv"],
                                file_name="query_result.csv",
                                mime="text/csv",
                                key="download_csv",
                            )
                        with col2:
                            xlsx_bytes = _build_xlsx(qr["columns"], qr["rows"])
                            if xlsx_bytes:
                                st.download_button(
                                    "Download XLSX",
                                    data=xlsx_bytes,
                                    file_name="query_result.xlsx",
                                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                    key="download_xlsx",
                                )
                    if show_chain_of_thought and st.session_state.last_benchmark:
                        trace = st.session_state.last_benchmark.get("agent_trace") or []
                        if trace:
                            with st.expander("Full chain of thought / logs", expanded=True):
                                for entry in trace:
                                    step_num = entry.get("step", 0)
                                    if entry.get("type") == "reasoning":
                                        label = entry.get("label", "reasoning")
                                        st.markdown(f"**Step {step_num} — {label}**")
                                        st.markdown(entry.get("content", ""))
                                        st.divider()
                                    elif entry.get("type") == "tool":
                                        name = entry.get("name", "?")
                                        label = entry.get("label", "tool")
                                        st.markdown(f"**Step {step_num} — {label}: `{name}`**")
                                        args = entry.get("args", {})
                                        if args:
                                            st.json(args)
                                        result = entry.get("result", "")
                                        with st.container():
                                            st.caption("Result")
                                            st.code(result[:8000] if result else "(empty)", language=None)
                                        st.divider()
                    if st.session_state.last_benchmark:
                        bm = st.session_state.last_benchmark
                        with st.expander("Benchmark"):
                            st.write(
                                {
                                    "provider": bm.get("provider"),
                                    "model": bm.get("model"),
                                    "runtime_seconds": bm.get("runtime_seconds"),
                                    "first_response_seconds": bm.get("first_response_seconds"),
                                    "tool_call_count": bm.get("tool_call_count"),
                                    "tool_error_count": bm.get("tool_error_count"),
                                    "validator_replans": bm.get("validator_replans"),
                                    "sql_extracted": bm.get("sql_extracted"),
                                    "status": bm.get("status"),
                                    "validation_passed": bm.get("validation_passed"),
                                    "validation_action": bm.get("validation_action"),
                                    "validation_reason": bm.get("validation_reason"),
                                    "rule_checks_failed": len([c for c in (bm.get("rule_checks") or []) if not c.get("passed")]),
                                }
                            )
                            checks = bm.get("rule_checks") or []
                            if checks:
                                st.caption("Rule checks")
                                for c in checks:
                                    icon = "✅" if c.get("passed") else "⚠️"
                                    st.write(f"{icon} {c.get('rule')}: {c.get('message')}")
                    st.session_state.messages.append({"role": "assistant", "content": response})
                except Exception as e:
                    st.error(f"Error: {e}")
                    st.session_state.messages.append({"role": "assistant", "content": f"Error: {str(e)}"})

        for msg in st.session_state.messages:
            if msg["role"] == "system":
                continue
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])
        pending_prompt = st.session_state.pending_prompt
        if pending_prompt:
            st.session_state.pending_prompt = None
            _run_prompt(pending_prompt)

        prompt = st.chat_input("Describe your target list or ask a question...")
        if prompt:
            st.session_state.pending_prompt = prompt
            st.rerun()

    with tab_overview:
        st.subheader("CRM AI Analyst")
        st.markdown("Democratizing CRM analytics with a governed AI analyst.")
        st.markdown("---")
        st.markdown("### What it is")
        st.markdown(
            "An agentic analyst that translates business questions into read-only SQL, "
            "runs governed data checks, validates business rules, and returns analyst-ready answers."
        )
        st.markdown("### How it works")
        st.markdown("01. **Connect** — loads schema, targeting guide, and product reference context.")
        st.markdown("02. **Understand** — interprets the request, period, and required KPIs/granularity.")
        st.markdown("03. **Validate Inputs** — checks valid filter values and allowed table/column scope.")
        st.markdown("04. **Build** — composes SQL with La Prairie KPI definitions (RS/TRS/CRS/ACS/ATV).")
        st.markdown("05. **Execute** — runs SELECT-only queries with hard safety limits.")
        st.markdown("06. **Validate** — applies deterministic and LLM-based response checks.")
        st.markdown("07. **Deliver** — returns concise results and optional CSV/XLSX exports.")
        st.markdown("---")
        st.markdown("### Governance by design")
        st.markdown("- Read-only execution only")
        st.markdown("- Whitelisted tables and columns")
        st.markdown("- Tool trace logging and benchmark metrics")
        st.markdown("- Local-model option (Ollama) available to reduce external data exposure")
        st.markdown("- Clarification and handoff paths when needed")


if __name__ == "__main__":
    main()
