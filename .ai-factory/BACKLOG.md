# Reconciled backlog

The original priorities were recorded during the assessment of commit `c332b3f1128a682cf0b61ddea02e77cbc9892eaf`. This is a historical reconciliation of the working-tree 1.1.2 changes. Keep R1–R12 stable when registering follow-up work.

**Status meanings.** OPEN marks remaining work with established evidence. PARTIALLY_RESOLVED marks a fix or mitigation with original scope still open. RESOLVED closes the explicitly stated scope. SUPERSEDED redirects work to a replacement finding or decision. UNVERIFIED requires more evidence before assigning a finding status.

## Verification of the current baseline

- **Executed locally.** Maven 3.9.11 on Temurin 21.0.7 ran `mvn -B -ntp clean verify` offline in a temporary copy. Surefire recorded **74 DSL and 70 Functions tests**, with zero failures, errors and skips. The initial sandboxed run reached the DSL metadata test but blocked WireMock listener startup. The rerun with local socket access passed. The source checkout and its build outputs were left untouched.
- **Executed locally.** `scripts/test-consumers.sh` ran offline on the same packaged copy with a copied artifact cache. It overwrote the private cache's snapshot input with freshly packaged jars. Kotlin 1.9.25 and 2.1.10 each passed **3 tests**. A consumer compiled against cached 1.0.0 passed **3 tests** with the snapshot jars. The script observed the expected Kotlin 1.9 metadata rejection of both cached 1.1.0 jars. This is a fixture-level ABI check.
- **Executed locally.** `mvn -B -ntp -o dependency:tree -Dscope=runtime` resolved Jackson 2.18.11 across both runtime dependency trees. `bash -n` passed for each shell script. Detailed build evidence was kept local. Java 11, release profile, end-to-end release script and CI runs were not executed in this phase.
- **Read-only public verification.** Maven Central XML for parent and both artifacts listed 1.1.0 as the release version, with only 1.0.0, 1.0.1 and 1.1.0 present. GitHub Releases showed 1.1.0 as latest. Central Portal state was not checked. [Parent metadata](https://repo.maven.apache.org/maven2/io/github/httpkt/httpkt-parent/maven-metadata.xml) · [DSL metadata](https://repo.maven.apache.org/maven2/io/github/httpkt/httpkt-dsl/maven-metadata.xml) · [Functions metadata](https://repo.maven.apache.org/maven2/io/github/httpkt/httpkt-functions/maven-metadata.xml) · [GitHub Releases](https://github.com/httpkt/httpkt/releases)

References below abbreviate production source packages as D (DSL) and F (Functions). Existing cases listed below ran in the reactor unless explicitly described as historical or missing.

## R1 · Release integrity · P0 · PARTIALLY_RESOLVED

- **Evidence and existing fix.** The [README installation section](../README.md#installation) now uses the verified 1.1.0 coordinates and labels 1.1.2 unreleased. The [changelog](../CHANGELOG.md) labels 1.1.1 local. [Release script](../scripts/release.sh) inspection shows consumer checks before upload and Central readiness checks for the parent POM and both module POMs and jars before pushing.
- **Regression evidence.** Shell syntax passed and the standalone consumer gate ran. No end-to-end dry run or publication recovery test ran. No tag, upload or Portal state was changed.
- **Risk and next action.** Publication of the fixes and reconciliation of the local 1.1.1 tag are owner release work. Inspect interruption and retry behavior between Git push and GitHub release creation. Confirm publication state through public assets and, if needed, the owner in the Portal.
- **Acceptance.** README coordinates resolve for both modules, public Central artifacts and GitHub tag/release agree for the owner-approved version, and the documented recovery path works after interruption. Verify from public artifacts without relying on locally installed jars.

## R2 · Kotlin 1.9 compatibility · P0 · PARTIALLY_RESOLVED

- **Evidence and existing fix.** [Parent POM](../pom.xml) uses Kotlin 2.1.10 with language/API 1.9. Both metadata tests passed. [Consumer gate](../scripts/test-consumers.sh) checks Kotlin 1.9.25, 2.1.10 and selected 1.0.0 ABI against packaged jars. [CI](../.github/workflows/maven-test.yml) adds the gate on Java 21. The 1.1.0 public artifacts still fail the Kotlin 1.9 baseline test.
- **Regression evidence.** Both metadata tests and all three consumer modes ran locally. The consumer fixture covers representative APIs and stdlib runtime version, with limited ABI coverage and both artifacts present on its test classpath.
- **Risk and next action.** The local fix is ready for release qualification. Obtain the owner-approved release and run a fresh Kotlin 1.9 consumer against each published artifact independently.
- **Acceptance.** Clean separate Kotlin 1.9.25 consumers can compile and run with each published module. Java 11/21 CI and newer Kotlin consumer checks pass, and the legacy fixture continues to run.

## R3 · Jackson security baseline · P0 · RESOLVED in 1.1.2 source

- **Evidence and existing fix.** The [parent POM](../pom.xml) updates 2.18.2 to 2.18.11. The resolved runtime trees confirm it in both modules. This meets the patched 2.18 line for the two named original advisories. [Jackson Core advisory](https://github.com/FasterXML/jackson-core/security/advisories/GHSA-2m67-wjpj-xhg9) · [Jackson Databind advisory](https://github.com/FasterXML/jackson-databind/security/advisories/GHSA-wv8q-qhhj-9h54)
- **Regression evidence.** Local reactor and packaged consumer tests passed at the new baseline. The tests check compatibility and ordinary JSON behavior. This phase did not run an advisory-specific reproduction or a complete advisory scan.
- **Risk and next action.** Public 1.1.0 still precedes this update and consumer BOMs can select other versions. Carry release delivery through R1 and recheck advisory ranges and supported downstream dependency resolution at release time.
- **Acceptance.** Both snapshot runtime trees resolve patched versions for the named advisories and regression and consumer gates pass. This local scope is met. Verify the delivered POMs and account for BOM overrides separately.

## R4 · Redirect security · P0 · PARTIALLY_RESOLVED

- **Evidence and existing fix.** D/`HttpClientExtensions.kt` and F/`RequestConfig.kt` still use `Redirect.NORMAL` by default. The [README](../README.md#authentication) describes JDK-dependent forwarding and demonstrates a caller-supplied `Redirect.NEVER`. Both Maskinporten examples now inject that policy for the token client and authenticated client.
- **Regression evidence.** DSL's custom-client test preserves 302 and Location and verifies no target request. Functions tests verify 302/304 behavior and zero target requests with redirects disabled. No current two-origin forwarding matrix was executed.
- **Risk and next action.** Defaults can still follow cross-origin redirects; header and body behavior varies by JDK, status and method. Agree on the intended scope of a credential-aware redirect policy before changing existing HTTP behavior.
- **Acceptance.** Local tests use separate origins and prove the chosen policy for representative redirect statuses, methods and synthetic request data on supported JDKs. Document how it interacts with injected clients and each API's 3xx behavior.

## R5 · JSON-null contract · P1 · RESOLVED in 1.1.2 source

- **Evidence and existing fix.** D/`HttpClientExtensions.kt` (`convertBody`) and F/`HttpFunctions.kt` (`String.asType`) reject Jackson-decoded null for non-nullable JSON types. Success and typed exception conversion share the guard within each module.
- **Regression evidence.** Four WireMock cases cover 200 and 422 in both modules. Non-nullable DTOs throw, nullable DTOs receive null, and the raw string and `Unit` paths still work. The reactor also passed existing empty-body and binary cases.
- **Risk and next action.** Old Kotlin call sites with inlined conversion need recompilation to pick up the new check. Preserve the release note and deliver via R1.
- **Acceptance.** Both module APIs meet the nullable/non-nullable contract for success and error bodies while preserving the special raw/empty result behavior. The executable checks for the reported defect passed.

## R6 · Authentication replay policy · P1 · PARTIALLY_RESOLVED

- **Evidence and existing fix.** D/`RequestDsl.exchange` and F/`RequestConfig.send` still permit one repeat send after 401 for providers that accept the rejected value, including cached and expiring bearer on writes. The README now describes the trade-off and the non-replaying dynamic bearer option.
- **Regression evidence.** New POST tests verify exactly one request and one token lookup for dynamic bearer, including method, credential and body. Existing tests cover cached retry, expiry, and a Functions download retry.
- **Risk and next action.** A request can already have produced a side effect before a 401. Design caller control over method-aware replay or refresh without replay and determine what challenge information is needed.
- **Acceptance.** Tests verify permitted replay, forbidden mutation replay under the chosen policy, behavior when the second result is a 401, and compatibility for existing authorization providers and header overrides.

## R7 · Response, disk and time budgets · P1 · PARTIALLY_RESOLVED

- **Evidence and existing fix.** DSL uses `BodyHandlers.ofString` and Functions `ofByteArray` for ordinary responses. Downloads stream to a temp file, with a 64 KiB cap on error bytes later read from disk. The [README](../README.md#good-to-know) now explains per-send timeout, token/replay timing, and the historical JDK body-timeout observations.
- **Regression evidence.** Existing tests cover timeout validation/configuration and the download error read cap. The historical review's JDK timing experiments were not repeated.
- **Risk and next action.** Heap buffering and temp-file bytes remain unbounded, and a per-send timeout is weaker than an operation deadline. Specify separate decoded error, wire-byte, disk and total time contracts as needed. Coordinate with R12.
- **Acceptance.** An approved limit is enforced for both known and unknown body lengths during reception, and tests prove cancellation, cleanup, unchanged destination and the documented timeout semantics across the supported JDKs.

## R8 · Configuration immutability · P1 · OPEN

- **Evidence and existing behavior.** F/`RequestConfig.kt` stores the caller's headers map and data-class `copy()` is shallow. F/`buildRequest` merges header maps for each attempt. The current KDoc still calls the config immutable. D/`HttpClientDsl` copies the input defaults, but mappers and other referenced objects are still caller-controlled.
- **Regression evidence.** The DSL test confirms external input-map changes do not affect copied defaults. Functions tests cover ordinary header precedence, without proving snapshot or repeat-send consistency.
- **Risk and next action.** Mutation can change request data between attempts or race iteration. Agree on ownership and snapshot timing, then check `copy`, destructuring and constructor ABI before altering Functions storage.
- **Acceptance.** Tests mutate an input map after the agreed snapshot boundary and prove stable outgoing headers across attempts. Documentation accurately distinguishes header snapshots and caller-owned mutable dependencies.

## R9 · Error response metadata · P1 · OPEN

- **Evidence and existing behavior.** F/`HttpResult` exposes headers on success. F/`HttpException` exposes status/body and typed body conversion, but `statusException` discards response headers for exchange and download. DSL callers retaining the original response have its headers.
- **Regression evidence.** Functions tests cover exception classes, typed error body conversion, 302/304 status handling and the download error path. No test can assert error headers through the current Functions exception API.
- **Risk and next action.** Callers lose `Retry-After`, `WWW-Authenticate` and redirect metadata. Design an additive response-header contract and preserve the prior constructors and any `@PublishedApi` helpers used by old inline callers.
- **Acceptance.** Representative non-2xx exchange and file responses expose original header values, including multi-value behavior. Legacy compiled callers and existing error decoding continue working. Diagnostic messages keep sensitive headers out.

## R10 · Diagnostics and redaction · P2 · RESOLVED · integrated in `1db912a`

- **Integrated behavior.** D/`MappedHttpResponse.toString()` formats the final request method, URI and response status. It uses `withoutSecrets()` to omit user info, query and fragment. String interpolation uses the same format.
- **Regression evidence.** Three tests cover redaction on an error response, the final request after a 303 redirect, and missing or inconsistent request metadata. After integration, all 147 reactor tests passed on both Java 11 and Java 21. All nine packaged consumer tests passed on Java 21.
- **Residual exposure.** The diagnostic string retains the raw path. Raw URI accessors and validation exceptions can still expose input and fall outside this fix.

## R11 · Token refresh concurrency and failure recovery · P2 · OPEN

- **Evidence and existing behavior.** Both `Authorization.kt` implementations synchronize cached/expiring token calculation, compare rejected values against current tokens, and reset the recursion guard in `finally`. Same-thread recursion is guarded. A fetch runs under the monitor.
- **Regression evidence.** DSL covers concurrent requests with the same stale token, newer token retention and same-thread recursion. Both modules test caching, expiry and 401 refresh. Cross-thread cycles and failure/retry contention were not reproduced in this phase.
- **Risk and next action.** Slow or failing fetchers can serialize callers or cause repeated fetches. A cross-thread cyclic fetch is a conditional risk. Clarify the callback contract and test recovery before considering a synchronization change.
- **Acceptance.** Bounded deterministic tests cover failed fetch followed by recovery, simultaneous stale responses, newer-token protection and the supported recursion/timeout contract. Document unsupported cyclic provider behavior.

## R12 · Multipart and download resource management · P2 · OPEN

- **Evidence and existing behavior.** F/`MultipartBody.kt` validates boundaries and reads file parts into memory, then aggregates the multipart body. F/`downloadFile` stages a sibling `.part`, truncates during a 401 replay, moves with `REPLACE_EXISTING` on success and attempts cleanup in `finally`.
- **Regression evidence.** Existing tests cover multipart wire format, failed-download destination preservation and temp-file cleanup, error read cap and successful 401 retry. The prior review also observed interrupt cleanup on four JDKs. Atomicity under move failure or crash was not established.
- **Risk and next action.** Materialization uses heap, move atomicity is unspecified, cleanup can mask a failure, and 206 is accepted as success. Scope download integrity/resource guarantees with R7 before proposing streaming or new public types.
- **Acceptance.** The agreed move and fallback policy, interruption, move failure, partial response policy and temp-file cleanup have deterministic tests. Any streaming change specifies file ownership, limits and retry repeatability.
