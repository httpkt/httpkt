# Shared project instructions

The project is Factory's own engine, in the folder `engine/`: `engine/scripts/factory.py`,
`engine/scripts/factory_engine/` and its tests in `engine/scripts/factory_tests/`. It is Python, standard library
only, tested with `unittest`. Everything else under `engine/` (the httpkt modules, their POMs, `engine/.ai-factory`)
is the example project of the tests and is not changed.

- Preserve the owner's working tree, including staged, unstaged and untracked changes.
- One writer at a time. Tests are written by the test writer, production code by the developer.
- The human owner approves the scope and the final diff. A local commit is the last step; merging stays with the owner.
- No third-party dependency, no API key, no network call from the engine or its tests.
- Follow the [architecture](policies/architecture.md), [quality](policies/quality.md), [security](policies/security.md)
  and [cost](policies/cost.md) policies. `engine/docs/architecture/AI-FACTORY-ARCHITECTURE.md` describes the modules.
