# Releasing Verrun

Nothing here has been published yet. `OWNER` stands for the GitHub organization, which is not decided: on 2026-12-11 `verrun` was free on PyPI and in homebrew-core, but on GitHub the name belongs to a user account.

A release is a tag `v<version>` on `main`. The version is `__version__` in `src/verrun/__init__.py`, and nothing else.

## Before the tag

```sh
python3 -B -m unittest discover -s tests          # the whole suite, fake providers
python3 -m pip install build && python3 -m build   # dist/verrun-<version>-py3-none-any.whl and .tar.gz
python3 -m venv /tmp/verrun-check && /tmp/verrun-check/bin/pip install dist/*.whl
cd /tmp && /tmp/verrun-check/bin/verrun --version  # from outside the source tree
```

CI runs the same on Python 3.11 and the newest Python, on Linux and macOS, and compares the installed files with the source. Check that it is green on the commit you tag. One run with a real provider by someone other than the author should come before `v0.1.0`.

## GitHub release

```sh
git tag -a v0.1.0 -m "Verrun 0.1.0 (preview)"
git push origin v0.1.0
gh release create v0.1.0 dist/verrun-0.1.0-py3-none-any.whl dist/verrun-0.1.0.tar.gz --prerelease --title "Verrun 0.1.0 (preview)" --notes-file CHANGELOG.md
```

From then on these work without PyPI:

```sh
pipx install git+https://github.com/OWNER/verrun@v0.1.0
uv tool install git+https://github.com/OWNER/verrun@v0.1.0
```

## PyPI

Once, by the owner: create the project `verrun` on PyPI with a trusted publisher for this repository (no API token is stored anywhere). Then, per release:

```sh
python3 -m pip install twine
python3 -m twine check dist/*
python3 -m twine upload dist/verrun-0.1.0*      # or a publish workflow using the trusted publisher
pipx install verrun && verrun --version
```

A version on PyPI can never be replaced. A fix is a new version.

## Homebrew tap

Once: create the repository `OWNER/homebrew-tap` and copy `packaging/homebrew/verrun.rb` to `Formula/verrun.rb` in it. Per release:

```sh
shasum -a 256 dist/verrun-0.1.0.tar.gz            # goes into sha256 in the formula; url is the same file on PyPI
brew install --build-from-source ./Formula/verrun.rb && brew test verrun && brew audit --strict verrun
git commit -am "verrun 0.1.0" && git push
brew install OWNER/tap/verrun
```

Until PyPI has the file, `url` can point at the release asset on GitHub instead.

## Not part of a release

APT, Docker images, a server, a database, a GUI or a plugin framework.
