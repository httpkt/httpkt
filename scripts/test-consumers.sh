#!/usr/bin/env bash
# Run from a checkout after Maven has packaged both modules.
set -euo pipefail

cd "$(dirname "$0")/.."
root="$PWD"
version="$(mvn -B -ntp -q -N help:evaluate -Dexpression=project.version -DforceStdout -Dstyle.color=never)"
work="$root/target/consumer-tests"
repository="$work/m2"
mkdir -p "$repository"

# Use a private Maven repository so a previous local install cannot mask a regression.
for artifact in httpkt-parent httpkt-dsl httpkt-functions; do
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
    mvn -B -ntp -f "$root/consumer-tests/pom.xml" "-Dmaven.repo.local=$repository" \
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
