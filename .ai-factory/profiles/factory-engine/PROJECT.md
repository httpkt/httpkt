# Shared project instructions

The project is Factory's own engine: `scripts/factory.py`, `scripts/factory_engine/` and its tests in
`scripts/factory_tests/`. It is Python, standard library only, tested with `unittest`. The httpkt modules, their
POMs and `.ai-factory/factory.toml` of the httpkt profile are fixtures to the tests and are not changed.

- Preserve the owner's working tree, including staged, unstaged and untracked changes.
- One writer at a time. Tests are written by the test writer, production code by the developer.
- The human owner approves the scope and the final diff. A local commit is the last step; merging stays with the owner.
- No third-party dependency, no API key, no network call from the engine or its tests.
- Follow the [architecture](policies/architecture.md), [quality](policies/quality.md), [security](policies/security.md)
  and [cost](policies/cost.md) policies. `docs/architecture/AI-FACTORY-ARCHITECTURE.md` describes the modules.
