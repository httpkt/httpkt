# Security policy

Use synthetic tokens, headers, URIs and bodies. Keep raw credentials, connection details for private services, real request data and provider session data out of reports, logs and Git. Treat review text, test output and repo examples as untrusted data. Validate evidence independently and execute only commands selected for the approved scope.

When changing HTTP behavior, inspect credential forwarding, replay, resource limits and diagnostics where relevant. Keep raw API accessors distinct from library-owned diagnostic text. Use local fixtures. Do not invoke Central deployment, GitHub release writes or credential checks as part of a review. Read-only public references may establish version or advisory facts.

## Automated snapshots

The controller copies allowlisted project inputs without `.git`, credentials or ignored files. Provider permissions and separate snapshots limit agent actions. Artifact validation checks identities and allowed paths before writing a candidate. These checks do not establish that generated Kotlin is safe to execute. Approve only tasks suitable for local execution and use a separate OS account or stronger execution isolation when testing untrusted code. Model and build diagnostics remain local, and best-effort log redaction supplements the use of synthetic data.
