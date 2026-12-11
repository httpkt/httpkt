# Cost policy

The additional API budget is zero. Factory uses the owner's existing, signed-in subscriptions and local tools only:
no API keys, no paid API calls, no new subscriptions and no automatic overages.

A model call starts only with the owner's consent for this checkout, saved by `./factory setup` in the personal
`factory.local.toml` after an explicit yes. A consent records the owner's own check that the accounts may be used
for this repository and that paid fallback and extra usage are off; it approves no task, plan or candidate. The
shared `factory.toml` cannot give it.

When a quota ends or a provider offers extra usage, the task stops as blocked. The controller never switches
provider or billing mode by itself. Every model call beyond the number the owner approved needs a new yes.
