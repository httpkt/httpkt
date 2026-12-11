# Architecture policy

Follow the architecture, module boundaries, compatibility targets and dependency rules the repository documents in
`AGENTS.md`, `README.md` and the documents they point to. When documentation and code disagree, the current source
and build configuration decide; report the drift.

Keep a change in proportion to the project's size and style. Reuse what is already there rather than add layers,
modules or runtime dependencies; those need an explicit owner decision. Keep public interfaces and the
compatibility the project promises unless the approved specification changes them, and judge an intended change
of behavior separately from source or binary compatibility.
