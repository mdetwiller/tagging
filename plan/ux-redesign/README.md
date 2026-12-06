# UX redesign handoff

Everything a coding agent needs to implement the Tagging UX redesign. Read in this order:

| File | What it is | When to read |
|---|---|---|
| `design.md` | The spec: why, goals and anti-goals, ranked flows, each screen, shared components, decisions, phases, open items. | First, in full. It wins over everything else here. |
| `prototype.html` | Clickable wireframe of all four screens (Getting started, Reviewing, Check for drift open, Tagged). Open it in a browser; nothing is saved and highlight text is made up. | Next, beside `design.md`, to see layout and behaviour. |
| `backend-impact.md` | For each decision: what the backend already supports, the smallest change needed, and which items need the researcher's answer first (migrations, paid calls, config). | Before planning any phase that touches the backend. |
| `implementation-plan.md` | Task-by-task build plan: 18 tasks (11 backend, TDD; 7 frontend, checked in the browser), each with files, interfaces, tests and a commit. | When you start building; follow it in order. |
| `decision-log.md` | The working notes from the design conversation: the original flow survey, the researcher's feedback, and every decision with its reason. | When a decision in `design.md` needs its why. |

Also read, as for any change in this repo: `../../CLAUDE.md` (rules), `../design.md` (the
app's existing spec) and `../../GLOSSARY.md` (verdict, disagreement, outlier, correction, …).

## Before you start

- Build method (chosen by the researcher, 2026-12-06): **subagent-driven**. Use the
  superpowers:subagent-driven-development skill: a fresh implementer subagent per task in
  `implementation-plan.md`, a fresh reviewer after each task before the next starts, and a
  whole-branch review at the end.

- Work on a branch. Never push, open a PR or merge without the researcher asking.
- Stop and ask before any new or changed column on an existing table (the edge-case flag is the
  known one), and before triggering any paid call (Jev runs, drift drafts, proposal scores,
  embeddings).
- Ship in the phases listed in `design.md` section 8; each phase should leave the app working.
- Update `../../CLAUDE.md` in the same commit as any change to the behaviour it describes (for
  example the "Done reviewing" rename and the session-end rule in its Pointers section).
