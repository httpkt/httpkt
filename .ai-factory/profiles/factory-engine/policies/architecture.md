# Architecture policy

- Exactly two pipelines, Fast and Standard. No plugin framework, database, service or further orchestration layer.
- `core.py`, `providers.py`, `quality.py`, `intake.py`, `rules.py`, `classification.py` and `unittest_junit.py` are
  guarded: a change there changes what an approval is bound to. Keep such a change as small as the task needs.
- Build and test commands come from the project's `factory.toml`. The engine never runs a command a model wrote.
- The engine names no language, build tool or folder layout of a project. Such facts come from settings.
- `unittest_junit.py` stays one standard-library file that imports nothing from the engine.
