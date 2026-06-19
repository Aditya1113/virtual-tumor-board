# Architecture

## Design goal

Make the *collaboration* the product. The interesting behaviour — specialist
opinions, the safety veto, dissent capture — happens between agents inside a
Band room, where it is observable and auditable. The Python in this repo is
deliberately thin: it registers agents, opens a room, presents a case, and
orchestrates turn-taking. Band does the routing, identity, shared context,
and audit.

## Components

```
                         ┌──────────────────────────────────────────────┐
   Human (clinician)     │                 Band room                     │
   Streamlit UI ──────▶  │  shared context · @mention routing · audit    │
   tb case ──────────▶   │                                               │
   tb export ◀────────── │                                               │
                         └──────────────────────────────────────────────┘
                              ▲      ▲      ▲      ▲      ▲
                    Agent.create() one per specialist, each its own
                    framework / model / provider:

                    Radiologist  Pathologist   MedOnc     Surgeon   SafetyOfficer
                    (PydanticAI) (Claude SDK)  (PydanticAI)(PydanticAI)(Codex)
                    gpt-4.1      claude-s-4-6  qwen3-32b   gpt-4.1    gpt-4.1
                    AI/ML API    Anthropic     AI/ML API   AI/ML API  OpenAI

   Coordinator = script-driven (not a running agent — prevents reply loops)
```

Each agent = `Agent.create(adapter, agent_id, api_key, ws_url, rest_url)` then
`agent.run()`. The adapter (`agents/base.py`) wraps the model/framework; the
agent's behaviour is entirely its system prompt (`prompts/`) plus the shared
protocol. The runner watches the room transcript and stops agents once
`human_signoff` is observed.

The Coordinator is **not** a running agent — the kickoff script uses its Band
credentials to send messages and create events directly. This avoids the
Coordinator's LLM replying to specialists and creating loops.

## Cross-framework wiring (3 frameworks, 3 providers)

`agents/base.py:build_adapter()` maps a framework name to a Band adapter:

| `framework` | Band adapter | Provider | Model | Used by |
|---|---|---|---|---|
| `claude_sdk` | `ClaudeSDKAdapter` | Anthropic | `claude-sonnet-4-6` | Pathologist |
| `codex` | `CodexAdapter` | OpenAI | `gpt-4.1` | Safety Officer |
| `aimlapi` | `PydanticAIAdapter` | AI/ML API | `gpt-4.1` / `qwen3-32b` | Radiologist, MedOnc, Surgeon |

Three different Band adapters, three different providers, multiple models — all
collaborating in one room. The Safety Officer deliberately runs on a different
framework and provider from the specialists it reviews, decorrelating blind
spots (the cross-framework argument made concrete).

`aimlapi` uses the OpenAI-compatible chat-completions API, so adding another
provider (Featherless, Together, Groq) is just another entry in
`tumorboard.yaml` under `providers:` — no new code.

## The wire protocol (`protocol.py`)

Agents talk in normal chat for the humans, and embed exactly one fenced JSON
block per structured contribution for the machines:

| Block tag | Model | Posted by |
|---|---|---|
| `tumorboard:case` | `CaseBrief` | kickoff script |
| `tumorboard:phase` | `Phase` enum | kickoff script |
| `tumorboard:opinion` | `SpecialistOpinion` | each specialist |
| `tumorboard:safety` | `SafetyVerdict` | Safety Officer |
| `tumorboard:recommendation` | `BoardRecommendation` | kickoff script |

Because every contribution is in the transcript as a typed block, the entire
deliberation is reconstructable — that's what `export.py` does to produce the
Tumor Board Note. No separate database; the room is the system of record.

### Parser robustness

The protocol parser handles two edge cases from real model output:

1. **Unfenced blocks** — some models omit the triple-backtick fences.
   `_UNFENCED_RE` catches `tumorboard:opinion\n{...}` without fences.
2. **Truncated blocks** — models hitting token limits produce unclosed ``` blocks.
   Export extracts blocks per-message (not from concatenated text) to prevent
   unclosed fences from consuming later blocks.

Opinions are deduplicated by role (first valid per role wins).

## Deliberation sequence

```
intake       Kickoff script opens a Band room and posts CaseBrief.

review       Script invites one specialist at a time via add_participant.
             Each is @mentioned, gets one turn to post a SpecialistOpinion
             block, then is removed before the next is invited.

             If a specialist responds without the structured block, the
             script sends a nudge asking for just the JSON block and waits
             for a second message (nudge-retry mechanism).

safety_gate  Script sends case summary to SafetyOfficer requesting verdict.
             SafetyOfficer returns a SafetyVerdict:
               clear      → proceed to human sign-off
               needs_info → obtain listed data first
               escalate   → BLOCK autonomous consensus; go to human now

             Same nudge-retry if the safety block is missing.

recommendation  Script posts BoardRecommendation + human_signoff phase
                directly as task events (not LLM-generated):
                  consensus_recommendation + supporting_opinions
                  + recorded_dissent + safety_verdict + open_questions
                  requires_human_review = true, human_signoff = null

human_signoff  Returned to the human. Only the human fills human_signoff.
```

## Key design decisions

**Script-driven orchestration, not LLM coordination.** The kickoff script
handles all sequencing — inviting, polling, removing, safety gate, compilation.
Models just analyze data and provide opinions. This is more reliable than
having an LLM coordinate multi-step turns, especially with smaller models
like qwen3-32b.

**The safety gate runs on a different framework and provider — and can veto.**
The Safety Officer runs on CodexAdapter (OpenAI) while the specialists it
reviews run on PydanticAIAdapter (AI/ML API) and ClaudeSDKAdapter (Anthropic).
Its hard `escalate` veto enforces separation of duties: the agents that assess
a case cannot rubber-stamp it.

**Invite-respond-remove pattern.** Each specialist is added to the room,
@mentioned, polled for a reply via the context API, then removed. This prevents
cross-specialist chatter loops (models ignoring "do not mention" instructions)
and ensures clean one-opinion-per-specialist output.

**Nudge-retry for structured output.** After each specialist responds, the
script checks if the response contains the required structured block. If
missing, it sends a targeted nudge asking for just the JSON block. This
handles models (especially smaller ones) that provide good prose analysis
but skip the structured format.

**Dissent is a first-class output.** `recorded_dissent` is mandatory whenever a
specialist logged a disagreement. A board that hides minority views is worse
than no board; the schema makes hiding them impossible.

**Nothing closes autonomously.** `BoardRecommendation.requires_human_review`
defaults to `true` and `human_signoff` starts `null`. The pipeline's terminal
state is "waiting for a human," by construction.

## Interactive Streamlit UI

The app (`app.py`) provides a one-click demo experience:

1. User pastes API keys in the sidebar (in-memory only, never stored)
2. Selects a case from the library (4 synthetic cancer types)
3. Clicks "Start Tumor Board" — agents start automatically in background
4. Progress animation shows each specialist step
5. Board note rendered with formatted/raw tabs + download button

No separate `tb run` needed — the app manages agent lifecycle internally.

## Project layout

```
app.py                        # Streamlit interactive demo UI
tumorboard.yaml               # config (Band URLs, provider settings)
agent_config.yaml             # Band agent credentials (from tb register)
cases/                        # synthetic case files (JSON)
  case_001_nsclc.json         # Stage III NSCLC
  case_002_breast.json        # Triple-negative breast cancer
  case_003_colorectal.json    # Colorectal with liver metastases
  case_004_pancreatic.json    # Borderline resectable pancreatic
src/tumorboard/
  models.py                   # typed schemas (CaseBrief, SpecialistOpinion, ...)
  protocol.py                 # wire format (fenced JSON blocks + phase)
  roster.py                   # agent roster (roles, models, frameworks)
  config.py                   # Band URLs, model overrides, credentials
  export.py                   # transcript → auditable Tumor Board Note
  cli.py                      # tb register | run | case | export | roster
  agents/base.py              # adapter factory (Claude SDK, Codex, PydanticAI)
  orchestration/
    kickoff.py                # pipeline orchestration (invite, poll, nudge, compile)
    runner.py                 # per-agent runtime with auto-stop
    register.py               # one-time agent registration on Band
  prompts/                    # role system prompts + shared specialist protocol
```
