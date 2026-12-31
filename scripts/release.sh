#!/usr/bin/env bash
# Releases a version of httpkt to Maven Central.
#
#   scripts/release.sh 1.0.1             release
#   scripts/release.sh 1.0.1 --dry-run   build and test everything, change nothing
#   scripts/release.sh 1.0.1 --finish    only the last part: wait for Maven Central, then push
#
# It needs a section "## <version> (not released yet)" in CHANGELOG.md: that section gets today's
# date and becomes the GitHub release notes.
#
# It uploads and validates the release but does not publish it: you click "Publish" at
# https://central.sonatype.com/publishing/deployments. A published version can never be changed
# or removed, so that click stays with a human. The script then waits until Maven Central serves
# the version, and only after that pushes master and the tag and creates the GitHub release, so
# the README never points at a version that cannot be downloaded yet. If the wait is interrupted
# or times out (RELEASE_WAIT_SECONDS, default one hour), the release commit and the tag are kept
# locally and "--finish" picks up from there.
#
# Needs, once per machine: a Central Portal token under server id "central" in
# ~/.m2/settings.xml, a GPG key, and the gh CLI logged in.
set -euo pipefail

version="${1:-}"
mode="${2:-}"
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || [[ -n "$mode" && "$mode" != "--dry-run" && "$mode" != "--finish" ]]; then
    echo "Usage: scripts/release.sh <major.minor.patch> [--dry-run | --finish]" >&2
    exit 2
fi
dry_run=""
[[ "$mode" == "--dry-run" ]] && dry_run="yes"
cd "$(git rev-parse --show-toplevel)"

tag="v$version"
next="${version%.*}.$(( ${version##*.} + 1 ))-SNAPSHOT"
step() { printf '\n==> %s\n' "$*"; }
fail() { echo "ERROR: $*" >&2; exit 1; }

# The README records the installable version. A newer local tag may still be unpublished.
readme_version() {
    perl -ne 'print "$1\n" if /Current version: \*\*`([0-9]+\.[0-9]+\.[0-9]+)`\*\*/'
}

# The section of CHANGELOG.md for this version, as the GitHub release notes.
write_release_notes() {
    notes="$(mktemp)"
    awk -v v="$version" '$1 == "##" { on = ($2 == v); next } on' CHANGELOG.md > "$notes"
    [[ -n "$(tr -d '[:space:]' < "$notes")" ]] || fail "the CHANGELOG.md section for $version is empty"
    printf '\n**Full changelog**: https://github.com/httpkt/httpkt/compare/v%s...%s\n' "$previous" "$tag" >> "$notes"
}

central_has() {
    local artifact="$1" extension="$2"
    [[ "$(curl -sI --max-time 15 -o /dev/null -w '%{http_code}' \
        "https://repo.maven.apache.org/maven2/io/github/httpkt/$artifact/$version/$artifact-$version.$extension")" == "200" ]]
}

on_central() {
    central_has httpkt-parent pom &&
        central_has httpkt-core pom && central_has httpkt-core jar &&
        central_has httpkt-dsl pom && central_has httpkt-dsl jar &&
        central_has httpkt-functions pom && central_has httpkt-functions jar
}

# Waits for the version on Maven Central, then makes the release visible on GitHub.
wait_and_push() {
    local timeout="${RELEASE_WAIT_SECONDS:-3600}" started=$SECONDS
    step "Waiting for $version on Maven Central (up to $((timeout / 60)) minutes; publishing usually takes about 15)"
    until on_central; do
        if (( SECONDS - started >= timeout )); then
            cat >&2 <<EOF

ERROR: $version is not on Maven Central after $((timeout / 60)) minutes. Nothing was pushed.
       The release commit and the tag $tag exist locally. Check the deployment at
       https://central.sonatype.com/publishing/deployments and, when it says PUBLISHED, run:
           scripts/release.sh $version --finish
EOF
            exit 3
        fi
        sleep 30
    done
    echo "$version is on Maven Central after $(( (SECONDS - started) / 60 )) minutes."

    step "Pushing master and $tag"
    git push --quiet origin master "$tag"
    gh release create "$tag" --title "httpkt $version" --notes-file "$notes"
    printf '\n==> %s is released.\n' "$version"
}

if [[ "$mode" == "--finish" ]]; then
    git rev-parse -q --verify "refs/tags/$tag" >/dev/null || fail "tag $tag does not exist locally; nothing to finish"
    [[ "$(git branch --show-current)" == "master" ]] || fail "not on master"
    [[ -z "$(git status --porcelain)" ]] || fail "the working tree has uncommitted changes"
    git merge-base --is-ancestor "$tag" HEAD || fail "$tag is not part of master"
    gh auth status >/dev/null 2>&1 || fail "gh is not logged in"
    previous="$(git show "$tag^:README.md" | readme_version)"
    [[ -n "$previous" ]] || fail "no current version in README.md before $tag"
    write_release_notes
    wait_and_push
    exit 0
fi

step "Checking the starting point"
[[ "$(git branch --show-current)" == "master" ]] || fail "not on master"
[[ -z "$(git status --porcelain)" ]] || fail "the working tree has uncommitted changes"
git fetch --quiet origin master --tags
[[ "$(git rev-parse HEAD)" == "$(git rev-parse origin/master)" ]] || fail "master differs from origin/master; push or pull first"
git rev-parse -q --verify "refs/tags/$tag" >/dev/null && fail "tag $tag already exists"
previous="$(readme_version < README.md)"
[[ -n "$previous" ]] || fail "no current version in README.md"
if [[ -z "$dry_run" ]]; then
    grep -q '<id>central</id>' "$HOME/.m2/settings.xml" 2>/dev/null || fail "no server 'central' in ~/.m2/settings.xml"
    gh auth status >/dev/null 2>&1 || fail "gh is not logged in"
    step "Unlocking the GPG key (a passphrase dialog may appear)"
    echo test | gpg --clearsign >/dev/null || fail "gpg could not sign"
fi

# Until the release commit exists, any failure puts the files back as they were.
restore() { git restore pom.xml httpkt-core/pom.xml httpkt-dsl/pom.xml httpkt-functions/pom.xml README.md CHANGELOG.md; }
trap restore EXIT

set_version() {
    mvn -B -ntp -q versions:set -DnewVersion="$1" -DgenerateBackupPoms=false -DprocessAllModules=true
}

step "Setting version $version (README: $previous -> $version)"
set_version "$version"
# Only the install coordinates, never a sentence such as "from 1.0.1". The versions go in through
# the environment: pasted into the Perl source, "$1" followed by "1.0.1" would read as group 11.
old="${previous//./\\.}" new="$version" perl -pi -e '
    s{(Current version: \*\*`)$ENV{old}(`)}{$1$ENV{new}$2};
    s{(<version>)$ENV{old}(</version>)}{$1$ENV{new}$2};
    s{(io\.github\.httpkt:httpkt-(?:dsl|functions):)$ENV{old}(")}{$1$ENV{new}$2};
' README.md
[[ "$(grep -c "httpkt-\(dsl\|functions\):$version\"" README.md)" -ge 2 ]] || fail "README install coordinates were not updated to $version"

step "Dating the changelog and taking the release notes from it"
grep -q "^## ${version//./\\.} (" CHANGELOG.md || fail "CHANGELOG.md has no section '## $version (...)'"
new="$version" today="$(date +%Y-%m-%d)" perl -pi -e 's{^## \Q$ENV{new}\E \(not released yet\)}{## $ENV{new} ($ENV{today})}' CHANGELOG.md
# The README may carry a note that it describes this version before it is out. Now it is.
new="$version" perl -0pi -e 's{^> \*\*This README describes \Q$ENV{new}\E, which is not released yet\.\*\*[^\n]*\n\n}{}m' README.md
grep -q "not released yet" README.md && fail "README.md still says something is not released yet"
write_release_notes

if [[ -n "$dry_run" ]]; then
    echo "Release notes: $(wc -l < "$notes" | tr -d ' ') lines from CHANGELOG.md, starting with:"
    grep -m3 -v '^$' "$notes" | sed 's/^/    /'
    step "Dry run: building, testing and packaging without signing or upload"
    mvn -B -ntp -Prelease -Dgpg.skip clean verify
    step "Dry run: checking packaged jars from separate Kotlin consumers"
    scripts/test-consumers.sh
    step "Dry run OK. Nothing was committed, tagged or uploaded; the files are restored."
    exit 0
fi

# Package and run the same consumer checks as CI before any signing or upload, so a bad jar
# never reaches Central. deploy below reuses the reactor without clean.
step "Building, testing and packaging"
mvn -B -ntp -Prelease -Dgpg.skip clean verify
step "Checking packaged jars from separate Kotlin consumers"
scripts/test-consumers.sh

step "Signing and uploading to Maven Central"
mvn -B -ntp -Prelease deploy

step "Committing and tagging $tag"
git commit -q -am "Release $version"
trap - EXIT
git tag -a "$tag" -m "httpkt $version"

step "Moving master on to $next"
set_version "$next"
git commit -q -am "Start $next"

cat <<EOF

==> Uploaded and validated, but NOT published yet. Your turn:
    Open https://central.sonatype.com/publishing/deployments
    check that the $version deployment says VALIDATED, then click Publish on it.
    Nothing is pushed until Maven Central serves the version.
EOF
wait_and_push
