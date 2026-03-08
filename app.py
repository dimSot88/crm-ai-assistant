"""
CRM AI Analyst – Streamlit app.
Agentic chatbot: uses tools (get_schema, get_distinct_values, execute_read_only_query) to build target lists and run analyses like an analyst.
Supports CSV download when the agent runs a query.
"""
import re
import time
import os
import hmac
import json
import streamlit as st
from dotenv import load_dotenv
from engine import build_llm_config, get_client, run_analyst_agent

load_dotenv()
DEBUG_LOG_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "debug-0ae418.log"))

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


def _is_targeting_sizing_result(columns) -> bool:
    cols = [str(c).strip().lower() for c in (columns or [])]
    has_group = "target_group" in cols
    has_campaign = "campaign" in cols
    has_count_like = any(
        ("count" in c)
        or c in {"size", "sizing", "clients", "cnt", "client_count", "nb_clients"}
        for c in cols
    )
    return has_group and has_campaign and has_count_like


def _is_targeting_export_result(columns) -> bool:
    cols = [str(c).strip().lower() for c in (columns or [])]
    return "cnt_sfcc_account_id" in cols and "cnt_person_contact_id" in cols


def _is_tool_error_summary(summary: str) -> bool:
    s = (summary or "").lower().strip()
    return (
        s.startswith("error:")
        or s.startswith("bigquery error:")
        or "sql failed analyst quality checks" in s
        or "not allowed" in s
    )


def _clean_response_when_query_table_exists(response: str) -> str:
    """
    Remove LLM-rendered table-like blocks when the app already shows the
    authoritative query dataframe below.
    """
    text = (response or "").strip()
    if not text:
        return ""
    lines = text.splitlines()
    start = None
    end = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if "|" not in line:
            i += 1
            continue
        j = i
        while j < len(lines) and "|" in lines[j]:
            j += 1
        if (j - i) >= 2:
            start, end = i, j
            break
        i = j + 1
    if start is not None and end is not None:
        lines = lines[:start] + lines[end:]
    cleaned = "\n".join(lines)
    cleaned = re.sub(
        r"Need this broken down further\s*\(.*?\)\?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"^\s*Next action:\s.*$",
        "",
        cleaned,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _build_query_result_summary(prompt: str, qr: dict) -> str:
    rows = qr.get("rows") or []
    cols = qr.get("columns") or []
    if not cols:
        return "Based on your request, I executed the analysis and prepared the results below."
    if rows:
        return (
            f"Based on your request, I executed the analysis and found {len(rows)} rows "
            f"across {len(cols)} fields. See the results below."
        )
    return "Based on your request, I executed the analysis but no rows matched the filters. See details below."


def _configured_app_password() -> str:
    """
    Resolve app password from Streamlit secrets or environment variables.
    Defaults to the requested shared password.
    """
    secret_password = ""
    try:
        secret_password = str(st.secrets.get("APP_PASSWORD", "")).strip()
    except Exception:
        secret_password = ""
    env_password = os.getenv("APP_PASSWORD", "").strip()
    return secret_password or env_password or "lpai2026"


def _debug_log(hypothesis_id: str, location: str, message: str, data: dict | None = None, run_id: str = "forbidden-check") -> None:
    payload = {
        "sessionId": "0ae418",
        "runId": run_id,
        "hypothesisId": hypothesis_id,
        "location": location,
        "message": message,
        "data": data or {},
        "timestamp": int(time.time() * 1000),
    }
    try:
        with open(DEBUG_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=True) + "\n")
    except Exception:
        pass


def _is_authenticated() -> bool:
    return bool(st.session_state.get("is_authenticated", False))


def _render_auth_gate() -> bool:
    """
    Block app access until the user enters the configured password.
    """
    # region agent log
    _debug_log(
        hypothesis_id="H2",
        location="app.py:_render_auth_gate",
        message="Auth gate entry reached",
        data={"is_authenticated": _is_authenticated()},
    )
    # endregion

    if _is_authenticated():
        return True

    st.title("🔐 CRM AI Analyst Access")
    st.caption("Please enter the application password to continue.")

    with st.form("login_form", clear_on_submit=False):
        entered = st.text_input("Password", type="password")
        submit = st.form_submit_button("Unlock")

    if submit:
        expected = _configured_app_password()
        if hmac.compare_digest((entered or "").strip(), expected):
            st.session_state.is_authenticated = True
            st.session_state.auth_error = ""
            st.rerun()
        else:
            st.session_state.auth_error = "Invalid password. Please try again."

    if st.session_state.get("auth_error"):
        st.error(st.session_state["auth_error"])

    return False


@st.dialog("CRM AI Analyst Help", width="large")
def _render_help_dialog() -> None:
    st.markdown("### Architecture overview")
    st.markdown(
        "- **Core runtime**: the main engine orchestrates the request lifecycle from question to answer.\n"
        "- **Agentic loop first**: the assistant can plan, call tools, apply guardrails/validation, and then respond.\n"
        "- **Tools layer**: supports schema lookup, distinct values, and read-only query execution.\n"
        "- **UI layer**: handles chat experience, progress updates, and result rendering."
    )
    st.markdown("### Agentic loop first (simple explanation)")
    st.markdown(
        "The assistant does not always jump directly to a single SQL template. "
        "For quality and safety, it may iterate: try a query, check guardrails feedback, refine, validate, then return the final output."
    )
    st.markdown("### Semantic registry")
    st.markdown(
        "The semantic registry stores business contracts and mappings used by the assistant, including:\n"
        "- product taxonomy and synonyms,\n"
        "- KPI contracts (RS/CRS/ACS/ATV),\n"
        "- active-client rules and guardrail logic."
    )
    st.markdown("### Response flow")
    st.graphviz_chart(
        """
        digraph G {
            rankdir=LR;
            bgcolor="transparent";
            node [shape=box, style="rounded,filled", fillcolor="#F8FAFC", color="#CBD5E1", fontname="Arial"];
            edge [color="#94A3B8"];

            A [label="User request"];
            B [label="Intent + QuerySpec parsing"];
            C [label="Semantic mapping\\n(registry contracts)"];
            D [label="Tool plan\\n(schema / distinct / query)"];
            E [label="SQL guardrails\\n(preflight + policy checks)"];
            F [label="Read-only query execution"];
            G [label="Validation layer"];
            H [label="Business-friendly response\\n+ result table"];

            A -> B -> C -> D -> E -> F -> G -> H;
            E -> D [label="if blocked, refine", color="#F59E0B", fontcolor="#B45309"];
        }
        """
    )
    st.markdown("### Prompt examples")
    st.markdown(
        "- `Give me active clients for 2025 per region`\n"
        "- `Give me ACS and ATV for 2025 per region`\n"
        "- `Build a targeting audience for Skin Caviar buyers in R12M`\n"
        "- `Give me all face cream products along with their collection`"
    )
    st.markdown("### Recommended next steps")
    st.markdown(
        "- Deploy on cloud with strong authentication and role-based access.\n"
        "- Persist chat history in a proper store for continuity and audit.\n"
        "- Add response feedback (`good` / `bad`) for quality monitoring.\n"
        "- Add a small local model path for sensitive routing to reduce data exposure."
    )
    if st.button("Close Help", use_container_width=True):
        st.rerun()


def main():
    # region agent log
    _debug_log(
        hypothesis_id="H1",
        location="app.py:main",
        message="Streamlit app main entered",
        data={"has_auth_state": "is_authenticated" in st.session_state},
    )
    # endregion

    if not _render_auth_gate():
        # region agent log
        _debug_log(
            hypothesis_id="H3",
            location="app.py:main",
            message="Auth gate blocked app body render",
            data={},
        )
        # endregion
        return

    st.title("🎯 CRM AI Analyst")
    st.caption("I can help with KPI analysis, active-client insights, product and collection exploration, and targeting list creation for campaign activation.")

    if "messages" not in st.session_state:
        st.session_state.messages = [
            {
                "role": "assistant",
                "content": "How can I help you today?",
            },
        ]
    if "last_query_result" not in st.session_state:
        st.session_state.last_query_result = None
    if "last_targeting_sizing_result" not in st.session_state:
        st.session_state.last_targeting_sizing_result = None
    if "last_targeting_export_result" not in st.session_state:
        st.session_state.last_targeting_export_result = None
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
        # Router is always enabled (no UI toggle).
        use_router = True
        st.markdown("---")
        if st.button("Help", use_container_width=True):
            _render_help_dialog()

    llm_config = build_llm_config(provider=provider, model=llm_model)
    if llm_config["provider"] == "openai" and not get_client(llm_config):
        st.error(
            "**OpenAI API key not found.** Add `OPENAI_API_KEY` to your `.env` file or switch provider to `ollama`."
        )
        st.stop()

    with st.container():
        if "pending_prompt" not in st.session_state:
            st.session_state.pending_prompt = None

        def _run_prompt(prompt: str) -> None:
            st.session_state.messages.append({"role": "user", "content": prompt})
            with st.chat_message("user"):
                st.markdown(prompt)

            with st.chat_message("assistant"):
                try:
                    st.session_state.last_query_result = None
                    st.session_state.last_targeting_sizing_result = None
                    st.session_state.last_targeting_export_result = None
                    st.session_state.last_benchmark = None

                    def on_query_result(columns, rows, sql, csv_data):
                        result_payload = {
                            "columns": columns,
                            "rows": rows,
                            "sql": sql,
                            "csv": csv_data,
                        }
                        if _is_targeting_sizing_result(columns):
                            st.session_state.last_targeting_sizing_result = result_payload
                        elif _is_targeting_export_result(columns):
                            st.session_state.last_targeting_export_result = result_payload
                        st.session_state.last_query_result = result_payload

                    show_sql = _is_targeting_request(prompt)
                    with st.status("Agent workflow in progress...", expanded=True) as status:
                        step_placeholder = st.empty()
                        step_placeholder.markdown("Assistant update: starting analysis...")
                        last_step_message = ""
                        last_step_rendered_at = 0.0
                        min_step_interval_seconds = 0.7

                        def _tool_step_message(tool_name: str) -> str:
                            mapping = {
                                "get_schema": "I am checking schema and table definitions.",
                                "get_distinct_values": "I am checking valid product and filter values.",
                                "execute_read_only_query": "I am running the analysis query.",
                                "execute_final_query": "I am executing the final query.",
                            }
                            return mapping.get(tool_name, f"I am running {tool_name}.")

                        def _event_message(payload: dict) -> str:
                            action = payload.get("action")
                            if action == "run_started":
                                return "I am starting the analysis."
                            if action == "llm_ready":
                                return "Model is ready."
                            if action == "router_start":
                                return "I am understanding your request."
                            if action == "router_done":
                                return "I selected the best strategy for this request."
                            if action == "precheck_start":
                                return "I am running pre-checks."
                            if action == "precheck_done":
                                return "Pre-checks are done."
                            if action == "llm_thinking":
                                return "I am planning the next step."
                            if action == "tool_start":
                                return _tool_step_message(str(payload.get("tool", "")))
                            if action == "validator_start":
                                return "I am validating the results."
                            if action == "validator_done":
                                return "Validation is complete."
                            if action == "retry_start":
                                return "I am retrying with corrected instructions."
                            if action == "replan_start":
                                return "I am rebuilding the response plan."
                            if action == "timeout":
                                return "Time limit reached."
                            if action == "handoff":
                                return "This needs a human analyst handoff."
                            if action == "run_complete":
                                return "I am preparing your final output."
                            return ""

                        def on_agent_event(payload: dict) -> None:
                            nonlocal last_step_message, last_step_rendered_at
                            msg = _event_message(payload or {})
                            if not msg or msg == last_step_message:
                                return
                            now = time.time()
                            elapsed = now - last_step_rendered_at
                            if last_step_rendered_at > 0 and elapsed < min_step_interval_seconds:
                                time.sleep(min_step_interval_seconds - elapsed)
                            step_placeholder.markdown(f"Assistant update: {msg}")
                            status.update(label="Agent workflow in progress...")
                            last_step_message = msg
                            last_step_rendered_at = time.time()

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
                        status.update(label="Workflow complete", state="complete")
                    targeting_sizing = st.session_state.last_targeting_sizing_result
                    targeting_export = st.session_state.last_targeting_export_result
                    is_targeting_run = bool(show_sql or targeting_sizing or targeting_export)
                    qr = st.session_state.last_query_result
                    response_for_display = response
                    if qr:
                        response_for_display = _clean_response_when_query_table_exists(response)
                        summary = _build_query_result_summary(prompt, qr)
                        if not response_for_display:
                            response_for_display = summary
                        else:
                            response_for_display = summary + "\n\n" + response_for_display
                    if response_for_display:
                        st.markdown(response_for_display)
                    if st.session_state.last_benchmark:
                        bm = st.session_state.last_benchmark
                        if bm.get("validation_action") == "replan" and bm.get("validation_reason"):
                            st.warning(f"Validation triggered replan: {bm.get('validation_reason')}")
                        if bm.get("status") in {"handoff"} or (bm.get("status") == "timeout" and not qr):
                            st.warning(f"Run status: {bm.get('status')}")
                    if is_targeting_run and extracted_sql and "```" not in response:
                        with st.expander("SQL (targeting only)"):
                            st.code(extracted_sql, language="sql")
                    run_status = (st.session_state.last_benchmark or {}).get("status")
                    if run_status not in {"handoff", "clarification_required"}:
                        if is_targeting_run:
                            if targeting_sizing:
                                st.caption("Target sizing (count by campaign and group)")
                                s_rows = targeting_sizing.get("rows") or []
                                s_cols = targeting_sizing.get("columns") or []
                                if s_rows and s_cols:
                                    sizing_rows = [
                                        {s_cols[i]: row[i] for i in range(min(len(s_cols), len(row)))}
                                        for row in s_rows
                                    ]
                                    st.dataframe(sizing_rows, use_container_width=True)
                                else:
                                    st.info("No sizing rows returned.")
                                sizing_sql = (targeting_sizing.get("sql") or extracted_sql or "").strip()
                                if sizing_sql:
                                    st.download_button(
                                        "Download Sizing SQL",
                                        data=sizing_sql.encode("utf-8"),
                                        file_name="targeting_sizing.sql",
                                        mime="text/plain",
                                        key="download_targeting_sizing_sql",
                                    )
                            if targeting_export:
                                st.caption("Full targeting export dataset")
                                st.info("Full dataset output is available as CSV download only.")
                                export_sql = (targeting_export.get("sql") or "").strip()
                                if export_sql:
                                    with st.expander("Executed SQL (targeting only)"):
                                        st.code(export_sql, language="sql")
                                    st.download_button(
                                        "Download Export SQL",
                                        data=export_sql.encode("utf-8"),
                                        file_name="targeting_export.sql",
                                        mime="text/plain",
                                        key="download_targeting_export_sql",
                                    )
                                st.download_button(
                                    "Download CSV",
                                    data=targeting_export["csv"],
                                    file_name="targeting_output.csv",
                                    mime="text/csv",
                                    key="download_targeting_csv",
                                )
                            elif qr:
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
                                fallback_sql = (qr.get("sql") or extracted_sql or "").strip()
                                if fallback_sql:
                                    st.download_button(
                                        "Download SQL",
                                        data=fallback_sql.encode("utf-8"),
                                        file_name="targeting_query.sql",
                                        mime="text/plain",
                                        key="download_targeting_fallback_sql",
                                    )
                                st.download_button(
                                    "Download CSV",
                                    data=qr["csv"],
                                    file_name="query_result.csv",
                                    mime="text/csv",
                                    key="download_csv_targeting_fallback",
                                )
                        elif qr:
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
                            sql_text = (qr.get("sql") or extracted_sql or "").strip()
                            if sql_text:
                                st.download_button(
                                    "Download SQL",
                                    data=sql_text.encode("utf-8"),
                                    file_name="query_result.sql",
                                    mime="text/plain",
                                    key="download_sql",
                                )
                            st.download_button(
                                "Download CSV",
                                data=qr["csv"],
                                file_name="query_result.csv",
                                mime="text/csv",
                                key="download_csv",
                            )
                    st.session_state.messages.append({"role": "assistant", "content": response_for_display or response})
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

if __name__ == "__main__":
    main()
