# Quality policy

- Every fixed defect gets a regression test that fails on the old code with an assertion and passes on the new.
- Tests assert observable behavior, not the shape of the implementation, and stay local and deterministic: no
  real network service, no real credentials, no model call.
- The checks the project configures in `.ai-factory/factory.toml` decide whether a candidate passes. A check that
  was blocked or skipped is reported as exactly that, never as a pass, and a run of zero tests proves nothing.
- `git diff --check` is clean.
- Reviews by models supplement source evidence and executed checks; they never replace them.
