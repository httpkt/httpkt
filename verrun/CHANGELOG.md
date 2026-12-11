# Changelog

## 0.1.0 (preview, not released yet)

The first version under the name Verrun and as an installable package. Before this the tool was "AI Software Factory" inside the httpkt repository; `docs/MIGRATING.md` says what changed and what does not carry over.

- The command `verrun`, Python 3.11+, standard library only.
- `verrun init` proposes build and test settings for Maven projects and for Python projects tested with `unittest`, written only after a yes at a terminal.
- Fast and Standard pipelines, hard model-call budgets, executed RED and GREEN checks, independent reviews, approvals bound to the exact scope and candidate, checkpoints, local commits on `verrun/<ID>`. No merge, no push, no API keys.
