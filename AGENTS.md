# httpkt — Agent guide

Repository facts below were checked against the source and Maven configuration on
2026-11-27. Read this file before working here. This repository is independent of
other projects in the parent directory; do not carry their architecture or tooling
requirements into this one.

## Start here

1. Inspect `git status --short`, `git diff --stat`, the current branch and recent history.
2. Read the root `pom.xml` and the POM of the module you will change.
3. Read the relevant production code and its tests. Source and effective build
   configuration take precedence over README examples.
4. Preserve existing changes. Do not reset, stash, overwrite or force-push work
   without the user's instruction.

## Purpose and layout

This is a small Kotlin library/sample repository around the JDK's
`java.net.http.HttpClient`. It has no Spring Boot application entry point, database,
frontend or deployment setup.

The root Maven reactor contains **three** modules:

| Module | Purpose | Main package |
| --- | --- | --- |
| `httpkt-core` | Shared authorization factories and token lifecycle | `io.github.httpkt.core` |
| `httpkt-dsl` | Receiver-lambda DSL for requests, headers and JSON/raw bodies | `io.github.httpkt.dsl` |
| `httpkt-functions` | Function-based HTTP helpers on `RequestConfig` | `io.github.httpkt.functions` |

The library is called httpkt and lives at `github.com/httpkt/httpkt` (a local checkout may
still sit in a folder named `kotlin-httpclient-dsl`). The root project is `httpkt-parent` and the
`groupId` is `io.github.httpkt`, which the owner can publish under on Maven Central because he
holds the GitHub organization `httpkt`. Each client is usable as a single declared Maven dependency
and resolves `httpkt-core` transitively. Keep the two client modules independent of each other.
Keep the signatures of core's `AuthorizationSupport` binary compatible because client jars call it
across the Maven dependency boundary.

## Request paths through the code

### DSL module

`HttpClientExtensions.kt`: `HttpClientDsl.get/head/options/post/put/patch/delete` (member functions)
→ `UriExpander.expand` (`internal`)
→ receiver configuration on `RequestDsl`
→ `RequestDsl.exchange`
→ synchronous JDK `HttpClient.send` with a string response body.

- The DSL is flat: `header`, `queryParam`, `authorization`, `basicAuth`, `bearerToken`,
  `withoutAuthorization`, `contentType`, `body`, `json` and `form` are called directly on
  `RequestDsl` (marked `@HttpDsl`). There are no nested header/body blocks.
- `header(name, value)` and the client's `defaultHeaders` reject `Content-Type` and
  `Authorization` (case-insensitive) with `IllegalArgumentException` (`requireOrdinaryHeader`),
  so a request never carries two values for them. A request header replaces a default header
  with the same name (case-insensitive); other repeated headers are appended.
- `json(value)` serializes with the client's `ObjectMapper` and sets
  `Content-Type: application/json`; `form(vararg pairs)` sends an encoded
  `application/x-www-form-urlencoded` body; `body(content, contentType)` sets a raw string
  body and its default `Content-Type`. An explicit `contentType(...)` overrides any of these
  defaults, in either order, and is only sent when the request has a body.
- `queryParam` and `form` skip `null` and add one entry per element of an `Iterable` or
  any array, primitive arrays included (`valuesOf`).
- The default `ObjectMapper` is the shared `dslObjectMapper` (Kotlin module and Java time
  registered). `defaultObjectMapper()` returns a copy of it for callers to adjust; never
  reconfigure the shared instance.
- GET, HEAD, OPTIONS and DELETE reject a body (`json`, `form` or `body`) with `IllegalStateException` before sending;
  POST, PUT and PATCH allow a body.
- `Authorization` is a `fun interface` (`Authorization.kt`): `headerValue()` returns the
  full header value and is called in `exchange`, once per sent request, never when the
  request fails before sending. `onUnauthorized(rejectedHeaderValue)` defaults to `false`; returning `true`
  makes `exchange` resend the request exactly once after a 401. The built-in providers expose the
  DSL's own `Authorization`, `CachedAuthorization` and `ExpiringToken` types and use `httpkt-core`
  for header construction, caching, expiry, 401 invalidation and recursion protection.
  Set on `HttpClientDsl`, replaced with `RequestDsl.authorization` / `basicAuth` / `bearerToken`,
  dropped with `RequestDsl.withoutAuthorization`.
- `HttpClientDsl` has two constructors: `(baseUrl, connectTimeout = 30s, authorization = null, ...)`
  which builds the shared `HttpClient`, and `(baseUrl, httpClient, authorization = null, ...)` which
  uses a caller-supplied `HttpClient`. Both end with `objectMapper = defaultObjectMapper()`,
  `defaultHeaders = emptyMap()` and `requestTimeout = 30s`. Every request uses the client's
  shared `HttpClient`.
- Connection and request timeouts default to 30 seconds; `requestTimeout` must be positive
  (validated on `HttpClientDsl` construction and before sending in `RequestDsl.exchange`).
  `RequestDsl.requestTimeout` starts as the client's `requestTimeout` and can be reassigned per request.
- Results are `HttpResponse<String>`; callers read raw strings with `body()` or deserialize
  JSON with the `bodyAs<T>()` extension. The object actually returned is the internal
  `MappedHttpResponse`, which delegates to the JDK response and carries the client's
  `ObjectMapper`; `bodyAs` falls back to `dslObjectMapper` for any other `HttpResponse<String>`.
  Its `toString()` shows the method and URI from `request()` (the final request after a followed
  redirect) and the response status. It uses `withoutSecrets()` for the URI's scheme, host,
  explicit port and raw path, and omits the query, user info, fragment, headers and bodies.
  Missing request metadata appears as empty fields. The raw path can contain application data.
  The wrapper delegates `uri()`, `request()` and `previousResponse()`, which can expose raw data.
  It delegates `hashCode` and equals only another wrapper of the same response.
- `HttpClientDsl.objectMapper` defaults to `defaultObjectMapper()`, a fresh copy per client. The
  shared `dslObjectMapper` must never be reachable through a public property.
- `baseUrl` is parsed once; `joinUrl` joins it with the expanded path structurally (paths with one
  slash, queries combined, the path's fragment first). It must include scheme and host, and
  the path must not be an absolute URL (`relativePath` rejects `scheme://`, `//host` and anything
  starting with `http:` or `https:`, and adds
  the leading slash so a first segment with a colon is not read as a scheme).
- `defaultHeaders` is copied in the constructor.
- `HttpStatusException` has `status`, `body`, `method` and `uri`. Its message is
  `HTTP status <n> for <METHOD> <scheme://host[:port]/path>` when thrown by `bodyAs` and
  `HTTP status <n>` when constructed with only status and body; it never contains the query
  string, user info or response body. `HttpStatusException.bodyAs<T>()` and
  `HttpResponse.bodyAs<T>()` share `convertBody`.
- `HttpStatusException.headers` (never `null`), `header(name)` and `headerValues(name)` expose the
  response headers with the same semantics as the `HttpResponse<*>` helpers. They are stored in a
  transient field and read as empty for exceptions built with a constructor or restored by Java
  deserialization. Header values never appear in the message or `toString()`. Inline `bodyAs` and
  `toStatusException` use the `@PublishedApi internal` 6-argument constructor (nullable headers);
  the public 4-argument constructor and the `@PublishedApi internal` 5-argument constructor keep
  their JVM signatures, and no public constructor takes headers.
- `bodyAsOrNull<T>()` returns `null` for a `404` and otherwise behaves as `bodyAs<T?>()`.
- `HttpResponse<*>.header(name)` returns the first value or `null`, and `HttpResponse<*>.headerValues(name)` returns
  all values in received order or an empty list (both case-insensitive); `HttpResponse<String>.toStatusException()`
  builds the exception `bodyAs` would throw (method, uri and the client's mapper included).
- `get/head/options/post/put/patch/delete` return the `HttpResponse<String>` for every HTTP status without
  throwing. `bodyAs<T>()` throws `HttpStatusException` when the status is
  outside `200..299`, returns `Unit` when `T` is `Unit`, returns the raw text unparsed when
  `T` is `String` (empty and blank text included; `String?` gives `null` only for an empty body),
  as `String.asType` does in the functions module, returns `null` for an empty body
  when `T` is nullable, and throws `IllegalStateException` for an empty body when `T` is non-nullable.

### Functions module

`FooHttpClient` (example typed client, in `src/test`)
→ `RequestConfig.get/getOrNull/post/put/patch/delete` (all delegate to `exchange`) or `downloadFile`
  (same `send`, with a file body handler, so it also resends once after a 401)
→ `RequestConfig.send` (`buildRequest`, `HttpClient.send` with a byte-array body, one resend after a 401)
→ `HttpResponse<ByteArray>.bodyAs` → `String.asType` for Jackson deserialization (with `ByteArray`, `String`, `Unit` and nullable support).

- `RequestConfig(url, authorization, headers, requestTimeout, httpClient, objectMapper)`.
  `requestTimeout` must be positive. The port is part of `url`; `baseUri` is parsed and validated
  lazily on first `resolveUri`. `defaultHttpClient` (shared) and `mapper` are `internal`; `objectMapper`
  defaults to `defaultObjectMapper()`, a fresh copy per config. `toString()` prints header names
  only, never the authorization, and the url without user info and query.
- `typealias HttpKt = RequestConfig` (in `RequestConfig.kt`, next to the class) is the
  user-facing name, like the DSL module's `HttpKt`. It adds only Kotlin metadata; Java callers
  see `RequestConfig`, and `toString()` and error messages keep saying `RequestConfig`. Renaming
  the class would be a 2.0.0 change. A file that star-imports both modules' packages must import
  one `HttpKt` explicitly, as for `Authorization` and `defaultObjectMapper`.
- `resolveUri` rejects an absolute URL as `path` (same `relativePath` rule as the DSL module, with
  its own copy of the helper) and leaves the base path untouched for an empty path.
- `Authorization` (`Authorization.kt`) is this module's own `fun interface`. The built-in providers
  use `httpkt-core` for header construction and token lifecycle while exposing the functions module's
  own `Authorization`, `CachedAuthorization` and `ExpiringToken` types. `headerValue()` is called
  once per sent request, and `onUnauthorized(rejectedHeaderValue)` (default `false`) decides whether
  `send` resends once after a 401. `Authorization.basic`, `bearer(token)` and `bearer { }` decline retries.
  An `Authorization` entry in the config's or the request's `headers` takes the place of
  `authorization`: it is then neither asked for a value nor told about a 401.
- `path` may contain `{name}` placeholders, filled from `pathParams` by `expandPath` with
  `encodePathSegment`. Placeholder names and `pathParams` keys must match exactly
  (`IllegalArgumentException` otherwise).
- A `queryParams` value that is an `Iterable` or an array gives one parameter per non-null element.
- `exchange<T>(method, path, ...)` returns `HttpResult(status, headers, body)`; `Method` is public.
- `Accept` is `application/json`, or `*/*` for `ByteArray` results and `downloadFile`.
  `Content-Type` is set only when the request has a body; without one, a `Content-Type` in either
  `headers` map is dropped. Precedence, weakest first: the
  body's default (`application/octet-stream` for a `ByteArray`, `application/json` otherwise),
  the config's `headers`, the call's `contentType`, the call's `headers`. A `MultipartBody`
  always supplies its own, set last so nothing can replace the boundary.
- `downloadFile` writes to a `.part` file beside the destination, opened with
  `TRUNCATE_EXISTING` because a 401 resend reuses it, and moves it into place only after a 2xx;
  the `.part` file is always removed. Before the request it checks that the normalized
  destination is not a directory and that its parent directory exists. On non-2xx, at most the
  first 64 KB of the error body are read into the exception.
- Text and error responses in `bodyAs` and `downloadFile` are decoded with the `charset` from the
  response `Content-Type` header (defaulting to UTF-8 when absent or unrecognized).
- `MultipartBody` rejects CR/LF in names, filenames and content types, and requires an
  boundary of 1-70 characters from `A-Z a-z 0-9 ' + _ - .`, which is safe unquoted in the header.
- For `ByteArray` results only a 204 is "no content" (`getOrNull` gives `null`); an empty 200
  is an empty array.
- Statuses `200..299` succeed; `400..499` throw `HttpClientException`; `500..599` throw
  `HttpServerException`; other non-2xx statuses (including `3xx` when not followed) throw
  `HttpException`. All inherit from `HttpException(status, body, message)`.
- `Foo` and `FooHttpClient` are examples and live in `src/test`, so they are not part of the jar.
- Each client depends on `httpkt-core` for shared authorization. External runtime dependencies
  are limited to the Kotlin standard library and Jackson. Core uses only the JDK and Kotlin
  standard library. Do not add other dependencies without the owner's decision.
- The public functions are `inline`: after changing a signature in `HttpFunctions.kt`, run
  `mvn clean test`, otherwise stale test classes fail with `NoSuchMethodError`.

### Logging (both modules)

Each module has an internal `Logging.kt` with the same content apart from the package and the
logger name (`io.github.httpkt.dsl`, `io.github.httpkt.functions`). It uses `System.Logger`, never SLF4J or any
other logging dependency, and logs only at `DEBUG` with lazy `Supplier` messages:

- one line per response: `<METHOD> <url> -> <status> in <n> ms`
- one line per transport failure: `<METHOD> <url> failed after <n> ms: <ExceptionSimpleName>`
- one line before a resend after 401

The URL is always `withoutSecrets()` (scheme, host, port, path). Never log the query string, user
info, header values or bodies. The calls sit in the non-inline send path (`RequestDsl.send`,
`RequestConfig.send`), not in the inline public functions. Tests capture the output by attaching a
`java.util.logging.Handler`, which is where `System.Logger` ends up on the test classpath.

Keep the two client approaches distinct unless consolidation is explicitly in scope.

## Build and tests

Use an installed Maven (`mvn`); no Maven wrapper or repository toolchain file is
checked in. Inspect `java -version` and `mvn -version` before diagnosing build errors.

```bash
# All modules in the root reactor
mvn clean test

# A single module and its reactor prerequisites
mvn -pl httpkt-dsl -am test
mvn -pl httpkt-functions -am test

# Full Maven lifecycle verification
mvn clean verify

# Check packaged jars with separate Kotlin consumers after verify
scripts/test-consumers.sh
```

The tests are JUnit Jupiter tests executed by Surefire. Both HTTP modules start
WireMock on dynamic local ports; they require no external API credentials or Docker.
`DslTest` has 62 tests, `DslUsageExamplesTest` has 11, `FooHttpClientTest` has 36,
`FunctionsUsageExamplesTest` has 10, and `RequestConfigTest` has 14. Each client module also has an
`examples` test package with `ShopExampleTest` (7 in the DSL module, 8 in the functions module)
and `MaskinportenExampleTest` (2 each), and `KotlinMetadataTest` (1 each). The DSL and functions
modules have 83 and 71 tests, respectively. Core runs `AuthorizationTest` and `CoreModuleTest`
without an HTTP server. The code between the `// README:`
markers in the `examples` packages is what the README's web shop and Maskinporten sections show,
and the two `*UsageExamplesTest` classes are the source of its smaller reference examples. When
one changes, change the other in the same commit. The examples live in their own package so they
only see the public API, as a user's code does.
There is no separate Failsafe integration-test setup.

The root POM targets Java 11 with Kotlin `2.1.10` and Jackson `2.18.11`. Keep `failIfNoTests=true`
so an empty test run cannot pass silently.

Read Surefire reports under each module's `target/surefire-reports`. A successful
command that ran zero tests is not evidence that the suite passed. Report the JDK,
command, actual test counts and any build blocker when verifying changes.

## Existing behavior and pitfalls

These are observations, not approval to change unrelated behavior:

- `UriExpander` (`internal`) validates that placeholder count matches supplied `uriVariables`
  and URL-encodes each variable (with `%20` for spaces and `~` kept unencoded per RFC 3986).
- `RequestDsl.exchange` sends `BodyPublishers.noBody()` when no body is set, so bodyless
  `POST`, `PUT` and `PATCH` requests preserve their HTTP method.
- Both modules register Jackson's `KotlinModule` and `JavaTimeModule` with
  `WRITE_DATES_AS_TIMESTAMPS` disabled.
## Change discipline

Prefer small Kotlin functions and receiver lambdas consistent with the existing
API. Keep HTTP methods, URI construction, headers, body serialization, timeout
handling and response/error behavior explicit. Avoid introducing Spring services,
repository layers, retries or coroutine abstractions without a concrete need.

For a behavior change, add a regression test that checks the actual HTTP request
or response through WireMock. Cover the relevant method, path, headers, body and
status rather than implementation details. Keep tests local and deterministic;
never call a real HTTP service as part of the normal suite. Use dummy credentials
and do not log real authorization values.

## Added in 1.1.0

All of it is additive; nothing published in 1.0.x changed signature.

- `HttpKt` is a `typealias` for `HttpClientDsl` and the name used in the README and in new
  examples. The class keeps its name so 1.0.x callers stay binary compatible; making `HttpKt`
  the real class name is a 2.0.0 change.
- `Authorization.expiringBearer(refreshMargin = 30s) { ExpiringToken(...) }` in both clients.
  Each client's internal `ExpiringAuthorization` delegates to core and accepts a clock for tests.
  Core refreshes at the expiry margin or after a matching 401 and uses the same cache implementation
  as `CachedAuthorization`. `ExpiringToken.toString()` hides the token.
- `HttpResponse<String>.requireSuccess()` in the DSL module.
- `formBody(vararg pairs)` and `FormBody` in the functions module; `buildRequest` gives it
  `application/x-www-form-urlencoded`. Values follow `queryValuesOf`.
- `HttpException.bodyAs<T>()` in the functions module. The exception gets the config's mapper
  through the three-argument `statusException`; the two-argument one must keep its signature,
  because code compiled against 1.0 has its inline callers built in.
- `defaultObjectMapper(ignoreUnknownProperties = false)` in both modules, with `@JvmOverloads` so
  the no-argument JVM method that 1.0 callers use still exists.

While preparing a release, the README installation coordinates describe the version available
from Maven Central. The callout and the "(not released yet)" changelog heading identify the
upcoming release. The release script updates the coordinates, removes the callout and dates the heading.

## Releases

The library is licensed under Apache 2.0 (`LICENSE`). Versions follow semantic versioning: since
1.0.0 a breaking change to the public API of either module needs a new major version. A release
is the tag `v<version>` on `master`; `master` itself carries the next `-SNAPSHOT` version.
Version 1.0.0 was published to Maven Central on 2026-11-27; a published version can never be
changed or removed, so a fix always means a new version.

The `release` profile in the root POM adds what Maven Central requires: a sources jar, a javadoc
jar generated from the KDoc by `dokka-maven-plugin` (so every public declaration needs KDoc that
reads well on its own), GPG signatures and `central-publishing-maven-plugin`. Each module jar
carries an `Automatic-Module-Name` equal to its package; changing it is a breaking change.
The Kotlin compiler runs with `apiVersion` and `languageVersion` 1.9 (`kotlin.api.version`),
because a consumer's build, such as Spring Boot 3, may compile with Kotlin 1.9 and put
`kotlin-stdlib` 1.9 on the classpath. `apiVersion` keeps newer stdlib API out; `languageVersion`
makes the jars carry Kotlin 1.9 metadata, which a Kotlin 1.9 compiler requires (1.0.0 to 1.1.0
carried 2.1 metadata and could not be compiled against from Kotlin 1.9). `KotlinMetadataTest` in
each module guards this. `scripts/test-consumers.sh` also checks packaged jars in Kotlin 1.9.25
and 2.1.10 consumers, verifies the expected 1.1.0 metadata failure, and runs a consumer compiled
against 1.0.0 with the new jars. It resolves from a private Maven repository under `target/`;
with `HTTPKT_CONSUMER_CACHE` set to a directory, released third-party dependencies are kept
there between runs, never the project's own artifacts. CI and the release script do not set it.
Do not raise either compiler setting just to use a newer language feature or stdlib API.
A compatibility check written in Java does not catch this: Java ignores Kotlin metadata.
`mvn -Prelease -Dgpg.skip verify` builds everything except the signatures and is the way to
check the profile without credentials.
`mvn -Prelease deploy` uploads, and needs the owner's GPG key and a Central Portal token under
the server id `central` in `~/.m2/settings.xml`. Never create, store or print those.

A release is made with `scripts/release.sh <version>`: it checks that `master` is clean and equal
to `origin/master`, sets the version in the POMs and in the README's install coordinates, runs
`mvn -Prelease -Dgpg.skip clean verify`, then `scripts/test-consumers.sh` on the packaged jars,
then `mvn -Prelease deploy` (no clean, so the same reactor is signed and uploaded), commits and
tags `v<version>`, moves `master` to the next `-SNAPSHOT`, pushes and creates the GitHub release.
It requires a `## <version> (not released yet)` section in `CHANGELOG.md`, gives it today's date
and uses it as the release notes, so write the changelog entry in the same commit as the change.
A README line starting `> **This README describes <version>, which is not released yet.**` is
removed. `scripts/release.sh <version> --dry-run` builds, tests and runs the consumer checks
without signing, uploading, committing or tagging. The script uploads but never publishes: the
owner clicks Publish in the Central Portal. After the upload it waits, up to an hour, until Maven
Central serves the version, and only then pushes `master` and the tag and creates the GitHub
release; if the wait is interrupted or times out, `scripts/release.sh <version> --finish` does
that last part. An agent whose shell has a time limit should start the release in the background,
or run it and then `--finish`. An agent may run the dry run freely, and the real release only
when the owner asked for that version.

## CI and configuration caveats

`.github/workflows/maven-test.yml` runs `mvn -B -ntp clean verify` on Java 11 and 21 for pushes to
`master`, `main` and `releases/*` and for pull requests. The Java 21 job also runs
`scripts/test-consumers.sh` against the packaged jars. Local runs are usually on a newer JDK,
and the Kotlin compiler runs with `-Xjdk-release=11`, so a JDK 12+ API (`Stream.toList()` is a
typical slip) fails to compile in main and test code alike; the workflow then verifies the run. The Qodana workflow only triggers on `main` and
`releases/*`. `.github/dependabot.yml` covers Maven and GitHub Actions weekly. Keep CI repairs separate from
unrelated library work and verify them before claiming automation works.
