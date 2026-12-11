# Default project settings and documents

`verrun.toml` holds the default providers, roles, pipelines, budget and Verrun settings. A project's
`.verrun/verrun.toml` is laid over it table by table and must add only `[quality]`, `[workspace]` and
`[classification]`, which the engine cannot know.

The Markdown files are the engine's own versions of the documents a project keeps under `.verrun/`. A project that has none of its
own uses these. A project file with the same path, such as `.verrun/policies/security.md`, replaces the default
of that one file and nothing else.

They describe how Verrun works on any repository. Facts about the project itself (its language, build tool,
architecture, compatibility promises and conventions) belong in the project's `AGENTS.md` and `README.md`, which
these documents point to. A default names no language, build tool or folder layout.
