# Changelog

All notable changes to httpkt. Versions follow [semantic versioning](https://semver.org/): a
patch release (the last number) never changes a public signature.

## 1.3.0 (not released yet)

### Changed

- **Verrun has moved out.** The development tool introduced with 1.1.2 as AI Software Factory is now
  [Verrun](https://github.com/verrun-dev/verrun), in a repository of its own, and its code is no longer
  here. This repository keeps its Verrun settings in `.verrun/`. The published jars never contained
  the tool and are not affected.
- **Shared authorization implementation.** Header construction, token caching and refresh now live in
  `httpkt-core`. Both clients keep their 1.x authorization API and bring in core transitively.
- **HTTP client internals.** Simplified bounded reads of download errors, DSL body assignment and
  multipart framing while preserving error text, request bodies, media types and multipart wire bytes.

### Added

- **`options()`** in `httpkt-dsl` sends an OPTIONS request, written like `get()`:
  `http.options("/orders/{id}", 42)`. It returns the response for every status, so you can read
  headers such as `Allow` to see which methods a resource supports. Like GET, it rejects `body`,
  `json` and `form` with `IllegalStateException` before anything is sent.
- **`headerValues(name)`** in `httpkt-dsl` returns every value of a response header as a
  `List<String>`, in the order received: `response.headerValues("Link")`. The name is
  case-insensitive, like `header(name)`, and the list is empty when the header is absent.
  Values are returned as received, without splitting on commas.
- **Response headers on `HttpStatusException`** in `httpkt-dsl`. Use `e.header("Retry-After")`
  for the first value, `e.headerValues("Link")` for all values in the order received, or
  `e.headers` for the full `HttpHeaders`. Names are case-insensitive. Exceptions from `bodyAs`,
  `bodyAsOrNull`, `requireSuccess` and `toStatusException` carry the response headers.
  Header values stay out of exception messages, `toString()` and Java serialization.
  Exceptions created directly with a constructor have empty headers. Recompile callers built
  against 1.2.0 or earlier to get headers from the inline `bodyAs` and `bodyAsOrNull`; until
  then their exceptions have empty headers.

### Fixed

- `httpkt-functions` ignores charset declarations embedded in other quoted `Content-Type`
  parameters when decoding text responses and download error bodies.
- `downloadFile` in `httpkt-functions` supports long destination filenames by using a short,
  fixed prefix for the temporary file.
- `httpkt-functions` decodes escapes in quoted `charset` values when reading text responses
  and download error bodies.
- Restore consumer-cache test coverage by including `httpkt-core` in the fixture.
- The release script now restores the core POM after a dry run and waits for both core artifacts on Maven Central.

## 1.2.0 (2026-12-08)

Additions and one fix. Code written against 1.1.x compiles and runs unchanged, except for the
star-import case noted below.

### Added

- **`HttpKt`** is the new name for `RequestConfig` in `httpkt-functions`: `val shop = HttpKt("https://api.shop.example")`.
  It is a type alias, so both names work and can be mixed, just like `HttpKt` in `httpkt-dsl`.
  `RequestConfig` keeps its name, constructor, `toString()` and error messages, and Java callers
  keep using `RequestConfig`.
- Note: a file that star-imports both `io.github.httpkt.dsl.*` and `io.github.httpkt.functions.*`
  and uses `HttpKt` must now import one of them explicitly, as it already must for
  `Authorization` and `defaultObjectMapper`.
- **Response headers on `HttpException`** in `httpkt-functions`. Use `e.header("Retry-After")`
  for the first value (case-insensitive) or `e.headers.allValues(name)` for all values.
  Regular requests and `downloadFile` expose the final response headers, including after
  a 401 retry. Header values stay out of exception messages, `toString()` and Java serialization.
  Exceptions created directly with a constructor have empty headers.
  Recompile callers built against 1.1.x to get headers from inline calls such as `get` and
  `post`. Calls to `downloadFile` pick up the change immediately.
- `headers` and `header(name)` are extensions in `io.github.httpkt.functions`, not members, so
  subclasses of `HttpException` built against 1.1.x keep compiling and running, including those
  that declare their own `headers`, `getHeaders()` or `header(String)`. In Kotlin, such a
  subclass's own member takes precedence when called through the subclass type; use a reference
  typed as `HttpException` to read the response headers. Java callers use
  `RequestConfigKt.getHeaders(e)` and `RequestConfigKt.header(e, "Retry-After")`.
- Tests: the reflection checks in `HttpExceptionHeadersTest` now look for the static accessors on
  `RequestConfigKt` and assert that `HttpException` declares no `getHeaders()` or
  `header(String)`. `HttpExceptionSubclassCompatibilityTest` compiles subclasses with their own
  header methods and runs subclasses compiled against the 1.1.2 shape.
- **`head()`** in `httpkt-dsl` sends a HEAD request, written like `get()`:
  `http.head("/orders/{id}", 42)`. It returns the response for every status, so you can check
  that a resource exists or read headers such as `ETag` without downloading a body. Like GET, it
  rejects `body`, `json` and `form` with `IllegalStateException` before anything is sent.

### Fixed

- `form(...)` on a GET or DELETE request in `httpkt-dsl` is rejected before its fields are read. It
  threw the same `IllegalStateException` before, but only after iterating and stringifying every
  field value, so a lazy or single-use `Iterable` was consumed by a request that was never sent.
  `json(...)` already checked first. POST, PUT and PATCH are unchanged.

### Dependencies

- Upgrade Jackson from 2.18.11 to 2.23.0, with `jackson-annotations` 2.23 as specified by the Jackson BOM.

## 1.1.2 (2026-12-04)

### Fixed

- A Kotlin 1.9 consumer can compile against both jars. The metadata fix from the local 1.1.1
  tag is verified against packaged artifacts with Kotlin 1.9.25 and 2.1.10. A consumer compiled
  against 1.0.0 also runs against the new jars.
- Both modules throw `IllegalStateException` if a success or error body deserializes to JSON
  `null` for a non-nullable result type. Nullable types still accept `null`. Recompile Kotlin
  callers to pick up the updated inline conversion.
- **`httpkt-dsl`: redact URI components in response strings.** `toString()` and string
  interpolation now omit the query, user info and fragment. The method, endpoint (including the
  raw path) and status are still shown.

### Dependencies

- Update Jackson from 2.18.2 to 2.18.11.

### Documentation

- Align installation coordinates with Maven Central. Document how to disable redirects for
  authenticated calls, avoid automatic 401 replay on writes, and interpret request timeouts
  on different JDK versions.

### Internal

- `scripts/release.sh` runs `scripts/test-consumers.sh` after packaging and before signing or
  upload, matching the Java 21 CI job.
- **AI Software Factory (preview).** The repository now contains the local development tool
  used to prepare reviewed and verified changes: `./factory`, `scripts/` and `.ai-factory/`. It
  follows the library's version, has no release of its own and is not part of the published
  jars. The Quick Start is in `.ai-factory/README.md`.

## 1.1.1 (2026-11-28, local tag)

### Fixed

- **A Kotlin 1.9 project can use the library.** Versions 1.0.0 to 1.1.0 carried Kotlin 2.1
  metadata, so a project compiling with Kotlin 1.9, which is what Spring Boot 3 sets up, failed
  with "Module was compiled with an incompatible version of Kotlin". The library is now built
  with language version 1.9. Nothing changes for projects on Kotlin 2.0 or newer.

### Documentation

- Debug logging through the SLF4J bridge is checked, and so is that the log lines carry your MDC
  fields, such as a trace id.

## 1.1.0 (2026-11-28)

Additions only. Code written against 1.0.x compiles and runs unchanged.

### Added

- **`HttpKt`** is the new name for `HttpClientDsl` in `httpkt-dsl`: `val shop = HttpKt("https://api.shop.example")`.
  It is a type alias, so both names work and can be mixed.
- **`Authorization.expiringBearer { ... }`** in both modules, for tokens with a known lifetime such
  as OAuth access tokens with `expires_in`. The token is fetched again shortly before it expires
  and after a 401. This is what a Maskinporten or Entra ID integration needs.
- **`formBody(...)`** in `httpkt-functions`: a URL-encoded form body, as token endpoints expect.
  `httpkt-dsl` already had `form(...)`.
- **`requireSuccess()`** in `httpkt-dsl`: throws unless the status is `2xx` and returns the
  response, so `shop.post("/orders") { json(order) }.requireSuccess().header("Location")` reads in
  one line.
- **`bodyAs<T>()` on `HttpException`** in `httpkt-functions`, to read an error body as your own
  error type. `httpkt-dsl` already had it on `HttpStatusException`.
- **`defaultObjectMapper(ignoreUnknownProperties = true)`** in both modules, for APIs that may add
  JSON fields at any time.

### Documentation

- The README is rewritten around one example, a web shop, written once per module, and has a
  complete Maskinporten example. Every example runs as a test in the `examples` test packages.

## 1.0.1 (2026-11-28)

No public signature changed, so 1.0.1 is a drop-in replacement for 1.0.0. Four things behave
differently; check them if you rely on the old behaviour.

### Changed behaviour

- **`httpkt-functions`: response text follows the response's charset.** The `charset` of the
  response `Content-Type` is now used to decode bodies and error bodies, with UTF-8 when there is
  none or it is unknown. 1.0.0 always decoded as UTF-8, which garbled `æøå` from services that
  answer in ISO-8859-1.
- **`httpkt-dsl`: no `Content-Type` without a body.** `contentType(...)` on a request that has no
  body no longer sends the header. `httpkt-functions` already worked this way.
- **Both modules: `requestTimeout` must be positive.** Zero or a negative duration is rejected
  with `IllegalArgumentException` when the `HttpClientDsl` or `RequestConfig` is created. In 1.0.0
  the same exception came later, when the first request was sent.
- **`httpkt-functions`: `downloadFile` keeps at most 64 KB of an error body.** The exception for a
  failed download carries the first 64 KB of the response instead of all of it.

### Fixed

- `httpkt-dsl`: `~` in a path variable or query parameter is no longer sent as `%7E`. Both forms
  mean the same to a server; this matches `httpkt-functions` and RFC 3986.

### Added

- Both jars declare an `Automatic-Module-Name` (`io.github.httpkt.dsl`,
  `io.github.httpkt.functions`) for use on the Java module path.
- KDoc on every public declaration, and a `-javadoc` jar with real API documentation instead of
  only the README.
- The library is compiled against the Kotlin 1.9 standard-library API, so it runs when a build
  manages `kotlin-stdlib` down to 1.9, as Spring Boot 3 does. Tested with `kotlin-stdlib` 1.9.25.

### Documentation

- Debug logging under Spring Boot is checked on Boot 3.5 and 4.2:
  `logging.level.io.github.httpkt=DEBUG` works with the default starter, nothing to add.

### Internal

- `RequestConfig` parses its `url` once instead of on every call.

## 1.0.0 (2026-11-27)

First release on Maven Central: `httpkt-dsl` and `httpkt-functions`, two independent modules on
the JDK's `java.net.http.HttpClient` with Jackson as the only dependency.
