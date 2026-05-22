# PR fix/output-locale-perf-optimizer-full — Tracking

Live tracker for the 5-subagent parallel PR. Updated by the main
agent as each stream lands.

## Streams

| # | Stream | Status | Branch / worktree |
|---|---|---|---|
| 1 | Backtester Output (signal wiring) | pending | — |
| 2 | Backtester Performance (profile + opt) | pending | — |
| 3 | Optimizer Performance (profile + opt) | pending | — |
| 4 | Optimizer Output (trial table + heatmap + replay-best) | pending | — |
| 5 | Optimizer Input (locale + range-editor polish) | pending | — |

## Sequence

- **Wave 1 (parallel):** Streams 1, 4, 5 + Stream 2 profile-only.
- **Wave 2:** Stream 2 implements opts from its profile.
- **Wave 3:** Stream 3 profiles + opts (after Stream 2 lands so it
  inherits the post-engine baseline).
- **Wave 4:** Cross-review between 2 and 3 (byte-identical Trade-
  Count + final-Cash gate).
- **Integration test:** main agent runs the full smoke suite + GUI
  manual checklist.

This file is rewritten as the PR progresses and is removed in the
final integration commit.
