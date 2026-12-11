# Moving a repository from Factory to Verrun

Verrun was developed as "AI Software Factory" inside the httpkt repository and renamed once, in 0.1.0. Nothing is read under the old names, and nothing is converted behind your back: in a repository that still has `.ai-factory/`, every Verrun command stops, says so and changes nothing.

## What changed

| Before | Now |
| --- | --- |
| `./factory`, started from a checkout of httpkt | `verrun`, an installed command |
| `.ai-factory/` | `.verrun/` |
| `factory.toml`, `factory.local.toml` | `verrun.toml`, `verrun.local.toml` |
| the table `[factory]` in both files | `[verrun]` |
| task branches `factory/F001` | `verrun/F001` |
| commit trailers `Factory-Task`, `Factory-Candidate` | `Verrun-Task`, `Verrun-Candidate` |
| worktrees in `../<repository>-factory/<ID>` | `../<repository>-verrun/<ID>` |
| `FACTORY_THEME` | `VERRUN_THEME` |

## What does not carry over

Approvals and open tasks. An approval is bound to a hash of the rules that produced it: the guarded engine modules, the prompts and the settings. All three changed with the rename, so no earlier approval matches. Verrun does not reinterpret them. Before you move:

1. Finish or cancel every open task with the Factory checkout that started it (`./factory status` lists them).
2. Merge or delete the `factory/F…` branches you care about. They are ordinary Git branches and stay as they are; Verrun does not look for them.

Task history under `.ai-factory/local/` is local and ignored by Git. It moves with the folder and stays readable as files, but Verrun treats its tasks as made under other rules.

## The move

```sh
git mv .ai-factory .verrun
git mv .verrun/factory.toml .verrun/verrun.toml
mv .verrun/factory.local.toml .verrun/verrun.local.toml    # if you have one; it is not tracked
```

Then, in `verrun.toml` and `verrun.local.toml`: rename the table `[factory]` (and `[factory.context_budgets]`) to `[verrun]`, and every `.ai-factory` to `.verrun`. In `.verrun/.gitignore`: `/factory.local.toml` becomes `/verrun.local.toml`. Run `verrun doctor` and commit.

The httpkt repository itself was moved this way in the commit that introduced the package.
