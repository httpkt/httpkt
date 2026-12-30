#!/usr/bin/env bash
# Run from a checkout after Maven has packaged both modules.
set -euo pipefail

cd "$(dirname "$0")/.."
root="$PWD"
version="$(mvn -B -ntp -q -N help:evaluate -Dexpression=project.version -DforceStdout -Dstyle.color=never)"
work="$root/target/consumer-tests"
repository="$work/m2"
mkdir -p "$repository"

# Optional: a directory where the dependencies these tests get from others are kept between runs, so a
# new checkout does not download them again. Maven looks there only for what the private repository
# lacks. CI and the release script name none.
cache="${HTTPKT_CONSUMER_CACHE:-}"
kept=""
if [[ -n "$cache" && -d "$cache" ]]; then
    kept="-Dmaven.repo.local.tail=$cache"
fi

# Use a private Maven repository so a previous local install cannot mask a regression.
for artifact in httpkt-parent httpkt-core httpkt-dsl httpkt-functions; do
    destination="$repository/io/github/httpkt/$artifact/$version"
    mkdir -p "$destination"
    if [[ "$artifact" == httpkt-parent ]]; then
        cp pom.xml "$destination/$artifact-$version.pom"
    else
        cp "$artifact/target/$artifact-$version.jar" "$destination/"
        cp "$artifact/pom.xml" "$destination/$artifact-$version.pom"
    fi
done

run_maven() {
    local fixture="$1" httpkt_version="$2" kotlin_version="$3"
    shift 3
    mvn -B -ntp -f "$root/consumer-tests/pom.xml" "-Dmaven.repo.local=$repository" ${kept:+"$kept"} \
        "-Dconsumer.build.directory=$work/$fixture" \
        "-Dhttpkt.version=$httpkt_version" "-Dkotlin.version=$kotlin_version" "$@"
}

baseline_log="$work/kotlin19-published.log"
if run_maven kotlin19-published 1.1.0 1.9.25 clean test-compile > "$baseline_log" 2>&1; then
    echo "Expected Kotlin 1.9.25 to reject the published 1.1.0 metadata." >&2
    exit 1
fi
if ! grep -Fq 'httpkt-dsl-1.1.0.jar!' "$baseline_log" ||
   ! grep -Fq 'httpkt-functions-1.1.0.jar!' "$baseline_log" ||
   ! grep -Fq 'metadata is 2.1.0, expected version is 1.9.0' "$baseline_log"; then
    cat "$baseline_log" >&2
    exit 1
fi
echo "Kotlin 1.9.25 rejected the published 1.1.0 Kotlin metadata as expected."

run_maven kotlin19 "$version" 1.9.25 clean test

run_maven kotlin21 "$version" 2.1.10 clean test

run_maven legacy-abi 1.0.0 2.1.10 clean test-compile
# Invoke Surefire directly so the test classes stay compiled against the old jars.
run_maven legacy-abi "$version" 2.1.10 surefire:test

# Every mode passed: keep the released dependencies this run downloaded. The project's own artifacts,
# built here or published, are what these tests are about and never enter the cache. Nothing that is
# already kept is replaced, and a cache that cannot be written does not fail the tests. rsync writes each
# file under a temporary name and renames it when it is complete, so another run reading or filling the
# cache at the same time never sees half a file. That is the whole synchronisation: keep it out of --inplace.
if [[ -n "$cache" ]] && command -v rsync > /dev/null; then
    if ! { mkdir -p "$cache" && rsync -a --ignore-existing --exclude '/io/github/httpkt/' \
            --exclude '*-SNAPSHOT/' --exclude '*.lastUpdated' --exclude 'maven-metadata*' \
            --exclude 'resolver-status.properties' "$repository/" "$cache/"; } 2> /dev/null; then
        echo "The consumer dependency cache was not updated: $cache" >&2
    fi
fi
