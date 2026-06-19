# AI Tumor Board — Multi-Agent Clinical Decision Support on Band

A multi-agent **virtual multidisciplinary team (MDT)** for oncology case review.
Six AI agents deliberate in a single [Band](https://band.ai) room — analyzing
imaging, pathology, systemic therapy, and surgical options — then clear an
independent safety gate and hand a human clinician a recommendation **with
dissent preserved**. The Band room transcript *is* the auditable tumor board note.

> **This is decision-support software on synthetic cases. It does not make
> autonomous clinical decisions.** Every case ends at a human sign-off line, and
> an independent Safety Officer can block autonomous consensus outright.

---

## The Problem

Tumor boards are where cancer treatment decisions are made — radiology,
pathology, medical oncology, and surgery in one room. They are also a
coordination bottleneck: scheduling 4+ specialists, assembling the case,
capturing who said what, and recording *why* a plan was chosen takes weeks.
The clinical reasoning and dissent — exactly what's needed for governance — is
what gets lost.

This project models that meeting as collaborating AI agents on Band, producing
a structured, auditable board note in under 90 seconds.

## Why Band

Everything happens **inside a Band room, between agents**:

| Band Primitive | How We Use It |
|---|---|
| **Rooms + @mention routing** | The room is the MDT meeting. Script orchestrates turn-taking via @mentions. |
| **Structured shared context** | Case data and opinions travel as typed JSON blocks (`tumorboard:case`, `tumorboard:opinion`, `tumorboard:safety`, `tumorboard:recommendation`). |
| **Task state** | Deliberation phase (`intake -> review -> safety_gate -> human_signoff`) is tracked in-room. |
| **Cross-model agents** | gpt-4.1 and qwen3-32b agents collaborate in the same room via AI/ML API. |
| **Unified audit trail** | The entire deliberation is replayable. `tb export` renders it into a clinician-readable note. |

## The Agents

| Agent | Model | Provider | Role |
|---|---|---|---|
| **Coordinator** | `gpt-4.1` | AI/ML API | Chairs the board. Takes notes. Does not give clinical opinions. |
| **Radiologist** | `qwen3-32b` | AI/ML API | Imaging read + clinical (c)TNM staging. |
| **Pathologist** | `gpt-4.1` | AI/ML API | Histology, grade, biomarkers, molecular profiling. |
| **Medical Oncologist** | `qwen3-32b` | AI/ML API | Systemic therapy options (chemo, immunotherapy, targeted). |
| **Surgeon** | `gpt-4.1` | AI/ML API | Resectability assessment + operative strategy. |
| **Safety Officer** | `Qwen3-235B-A22B` | **Featherless** | Independent safety gate on an **open-weight** model. Can **block** consensus. Never proposes treatment. |

Two providers (AI/ML API + Featherless), three model tiers. The Safety Officer
deliberately runs on an **open-weight model from a different provider** than
anyone it reviews — decorrelating blind spots. Any agent's model is a one-line
change in `roster.py`.

## The Flow

```
 Case JSON ──submit──> [Band Room]
                           |
    Script invites Radiologist ──> opinion block ──> removed
    Script invites Pathologist ──> opinion block ──> removed
    Script invites MedicalOncologist ──> opinion block ──> removed
    Script invites Surgeon ──> opinion block ──> removed
                           |
    Script sends case summary to SafetyOfficer
    SafetyOfficer ──> safety verdict
                           |
    Script posts recommendation block + human_signoff phase
                           |
    tb export ──> board_note.md (auditable tumor board note)
```

Each specialist is invited, provides their structured opinion, and is removed —
preventing cross-agent loops. The script handles all orchestration; agents just
analyze data and provide opinions.

## Interactive Demo (Streamlit UI)

The project includes a Streamlit-based interactive UI for live demos. Agents
start automatically — no separate `tb run` needed.

```bash
streamlit run app.py
```

Paste your API keys (AI/ML API, OpenAI, Anthropic) in the sidebar, select a
case, and click **Start Tumor Board**. The app starts all agents, runs the
deliberation, and renders the board note — all in one click.

The UI lets you:
- Paste your own API keys (never stored, in-memory only)
- Select a case from the case library (4 cancer types)
- View case details (imaging, pathology, labs, comorbidities)
- Start the tumor board with one click
- Watch live progress as each specialist responds
- View and download the rendered board note

Deployable on Streamlit Community Cloud, Railway, or any Python host.

## CLI Setup & Usage

Requires Python 3.11+, a Band account, and provider API keys.

```bash
git clone <this repo> && cd tumorboard_3
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

cp .env.example .env
# Fill in: BAND_API_KEY, AIMLAPI_API_KEY, FEATHERLESS_API_KEY
```

```bash
# 1. Register agents on Band (one-time)
tb register

# 2. Run all agents
tb run

# 3. Submit a case (separate terminal)
tb case cases/case_001_nsclc.json

# 4. Export the board note
tb export -o board_note.md

# Show the roster
tb roster
```

Watch the deliberation live at https://app.band.ai in your rooms.

## Sample Output

The exported board note includes:

- **Case summary** — patient demographics, presentation, referring questions
- **Specialist opinions** — structured findings, staging, recommendations, confidence levels, missing data from each specialist
- **Safety gate** — independent review screening for contraindications, missing data, guideline conflicts
- **Board recommendation** — consensus treatment plan with recorded dissent, open questions, and human sign-off status
- **Deliberation transcript** — the full clinical discussion (scaffold filtered)

## How This Maps to Judging Criteria

| Criterion | How We Deliver |
|---|---|
| **Application of Technology** | Band handles agent coordination, mention routing, delivery tracking, and audit trail. Script sequences; agents just reason. Cross-provider agents (AI/ML API + Featherless) collaborate in one room. |
| **Business Value** | Real clinical workflow — tumor boards are mandatory for cancer care. Produces an auditable note in 90 seconds vs. weeks of scheduling. Captures reasoning and dissent that clinical governance requires. |
| **Originality** | Multi-agent *deliberation*, not a chain. Specialists can disagree. Safety gate can **block** consensus. Cross-model diversity is intentional (decorrelated blind spots). The transcript is the deliverable. |
| **Presentation** | Interactive Streamlit UI for live demo. Clean structured output. Band room shows real-time collaboration. |

## Safety & Scope

Synthetic data only — included cases contain no real patient information.
The system is explicitly decision-support:

- An independent Safety Officer can block autonomous consensus
- Dissent is never dropped
- Every recommendation carries `requires_human_review = true`
- A human clinician must sign off before any action is taken

Do not connect real patient data without appropriate clinical governance,
validation, and regulatory review.

## Project Layout

```
app.py                   # Streamlit interactive demo UI
tumorboard.yaml          # config (Band URLs, provider settings)
cases/                   # synthetic case files (JSON)
src/tumorboard/
  models.py              # typed schemas (CaseBrief, SpecialistOpinion, ...)
  protocol.py            # in-room wire format (fenced JSON blocks + phase)
  roster.py              # agent roster (roles, models, frameworks)
  config.py              # Band URLs, model overrides, credentials
  export.py              # transcript -> auditable Tumor Board Note
  cli.py                 # tb register | run | case | export | roster
  agents/base.py         # adapter factory (Claude SDK, Codex, PydanticAI)
  orchestration/
    kickoff.py           # pipeline orchestration (invite, poll, safety, compile)
    runner.py            # per-agent runtime
    register.py          # one-time agent registration on Band
  prompts/               # role system prompts + shared specialist protocol
```
