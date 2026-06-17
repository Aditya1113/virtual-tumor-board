"""Streamlit UI for the AI Tumor Board demo.

Run with:
    streamlit run app.py

Agents start automatically when you click "Start Tumor Board" —
no separate `tb run` needed.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import traceback
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

# Ensure the project's src is on the path
sys.path.insert(0, str(Path(__file__).parent / "src"))

import streamlit as st

# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="AI Tumor Board",
    page_icon="🏥",
    layout="wide",
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
PROJECT_DIR = Path(__file__).parent
CASES_DIR = PROJECT_DIR / "cases"
BOARD_NOTE_PATH = PROJECT_DIR / "board_note.md"
ROOM_FILE = PROJECT_DIR / ".tumorboard_room"

SPECIALIST_STEPS = [
    ("Radiologist", "Analyzing imaging and clinical staging..."),
    ("Pathologist", "Reviewing histology and biomarkers..."),
    ("Medical Oncologist", "Evaluating systemic therapy options..."),
    ("Surgeon", "Assessing resectability..."),
    ("Safety Officer", "Screening for red flags..."),
    ("Compiling", "Generating recommendation and board note..."),
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def load_config():
    from tumorboard.config import TumorBoardConfig
    return TumorBoardConfig.load(PROJECT_DIR / "tumorboard.yaml")


def load_case(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def list_cases() -> list[Path]:
    return sorted(CASES_DIR.glob("*.json"))


def _set_api_keys():
    """Push sidebar API keys into env so adapters pick them up."""
    keys = {
        "AIMLAPI_API_KEY": st.session_state.get("key_aimlapi", ""),
        "OPENAI_API_KEY": st.session_state.get("key_openai", ""),
        "ANTHROPIC_API_KEY": st.session_state.get("key_anthropic", ""),
    }
    for k, v in keys.items():
        if v:
            os.environ[k] = v


def _keys_provided() -> bool:
    """Check that all required API keys are available (env or sidebar)."""
    return all([
        os.environ.get("AIMLAPI_API_KEY") or st.session_state.get("key_aimlapi"),
        os.environ.get("OPENAI_API_KEY") or st.session_state.get("key_openai"),
        os.environ.get("ANTHROPIC_API_KEY") or st.session_state.get("key_anthropic"),
    ])


def run_pipeline_with_agents(case_path: Path) -> str:
    """Start agents, run the kickoff pipeline, then stop agents."""
    from tumorboard.orchestration.kickoff import present_case
    from tumorboard.orchestration.runner import run_agent
    from tumorboard.roster import ROSTER

    _set_api_keys()
    cfg = load_config()

    async def _run():
        runnable = [s for s in ROSTER if s.runnable]
        agent_tasks = []
        for spec in runnable:
            agent_tasks.append(
                asyncio.create_task(run_agent(cfg, PROJECT_DIR, spec.key))
            )
            await asyncio.sleep(0.75)

        # Give agents a moment to connect
        await asyncio.sleep(3)

        try:
            room_id = await present_case(cfg, PROJECT_DIR, case_path)
        finally:
            # Cancel all agent tasks (they auto-stop on human_signoff too)
            for t in agent_tasks:
                t.cancel()
            await asyncio.gather(*agent_tasks, return_exceptions=True)

        return room_id

    return asyncio.run(_run())


def run_export() -> str:
    """Export the board note and return its content."""
    from tumorboard.export import export_note
    _set_api_keys()
    cfg = load_config()
    asyncio.run(export_note(cfg, PROJECT_DIR, BOARD_NOTE_PATH))
    return BOARD_NOTE_PATH.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Custom CSS
# ---------------------------------------------------------------------------
st.markdown("""
<style>
    .case-card {
        background: #f8f9fa;
        border: 1px solid #dee2e6;
        border-radius: 8px;
        padding: 1.2rem;
        margin-bottom: 1rem;
    }
    .case-card h4 { margin-top: 0; color: #2c3e50; }
    .step-active { color: #0066cc; font-weight: bold; }
    .step-done { color: #28a745; }
    .step-pending { color: #6c757d; }
    .board-note {
        background: white;
        border: 1px solid #dee2e6;
        border-radius: 8px;
        padding: 1.5rem;
    }
    div[data-testid="stSidebar"] { background: #f0f4f8; }
</style>
""", unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------
if "pipeline_state" not in st.session_state:
    st.session_state.pipeline_state = "idle"  # idle | running | done | error
if "board_note" not in st.session_state:
    st.session_state.board_note = None
if "room_id" not in st.session_state:
    st.session_state.room_id = None
if "selected_case" not in st.session_state:
    st.session_state.selected_case = None

# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------
with st.sidebar:
    st.title("AI Tumor Board")
    st.caption("Multi-agent clinical decision support on Band")

    st.divider()

    # --- API Key inputs ---
    st.subheader("API Keys")
    st.caption("Keys are used in-memory only and never stored.")

    # Pre-fill from env if available
    st.text_input(
        "AI/ML API Key",
        value=os.environ.get("AIMLAPI_API_KEY", ""),
        type="password",
        key="key_aimlapi",
        help="For Radiologist, MedicalOncologist, Surgeon (gpt-4.1 / qwen3-32b)",
    )
    st.text_input(
        "OpenAI API Key",
        value=os.environ.get("OPENAI_API_KEY", ""),
        type="password",
        key="key_openai",
        help="For SafetyOfficer (gpt-4.1 via Codex adapter)",
    )
    st.text_input(
        "Anthropic API Key",
        value=os.environ.get("ANTHROPIC_API_KEY", ""),
        type="password",
        key="key_anthropic",
        help="For Pathologist (claude-sonnet-4-6 via Claude SDK)",
    )

    st.divider()

    st.subheader("Board Roster")
    roster_data = {
        "Coordinator": ("Script", "Chair (orchestrator)", "—"),
        "Radiologist": ("gpt-4.1", "Imaging", "AI/ML API"),
        "Pathologist": ("claude-sonnet-4-6", "Histology", "Anthropic"),
        "Med. Oncologist": ("qwen3-32b", "Systemic Tx", "AI/ML API"),
        "Surgeon": ("gpt-4.1", "Resectability", "AI/ML API"),
        "Safety Officer": ("gpt-4.1", "Safety Gate", "OpenAI (Codex)"),
    }
    for name, (model, role, provider) in roster_data.items():
        st.markdown(f"**{name}** — `{model}`  \n_{role} | {provider}_")

    st.divider()

    # Show previous note if available
    if BOARD_NOTE_PATH.exists() and st.session_state.pipeline_state == "idle":
        if st.button("Load Previous Board Note"):
            st.session_state.board_note = BOARD_NOTE_PATH.read_text(encoding="utf-8")
            st.session_state.pipeline_state = "done"
            st.rerun()

# ---------------------------------------------------------------------------
# Main content
# ---------------------------------------------------------------------------
st.header("Tumor Board Deliberation")

# --- Case selection ---
cases = list_cases()
if not cases:
    st.error("No case files found in `cases/` directory.")
    st.stop()

case_options = {p.stem.replace("_", " ").title(): p for p in cases}
selected_label = st.selectbox("Select a case", list(case_options.keys()))
selected_path = case_options[selected_label]
case_data = load_case(selected_path)

# --- Case brief card ---
col1, col2 = st.columns([2, 1])

with col1:
    st.subheader(f"{case_data['title']} ({case_data['case_id']})")

    tab_summary, tab_imaging, tab_path, tab_details = st.tabs(
        ["Summary", "Imaging", "Pathology", "Details"]
    )

    with tab_summary:
        st.markdown(f"**Patient:** {case_data['demographics']}")
        st.markdown(f"**Primary site:** {case_data['primary_site']}")
        st.markdown(f"**Presentation:** {case_data['presentation']}")
        st.markdown(f"**Performance status:** {case_data.get('performance_status', 'N/A')}")
        st.markdown("**Referring questions:**")
        for q in case_data.get("specific_questions", []):
            st.markdown(f"- {q}")

    with tab_imaging:
        st.markdown(case_data.get("imaging", "_No imaging data._"))

    with tab_path:
        st.markdown(case_data.get("pathology", "_No pathology data._"))

    with tab_details:
        st.markdown(f"**Labs:** {case_data.get('labs', 'N/A')}")
        st.markdown(f"**Comorbidities:** {', '.join(case_data.get('comorbidities', []))}")
        st.markdown(f"**Prior treatment:** {case_data.get('prior_treatment', 'None')}")

with col2:
    st.metric("Patient", case_data["demographics"])
    st.metric("Site", case_data["primary_site"])
    st.metric("ECOG", case_data.get("performance_status", "N/A"))
    comorbidities = case_data.get("comorbidities", [])
    st.metric("Comorbidities", str(len(comorbidities)))

st.divider()

# --- Pipeline control ---
if st.session_state.pipeline_state == "idle":
    if not _keys_provided():
        st.warning("Please provide all three API keys in the sidebar to start.")
    elif st.button("Start Tumor Board", type="primary", use_container_width=True):
        st.session_state.pipeline_state = "running"
        st.session_state.selected_case = selected_path
        st.session_state.board_note = None
        st.rerun()

elif st.session_state.pipeline_state == "running":
    st.info("Tumor board is deliberating... This takes about 90-120 seconds.")

    # Progress display
    progress_bar = st.progress(0)
    status_container = st.container()

    with status_container:
        step_cols = st.columns(len(SPECIALIST_STEPS))
        step_placeholders = []
        for i, (name, _) in enumerate(SPECIALIST_STEPS):
            with step_cols[i]:
                step_placeholders.append(st.empty())
                step_placeholders[-1].markdown(
                    f"<div class='step-pending'>⏳ {name}</div>",
                    unsafe_allow_html=True,
                )

    try:
        import threading

        result = {"room_id": None, "error": None}
        case_to_run = st.session_state.selected_case  # capture before thread

        def _run():
            try:
                result["room_id"] = run_pipeline_with_agents(case_to_run)
            except Exception as e:
                result["error"] = f"{e}\n\n{traceback.format_exc()}"

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()

        # Animate progress while pipeline runs
        for i, (name, desc) in enumerate(SPECIALIST_STEPS):
            step_placeholders[i].markdown(
                f"<div class='step-active'>🔄 {name}</div>",
                unsafe_allow_html=True,
            )
            # Wait proportionally (total ~120s budget spread across steps)
            wait_time = 22 if i < 4 else 12  # specialists take longer
            elapsed = 0
            while elapsed < wait_time and thread.is_alive():
                time.sleep(1)
                elapsed += 1
                progress_bar.progress(
                    min(((i * 18 + elapsed) / 110), 0.95)
                )

            step_placeholders[i].markdown(
                f"<div class='step-done'>✅ {name}</div>",
                unsafe_allow_html=True,
            )

        # Wait for thread to finish if still running
        thread.join(timeout=180)
        progress_bar.progress(1.0)

        if result["error"]:
            st.session_state.pipeline_state = "error"
            st.session_state.pipeline_error = result["error"]
        else:
            st.session_state.room_id = result["room_id"]
            # Export the note
            try:
                st.session_state.board_note = run_export()
                st.session_state.pipeline_state = "done"
            except Exception as e:
                st.session_state.pipeline_state = "error"
                st.session_state.pipeline_error = f"Export error: {e}\n\n{traceback.format_exc()}"

        st.rerun()

    except Exception as e:
        st.session_state.pipeline_state = "error"
        st.error(f"Error: {e}")

elif st.session_state.pipeline_state == "done":
    st.success("Tumor board deliberation complete. Board note ready.")

    if st.button("New Case", use_container_width=True):
        st.session_state.pipeline_state = "idle"
        st.session_state.board_note = None
        st.session_state.room_id = None
        st.rerun()

    if st.session_state.room_id:
        st.caption(f"Room: `{st.session_state.room_id}`")

    st.divider()

    # Render the board note
    if st.session_state.board_note:
        note = st.session_state.board_note

        tab_note, tab_raw = st.tabs(["Board Note", "Raw Markdown"])

        with tab_note:
            st.markdown(note)

        with tab_raw:
            st.code(note, language="markdown")

        # Download button
        st.download_button(
            "Download Board Note",
            data=note,
            file_name="board_note.md",
            mime="text/markdown",
            use_container_width=True,
        )

elif st.session_state.pipeline_state == "error":
    st.error("An error occurred during the pipeline.")
    if st.session_state.get("pipeline_error"):
        with st.expander("Error details", expanded=True):
            st.code(st.session_state.pipeline_error, language="text")
    if st.button("Try Again", use_container_width=True):
        st.session_state.pipeline_state = "idle"
        st.session_state.pipeline_error = None
        st.rerun()
