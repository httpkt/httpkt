# Profile: Factory working on its own engine

A task on Factory's own Python code runs with two folders and never in this checkout:

- **The stable engine**: a separate, committed checkout of Factory that is not edited while the task runs. Its
  code, prompts, policy modules and unittest runner are what executes the task.
- **The candidate**: a small Git repository of its own. It holds a copy of the Factory checkout in `engine/` and
  this profile as its `.ai-factory/`. The task changes files under `engine/scripts/` only.

The candidate is a repository of its own because the Factory tests use the checkout's `.ai-factory` (the httpkt
profile) as their example project. Inside `engine/` that folder stays as it is.

```bash
SHA=<the Factory commit to work on>
git clone <factory repository> ~/git/factory-engine-stable && git -C ~/git/factory-engine-stable checkout --detach $SHA
mkdir -p ~/git/factory-selfhost/engine && cd ~/git/factory-selfhost && git init -q -b main
git -C ~/git/factory-engine-stable archive $SHA | tar -x -C engine
cp -R engine/.ai-factory/profiles/factory-engine .ai-factory && rm .ai-factory/README.md
printf 'build/\n__pycache__/\n' > .gitignore
printf '/local/\n/factory.local.toml\n' > .ai-factory/.gitignore
git add -A && git commit -qm "Factory $SHA with the Factory-engine profile"
~/git/factory-engine-stable/factory doctor      # no model call
```

A finished task is a commit on `factory/ID` in the candidate. It goes back to the Factory repository as a patch
with the `engine/` folder stripped:

```bash
git -C ~/git/factory-selfhost format-patch -1 --stdout factory/F001 | git -C <factory repository> am -p2
```
