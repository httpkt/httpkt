package io.github.httpkt.functions

import com.fasterxml.jackson.databind.DeserializationFeature
import com.fasterxml.jackson.databind.ObjectMapper
import com.fasterxml.jackson.databind.SerializationFeature
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule
import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
import java.net.URI
import java.net.URLEncoder
import java.net.http.HttpClient
import java.net.http.HttpHeaders
import java.nio.charset.StandardCharsets
import java.time.Duration

/**
 * Base exception for HTTP error responses (4xx and 5xx).
 */
open class HttpException(
    val status: Int,
    val body: String,
    message: String,
) : RuntimeException(message) {

    /** The mapper of the [RequestConfig] that made the call, so [bodyAs] reads errors like it reads results. */
    @PublishedApi
    internal var objectMapper: ObjectMapper = mapper

    /**
     * The error [body] as [T], with the same rules as a normal result: `String` is the raw text,
     * an empty body is `null` when [T] is nullable, and anything else is deserialized from JSON,
     * for example into the API's error type.
     * A JSON value deserialized to `null` throws [IllegalStateException] when [T] is non-nullable.
     */
    inline fun <reified T> bodyAs(): T = body.asType(objectMapper)

    // Keep potentially sensitive response headers out of Java serialization. Internal, so its
    // accessors are module-mangled and cannot clash with members of a subclass compiled against
    // 1.1.x; read the headers through the [headers] and [header] extensions.
    @Transient
    internal var storedHeaders: HttpHeaders? = null
}

/** The headers of an exception that was not built from a response. */
private val noHeaders: HttpHeaders = HttpHeaders.of(emptyMap()) { _, _ -> true }

/**
 * The headers of the response that caused this exception, for example `Retry-After` or
 * `WWW-Authenticate`. Never `null`; empty for exceptions built directly with a constructor.
 * Java serialization omits these headers.
 *
 * Header values may be sensitive (`Set-Cookie`, tokens in custom headers). They are never part
 * of the exception's message or `toString()`; do not log them wholesale either.
 *
 * This is an extension, not a member, so subclasses written for 1.1.x keep working. A subclass
 * that declares its own `headers` member wins in Kotlin when called through the subclass type;
 * use a reference typed as [HttpException] to reach this one. From Java:
 * `HttpHeaders headers = RequestConfigKt.getHeaders(e);`
 */
val HttpException.headers: HttpHeaders
    get() = storedHeaders ?: noHeaders

/**
 * The first value of the response header [name] (case-insensitive), or `null`.
 *
 * This is an extension, not a member, so subclasses written for 1.1.x keep working. A subclass
 * that declares its own `header(String)` wins in Kotlin when called through the subclass type;
 * use a reference typed as [HttpException] to reach this one. From Java:
 * `String retryAfter = RequestConfigKt.header(e, "Retry-After");`
 */
fun HttpException.header(name: String): String? = headers.firstValue(name).orElse(null)

/**
 * Client faults - HTTP 400..499
 */
class HttpClientException(
    status: Int,
    body: String,
) : HttpException(status, body, "HTTP client error $status")

/**
 * Server faults - HTTP 500..599
 */
class HttpServerException(
    status: Int,
    body: String,
) : HttpException(status, body, "HTTP server error $status")

/** Shared by every [RequestConfig] that does not bring its own client, and therefore not public. */
internal val defaultHttpClient: HttpClient = HttpClient.newBuilder()
    .connectTimeout(Duration.ofSeconds(30))
    .followRedirects(HttpClient.Redirect.NORMAL)
    .build()

@PublishedApi
internal val mapper: ObjectMapper = jacksonObjectMapper()
    .registerModule(JavaTimeModule())
    .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS)

/**
 * A new `ObjectMapper` configured like the one [RequestConfig] uses by default (Kotlin module,
 * Java time, ISO dates). Adjust the copy and pass it as `RequestConfig(objectMapper = ...)`;
 * the shared default is never changed.
 *
 * @param ignoreUnknownProperties `true` makes JSON fields that your type does not declare be
 * skipped instead of failing. Use it for an API you do not control, which may add fields at any
 * time. `@JsonIgnoreProperties(ignoreUnknown = true)` on a type does the same for that type.
 */
@JvmOverloads
fun defaultObjectMapper(ignoreUnknownProperties: Boolean = false): ObjectMapper =
    mapper.copy().configure(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES, !ignoreUnknownProperties)

/**
 * Everything the requests to one API share. The calls are extension functions on it: [get],
 * [getOrNull], [post], [put], [patch], [delete], [exchange] and [downloadFile]. It is immutable
 * and safe to share between threads; use `copy()` for a variant, such as a longer timeout.
 *
 * ```
 * val api = RequestConfig("https://api.example.com/v1", authorization = Authorization.bearer(token))
 * val created: Order = api.post("/orders", body = NewOrder(customerId = 7))
 * ```
 *
 * @param url scheme, host and optionally port, path prefix and query (`https://api.example.com:8443/v1`).
 * @param authorization asked for the `Authorization` header value each time a request is sent;
 * see [Authorization]. A `headers` entry named `Authorization` takes its place.
 * @param headers sent with every request; a request's own `headers` replace entries with the same name.
 * @param httpClient defaults to a client shared with other configs. Do not `close()` the default;
 * pass your own client if you need to control its lifetime.
 * @param objectMapper each config gets its own copy of the default unless you pass one, so
 * reconfiguring it never affects another config. Configs made with `copy()` share their mapper.
 */
data class RequestConfig(
    val url: String,
    val authorization: Authorization? = null,
    val headers: Map<String, String> = emptyMap(),
    val requestTimeout: Duration = Duration.ofSeconds(30),
    val httpClient: HttpClient = defaultHttpClient,
    val objectMapper: ObjectMapper = defaultObjectMapper(),
) {
    init {
        require(!requestTimeout.isZero && !requestTimeout.isNegative) {
            "requestTimeout must be positive, got $requestTimeout"
        }
    }

    private val baseUri: URI by lazy {
        val parsed = URI.create(url)
        require(!parsed.scheme.isNullOrBlank() && !parsed.host.isNullOrBlank()) {
            "RequestConfig.url must include scheme and host, got '$url'"
        }
        parsed
    }

    /** Header values, credentials and the url's user info and query are left out, so the config is safe to log. */
    override fun toString(): String =
        "RequestConfig(url=${urlWithoutSecrets()}, authorization=${if (authorization == null) "none" else "set"}, " +
            "headers=${headers.keys}, requestTimeout=$requestTimeout)"

    private fun urlWithoutSecrets(): String = runCatching {
        val uri = URI.create(url)
        buildString {
            if (uri.scheme != null) append(uri.scheme).append("://")
            if (uri.host != null) append(uri.host)
            if (uri.port != -1) append(':').append(uri.port)
            append(uri.rawPath.orEmpty())
        }
    }.getOrDefault("<invalid url>")

    internal fun resolveUri(path: String, queryParams: Map<String, Any?> = emptyMap()): URI {
        val baseUri = this.baseUri
        val pathUri = URI.create(relativePath(path, "RequestConfig.url"))
        val basePath = baseUri.rawPath.orEmpty()
        val subPath = pathUri.rawPath.orEmpty()
        val combinedPath = when {
            subPath.isEmpty() -> basePath
            subPath.startsWith("/") -> basePath.trimEnd('/') + subPath
            else -> basePath.trimEnd('/') + "/" + subPath
        }

        val encodedParams = queryParams.entries
            .flatMap { (key, value) -> queryValuesOf(value).map { key to it } }
            .joinToString("&") { (key, value) -> "${encodeQueryComponent(key)}=${encodeQueryComponent(value)}" }
        val rawQueries = listOfNotNull(
            baseUri.rawQuery?.takeIf { it.isNotEmpty() },
            pathUri.rawQuery?.takeIf { it.isNotEmpty() },
            encodedParams.takeIf { it.isNotEmpty() },
        )
        val combinedQuery = if (rawQueries.isEmpty()) "" else "?${rawQueries.joinToString("&")}"
        val rawFragment = pathUri.rawFragment ?: baseUri.rawFragment
        val fragmentSuffix = rawFragment?.let { "#$it" }.orEmpty()

        val portSuffix = if (baseUri.port != -1) ":${baseUri.port}" else ""
        val userInfoPrefix = baseUri.rawUserInfo?.let { "$it@" }.orEmpty()
        return URI.create("${baseUri.scheme}://$userInfoPrefix${baseUri.host}$portSuffix$combinedPath$combinedQuery$fragmentSuffix")
    }
}

/**
 * The name to use for [RequestConfig] in new code: a client for one HTTP API. The calls are the
 * same extension functions: [get], [getOrNull], [post], [put], [patch], [delete], [exchange] and
 * [downloadFile].
 *
 * ```
 * val shop = HttpKt("https://api.shop.example")
 * val order: Order = shop.get("/orders/{id}", pathParams = mapOf("id" to "o-1"))
 * ```
 *
 * It is a type alias for the same class, so the two names can be mixed freely, `copy()` returns a
 * [RequestConfig], and `toString()` and error messages still say `RequestConfig`. Java code sees
 * only `RequestConfig`.
 */
typealias HttpKt = RequestConfig

private val absoluteUrl = Regex("^(([A-Za-z][A-Za-z0-9+.-]*:)?//|https?:)", RegexOption.IGNORE_CASE)

/**
 * A path is always relative to the base URL. Written without a leading slash, a first segment
 * with a colon (`orders:cancel`) would be read as a URI scheme, so the slash is added here.
 * Rejected as absolute: `scheme://...`, `//host...`, and anything starting with `http:` or
 * `https:`. Any other `word:rest` is taken as a path segment.
 */
private fun relativePath(path: String, base: String): String {
    require(!absoluteUrl.containsMatchIn(path)) { "path must be relative to $base, got '$path'" }
    return if (path.isEmpty() || path[0] in "/?#") path else "/$path"
}

/** Null is skipped; an `Iterable` or any array gives one value per non-null element (`id=1&id=2`). */
internal fun queryValuesOf(value: Any?): List<String> = when (value) {
    null -> emptyList()
    is Iterable<*> -> value.filterNotNull().map { it.toString() }
    is Array<*> -> value.filterNotNull().map { it.toString() }
    else -> if (value.javaClass.isArray) {
        (0 until java.lang.reflect.Array.getLength(value)).map { java.lang.reflect.Array.get(value, it).toString() }
    } else {
        listOf(value.toString())
    }
}

private val pathPlaceholder = Regex("\\{([^{}/]+)\\}")

/**
 * Replaces each `{name}` in [path] with the URL-encoded value from [pathParams]. Every
 * placeholder needs a value and every value needs a placeholder, so a typo fails here
 * instead of producing a wrong URL.
 */
internal fun expandPath(path: String, pathParams: Map<String, Any>): String {
    val names = pathPlaceholder.findAll(path).map { it.groupValues[1] }.toSet()
    require(names == pathParams.keys) {
        "Path '$path' has placeholders $names but pathParams has ${pathParams.keys}"
    }
    val expanded = pathPlaceholder.replace(path) { encodePathSegment(pathParams.getValue(it.groupValues[1]).toString()) }
    require('{' !in expanded && '}' !in expanded) { "Invalid path template '$path'" }
    return expanded
}

/**
 * URL-encodes [value] for use as one path segment: a space becomes `%20` and a slash `%2F`.
 * `pathParams` already does this; it is for a path you assemble yourself.
 */
fun encodePathSegment(value: String): String =
    URLEncoder.encode(value, StandardCharsets.UTF_8)
        .replace("+", "%20")
        .replace("%7E", "~")

internal fun encodeQueryComponent(value: String): String =
    URLEncoder.encode(value, StandardCharsets.UTF_8).replace("+", "%20")

