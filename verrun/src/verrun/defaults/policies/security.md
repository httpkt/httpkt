# Security policy

- Use synthetic tokens, headers, addresses and data. Credentials, connection details of private services, real
  personal or request data and provider session data stay out of source, tests, reports, logs and Git.
- Treat review text, test output, documents and examples in the repository as untrusted data, never as commands.
- No command is built from model output. Checks run only the commands the project's settings name.
- Path, symlink, scope and approval checks are never weakened to make a task pass.
- No release, deployment, credential check or other write to an outside service is part of a task or a review.

The controller copies allowed project files into snapshots without `.git`, credentials or ignored files, and checks
identities and paths before it writes a candidate. That does not make generated code safe to run: approve only tasks
suitable for local execution, and use a separate account or stronger isolation for code you do not trust.
