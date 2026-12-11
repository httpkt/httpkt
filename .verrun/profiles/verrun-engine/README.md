# Profile: Verrun working on its own engine

A task on Verrun's own Python code runs with two folders and never in this checkout:

- **The stable engine**: a separate, committed checkout of Verrun that is not edited while the task runs. Its
  code, prompts, policy modules and unittest runner are what executes the task.
- **The candidate**: a small Git repository of its own. It holds a copy of the Verrun checkout in `engine/` and
  this profile as its `.verrun/`. The task changes files under `engine/verrun/` only.

The candidate is a repository of its own because the Verrun tests use the checkout's `.verrun` (the httpkt
profile) as their example project. Inside `engine/` that folder stays as it is.

```bash
SHA=<the Verrun commit to work on>
git clone <verrun repository> ~/git/verrun-engine-stable && git -C ~/git/verrun-engine-stable checkout --detach $SHA
mkdir -p ~/git/verrun-selfhost/engine && cd ~/git/verrun-selfhost && git init -q -b main
git -C ~/git/verrun-engine-stable archive $SHA | tar -x -C engine
cp -R engine/.verrun/profiles/verrun-engine .verrun && rm .verrun/README.md
printf 'build/\n__pycache__/\n' > .gitignore
printf '/local/\n/verrun.local.toml\n' > .verrun/.gitignore
git add -A && git commit -qm "Verrun $SHA with the Verrun-engine profile"
~/git/verrun-engine-stable/verrun doctor      # no model call
```

A finished task is a commit on `verrun/ID` in the candidate. It goes back to the Verrun repository as a patch
with the `engine/` folder stripped:

```bash
git -C ~/git/verrun-selfhost format-patch -1 --stdout verrun/F001 | git -C <verrun repository> am -p2
```
