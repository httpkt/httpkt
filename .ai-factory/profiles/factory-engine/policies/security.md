# Security policy

- No credentials, tokens, API keys or real personal data in source, tests, reports or logs.
- Path, symlink and scope checks are never weakened to make a test pass.
- No command is built from model output. Checks run only what `factory.toml` names.
