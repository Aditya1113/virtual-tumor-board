# Architecture

## Design goal

Make the *collaboration* the product. The interesting behaviour — recruitment,
disagreement, the safety veto, dissent capture — happens between agents inside a
Band room, where it is observable and auditable. The Python in this repo is
deliberately thin: it registers agents, opens a room, presents a case, and keeps
each agent's connection alive. Band does the routing, identity, shared context,
and audit.

## Components

```
                         ┌──────────────────────────────────────────────┐
   Human (clinician)     │                 Band room                     │
   tb case ───────────▶  │  shared context · @mention routing · audit    │
   tb export ◀────────── │                                               │
                         └──────────────────────────────────────────────┘
                              ▲      ▲      ▲      ▲      ▲      ▲
                    Agent.create() one per board member, each its own
                    process / container / framework / model:
   Coordinator  Radiologist  Pathologist   Oncologist  Surgeon   SafetyOfficer
    (Claude)     (Claude)    (AI/ML API)    (Claude)   (Codex)   (Featherless)
```

Each agent = `Agent.create(adapter, agent_id, api_key, ws_url, rest_url)` then
`agent.run()`. The adapter (`agents/base.py`) wraps the model/framework; the
agent's behaviour is entirely its system prompt (`prompts/`) plus the shared
protocol. The local runner watches the room transcript and stops agents once
`human_signoff` is observed, unless started with `--keep-alive`.

## The wire protocol (`protocol.py`)

Agents talk in normal chat for the humans, and embed exactly one fenced JSON
block per structured contribution for the machines:

| Block tag | Model | Posted by |
|---|---|---|
| `tumorboard:case` | `CaseBrief` | human (kickoff) |
| `tumorboard:phase` | `Phase` enum | Coordinator |
| `tumorboard:opinion` | `SpecialistOpinion` | each specialist |
| `tumorboard:safety` | `SafetyVerdict` | Safety Officer |
| `tumorboard:recommendation` | `BoardRecommendation` | Coordinator |

Because every contribution is in the transcript as a typed block, the entire
deliberation is reconstructable after the fact — that's what `export.py` does to
produce the Tumor Board Note. No separate database is needed for the audit
trail; the room is the system of record.

## Deliberation sequence

```
intake       `tb case` opens the Band room as Coordinator and posts CaseBrief.

review       `tb case` invites one specialist at a time. Each is @mentioned,
             gets one turn to post a SpecialistOpinion block, then is removed
             from the room before the next specialist is invited.

discussion   Held positions are NOT dropped — they become recorded dissent.
             Cross-specialist chatter is intentionally avoided in the live
             room because small models may ignore "do not mention" instructions.

safety_gate  Coordinator sends a draft consensus to @SafetyOfficer.
             SafetyOfficer (different model) returns a SafetyVerdict:
               clear      → proceed to consensus
               needs_info → obtain listed data first
               escalate   → BLOCK autonomous consensus; go to human now

consensus    Coordinator compiles a BoardRecommendation:
               consensus_recommendation + supporting_opinions
               + recorded_dissent (mandatory if any disagreement existed)
               + safety_verdict + open_questions
               requires_human_review = true, human_signoff = null

human_signoff  Returned to the human. Only the human fills human_signoff.
```

## Key design decisions

**Lazy recruitment over a fixed roster.** The Coordinator discovers and invites
specialists at runtime by `role=` token (the same pattern Codeband uses). This
exercises Band's discovery/consent layer and means a case that doesn't need a
surgeon simply doesn't get one — the team is formed per case.

**The safety gate runs on an independent open-weight model — and can veto.**
The Safety Officer runs a different framework (Pydantic AI) on a different
provider (Featherless) on an open-weight model, sharing no vendor with any
specialist it reviews. That decorrelates failure modes (the cross-framework
argument made concrete) and removes the conflict of interest of a gate that
shares a model with the work it checks. Its hard `escalate` veto enforces
separation of duties: the agents that assess a case cannot rubber-stamp it.

**Dissent is a first-class output.** `recorded_dissent` is mandatory whenever a
specialist logged a disagreement. A board that hides minority views is worse
than no board; the schema makes hiding them impossible.

**Nothing closes autonomously.** `BoardRecommendation.requires_human_review`
defaults to `true` and `human_signoff` starts `null`. The pipeline's terminal
state is "waiting for a human," by construction.

## Cross-framework / cross-provider wiring

`agents/base.py:build_adapter()` is the single place that maps a framework name
to a Band adapter. It implements four backends across three frameworks:

| `framework` | Band adapter | Provider | Used by |
|---|---|---|---|
| `claude_sdk` | Claude SDK adapter | Anthropic | Coordinator, Radiologist, Oncologist |
| `codex` | Codex adapter | OpenAI | Surgeon |
| `aimlapi` | Pydantic AI adapter | AI/ML API (`api.aimlapi.com/v1`) | Pathologist |
| `featherless` | Pydantic AI adapter | Featherless (`api.featherless.ai/v1`) | Safety Officer |

`aimlapi` and `featherless` are both OpenAI-compatible, so they share one code
path: build a Pydantic AI `Agent` with `OpenAIChatModel(model,
provider=OpenAIProvider(base_url=..., api_key=...))` and hand it to Band's
`PydanticAIAdapter`. Provider base URLs and key env-vars live in
`tumorboard.yaml` under `providers:` and resolve at build time. Adding a fifth
provider (Together, Groq, OpenRouter, …) is just another entry there — no new
code, since they're all OpenAI-compatible.

> Verify the `PydanticAIAdapter` constructor kwarg against the current
> [Band Pydantic AI tutorial](https://docs.band.ai/integrations/sdks/tutorials/pydantic-ai)
> — it's the one SDK call in the new path that wasn't cross-checked against a
> shipped reference implementation. It's isolated to a single line in
> `agents/base.py:_openai_compatible_adapter()`.

## What's intentionally out of scope (next steps)

- A watchdog agent that nudges stalled participants (Codeband ships one; the
  reconnect loop here is the minimal version).
- Rendering the note to PDF/DOCX for distribution.
- Retrieval of real guideline text per specialty (kept out so the demo never
  fabricates citations; prompts reference guideline *categories*, not specifics).
- Persisting room IDs per case for parallel boards (today: one active room).
