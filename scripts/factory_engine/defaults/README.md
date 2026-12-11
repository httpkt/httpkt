# Default project settings and documents

`factory.toml` holds the default providers, roles, pipelines, budget and factory settings. A project's
`.ai-factory/factory.toml` is laid over it table by table and must add only `[quality]`, `[workspace]` and
`[classification]`, which the engine cannot know.

The Markdown files are the engine's own versions of the documents a project keeps under `.ai-factory/`. A project that has none of its
own uses these. A project file with the same path, such as `.ai-factory/policies/security.md`, replaces the default
of that one file and nothing else.

They describe how Factory works on any repository. Facts about the project itself (its language, build tool,
architecture, compatibility promises and conventions) belong in the project's `AGENTS.md` and `README.md`, which
these documents point to. A default names no language, build tool or folder layout.
