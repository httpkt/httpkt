package io.github.httpkt.dsl

import com.fasterxml.jackson.databind.ObjectMapper
import com.fasterxml.jackson.module.kotlin.jacksonTypeRef
import java.net.URI
import java.net.http.HttpClient
import java.net.http.HttpHeaders
import java.net.http.HttpResponse
import java.time.Duration

/**
 * A client for one API: a base URL plus what every request to it shares. Each of [get], [head],
 * [options], [post], [put], [patch] and [delete] sends one request and returns the JDK's own `HttpResponse<String>`;
 * read it with [bodyAs], [bodyAsOrNull] or [header]. A client is safe to share between threads.
 *
 * ```
 * val api = HttpKt("https://api.example.com/v1", authorization = Authorization.bearer(token))
 * val order: Order = api.get("/orders/{id}", 42) { queryParam("expand", "lines") }.bodyAs()
 * ```
 *
 * This constructor takes your own `HttpClient`, for when you need a proxy, an SSL context, an
 * executor or control over its lifetime. The other constructor builds one for you.
 *
 * @param httpClient used for every request and never closed by this class.
 * @param authorization asked for the full `Authorization` header value each time a request
 * is sent. A lambda works for static or always-fresh credentials; [CachedAuthorization]
 * fetches once and refreshes after a 401. A request can replace it with
 * [RequestDsl.authorization] or drop it with [RequestDsl.withoutAuthorization].
 * @param baseUrl scheme and host, optionally with a port, a path prefix and a query string that
 * is sent with every request (`https://api.example.com/v1?api-version=2`).
 * @param objectMapper serializes [RequestDsl.json] bodies and deserializes [bodyAs] results for
 * responses from this client. Each client gets its own copy of the default unless you pass one,
 * so reconfiguring it never affects another client.
 * @param defaultHeaders sent with every request. A request replaces one by calling
 * [RequestDsl.header] with the same name. `Content-Type` and `Authorization` are rejected.
 * @param requestTimeout the timeout of each request unless the request sets its own.
 */
class HttpClientDsl(
    val baseUrl: String,
    internal val httpClient: HttpClient,
    internal val authorization: Authorization? = null,
    val objectMapper: ObjectMapper = defaultObjectMapper(),
    defaultHeaders: Map<String, String> = emptyMap(),
    val requestTimeout: Duration = Duration.ofSeconds(30),
) {
    /** A copy, so later changes to the map that was passed in cannot slip past the header check. */
    val defaultHeaders: Map<String, String> = defaultHeaders.toMap()

    private val baseUri: URI = URI.create(baseUrl)

    init {
        require(!baseUri.scheme.isNullOrBlank() && !baseUri.host.isNullOrBlank()) {
            "baseUrl must include scheme and host, got '$baseUrl'"
        }
        require(!requestTimeout.isZero && !requestTimeout.isNegative) {
            "requestTimeout must be positive, got $requestTimeout"
        }
        this.defaultHeaders.keys.forEach { requireOrdinaryHeader(it, setWith = "defaultHeaders") }
    }

    /**
     * Builds the `HttpClient` itself: it follows redirects (never from HTTPS to HTTP) and gives up
     * connecting after [connectTimeout]. The other parameters are described on the class.
     */
    constructor(
        baseUrl: String,
        connectTimeout: Duration = Duration.ofSeconds(30),
        authorization: Authorization? = null,
        objectMapper: ObjectMapper = defaultObjectMapper(),
        defaultHeaders: Map<String, String> = emptyMap(),
        requestTimeout: Duration = Duration.ofSeconds(30),
    ) : this(
        baseUrl = baseUrl,
        httpClient = HttpClient.newBuilder()
            .connectTimeout(connectTimeout)
            .followRedirects(HttpClient.Redirect.NORMAL)
            .build(),
        authorization = authorization,
        objectMapper = objectMapper,
        defaultHeaders = defaultHeaders,
        requestTimeout = requestTimeout,
    )

    /**
     * Sends a GET. [path] is relative to [baseUrl] and may contain `{placeholders}`, filled in order
     * from [uriVariables] and URL-encoded. [configure] adds headers, query parameters and a timeout.
     * The response is returned whatever its status; [bodyAs] is what throws on a non-2xx.
     *
     * @throws IllegalArgumentException if [path] is an absolute URL or the number of
     * [uriVariables] does not match the placeholders.
     * @throws java.io.IOException if the request could not be sent or timed out.
     */
    fun get(path: String, vararg uriVariables: Any, configure: RequestDsl.() -> Unit = {}): HttpResponse<String> =
        send(HttpMethod.GET, path, uriVariables, configure)

    /** Sends a POST. Set the body in [configure] with `json`, `form` or `body`. Otherwise as [get]. */
    fun post(path: String, vararg uriVariables: Any, configure: RequestDsl.() -> Unit = {}): HttpResponse<String> =
        send(HttpMethod.POST, path, uriVariables, configure)

    /** Sends a PUT. Set the body in [configure] with `json`, `form` or `body`. Otherwise as [get]. */
    fun put(path: String, vararg uriVariables: Any, configure: RequestDsl.() -> Unit = {}): HttpResponse<String> =
        send(HttpMethod.PUT, path, uriVariables, configure)

    /** Sends a PATCH. Set the body in [configure] with `json`, `form` or `body`. Otherwise as [get]. */
    fun patch(path: String, vararg uriVariables: Any, configure: RequestDsl.() -> Unit = {}): HttpResponse<String> =
        send(HttpMethod.PATCH, path, uriVariables, configure)

    /** Sends a DELETE. Like GET it cannot have a body. Otherwise as [get]. */
    fun delete(path: String, vararg uriVariables: Any, configure: RequestDsl.() -> Unit = {}): HttpResponse<String> =
        send(HttpMethod.DELETE, path, uriVariables, configure)

    /**
     * Sends a HEAD, to check that a resource exists or read its headers without downloading a
     * body. Like GET it cannot have a body, and the response body is empty. Read the result with
     * `statusCode()`, `headers()` or [header]. Otherwise as [get].
     */
    fun head(path: String, vararg uriVariables: Any, configure: RequestDsl.() -> Unit = {}): HttpResponse<String> =
        send(HttpMethod.HEAD, path, uriVariables, configure)

    /**
     * Sends an OPTIONS, to find out which methods a resource allows (the `Allow` header) or what
     * the server supports. Like GET it cannot have a body. Read the result with `statusCode()`,
     * `headers()` or [header]. Otherwise as [get].
     */
    fun options(path: String, vararg uriVariables: Any, configure: RequestDsl.() -> Unit = {}): HttpResponse<String> =
        send(HttpMethod.OPTIONS, path, uriVariables, configure)

    private fun send(
        method: HttpMethod,
        path: String,
        uriVariables: Array<out Any>,
        configure: RequestDsl.() -> Unit,
    ): HttpResponse<String> {
        val uri = joinUrl(baseUri, UriExpander.expand(relativePath(path, "baseUrl"), *uriVariables))
        return RequestDsl(method, httpClient, authorization, objectMapper, defaultHeaders, requestTimeout)
            .apply(configure)
            .exchange(uri)
    }
}

/**
 * The name to use for [HttpClientDsl] in new code: a client for one HTTP API.
 *
 * ```
 * val shop = HttpKt("https://api.shop.example")
 * ```
 *
 * It is the same class, so the two names can be mixed freely.
 */
typealias HttpKt = HttpClientDsl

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

/**
 * Appends [path] to [base] part by part: the paths are joined with exactly one slash, the query
 * strings are combined, and the fragment of [path] wins. Joining the two as text would put the
 * path inside the base URL's query or fragment.
 */
private fun joinUrl(base: URI, path: URI): URI {
    require(path.scheme == null && path.rawAuthority == null) { "path must be relative to baseUrl, got '$path'" }
    val basePath = base.rawPath.orEmpty()
    val subPath = path.rawPath.orEmpty()
    val joinedPath = when {
        subPath.isEmpty() -> basePath
        subPath.startsWith("/") -> basePath.trimEnd('/') + subPath
        else -> basePath.trimEnd('/') + "/" + subPath
    }
    val query = listOfNotNull(base.rawQuery, path.rawQuery).filter { it.isNotEmpty() }.joinToString("&")
    val fragment = path.rawFragment ?: base.rawFragment
    return URI.create(buildString {
        append(base.scheme).append("://").append(base.rawAuthority)
        append(joinedPath)
        if (query.isNotEmpty()) append('?').append(query)
        if (fragment != null) append('#').append(fragment)
    })
}

/**
 * A response with a status outside `200..299`. [method] and [uri] name the request when the
 * exception comes from [bodyAs]. The message names the method, host and path, but never the
 * query string, the user info or the response [body], so it is safe to log; [uri] has the rest.
 * [headers], [header] and [headerValues] give the response headers; their values never appear
 * in the message or `toString()`.
 */
class HttpStatusException @PublishedApi internal constructor(
    val status: Int,
    val body: String,
    val method: String?,
    val uri: URI?,
    @PublishedApi internal val objectMapper: ObjectMapper,
) : RuntimeException(statusMessage(status, method, uri)) {

    /**
     * For your own code and tests. [bodyAs] then deserializes with the library's default mapper,
     * and [headers] is empty.
     */
    constructor(status: Int, body: String, method: String? = null, uri: URI? = null) :
        this(status, body, method, uri, dslObjectMapper)

    /**
     * Used by the inline [HttpResponse.bodyAs] and by [toStatusException] to keep the response
     * headers; not a supported entry point for Java callers. A `null` [responseHeaders] reads as
     * empty headers.
     */
    @PublishedApi
    internal constructor(
        status: Int,
        body: String,
        method: String?,
        uri: URI?,
        objectMapper: ObjectMapper,
        responseHeaders: HttpHeaders?,
    ) : this(status, body, method, uri, objectMapper) {
        storedHeaders = responseHeaders
    }

    // Kept out of Java serialization: HttpHeaders is not Serializable and its values may be
    // sensitive. After deserialization it is null, which [headers] reads as empty.
    @Transient
    private var storedHeaders: HttpHeaders? = null

    /**
     * The headers of the response that caused this exception, for example `Retry-After`,
     * `WWW-Authenticate` or `Link`. This is the response's own immutable `HttpHeaders`, not a
     * copy; after a followed redirect it holds the final response's headers. Never `null`; empty
     * for an exception built with a constructor or restored by Java deserialization, and for one
     * thrown by an inline [HttpResponse.bodyAs] compiled against an earlier version until that
     * caller is recompiled.
     *
     * Header values may be sensitive (`Set-Cookie`, tokens in custom headers). They are never part
     * of the exception's message or `toString()` and are left out of Java serialization; do not
     * log them wholesale either.
     */
    val headers: HttpHeaders
        get() = storedHeaders ?: noHeaders

    /** The first value of the response header [name] (case-insensitive), or `null` when it is absent. */
    fun header(name: String): String? = headers.firstValue(name).orElse(null)

    /**
     * All values of the response header [name] (case-insensitive) in received order, or an empty
     * list when it is absent. Values are returned as received, without splitting on commas.
     */
    fun headerValues(name: String): List<String> = headers.allValues(name)

    /**
     * The error [body] as [T], with the same rules as [HttpResponse.bodyAs]: `String` is the raw
     * text, an empty body is `null` when [T] is nullable, anything else is deserialized from JSON,
     * for example into the API's error type.
     * A JSON value deserialized to `null` throws [IllegalStateException] when [T] is non-nullable.
     */
    inline fun <reified T> bodyAs(): T = convertBody(body, status, objectMapper)
}

/** The headers of an exception that was not built from a response. */
private val noHeaders: HttpHeaders = HttpHeaders.of(emptyMap()) { _, _ -> true }

private fun statusMessage(status: Int, method: String?, uri: URI?): String =
    if (method == null || uri == null) "HTTP status $status" else "HTTP status $status for $method ${uri.withoutSecrets()}"

/**
 * What [HttpClientDsl] returns: the JDK response, plus the client's `ObjectMapper` so that
 * [bodyAs] deserializes with the same configuration that serialized the request.
 */
@PublishedApi
internal class MappedHttpResponse(
    private val delegate: HttpResponse<String>,
    val objectMapper: ObjectMapper,
) : HttpResponse<String> by delegate {
    // Keep the JDK response format while omitting the query, user info and fragment.
    override fun toString(): String {
        val request = delegate.request()
        val method = request?.method().orEmpty()
        val uri = request?.uri()?.withoutSecrets().orEmpty()
        return "($method $uri) ${statusCode()}"
    }

    // Equal only to another wrapper of the same response: claiming equality with the raw JDK
    // response could not be symmetric.
    override fun equals(other: Any?): Boolean = other is MappedHttpResponse && delegate == other.delegate
    override fun hashCode(): Int = delegate.hashCode()
}

@PublishedApi
internal fun HttpResponse<String>.objectMapper(): ObjectMapper =
    (this as? MappedHttpResponse)?.objectMapper ?: dslObjectMapper

/**
 * Returns the body of a `2xx` response as [T]: `Unit` ignores the body, `String` returns the raw
 * text unparsed (also when it is empty or blank), and any other type is deserialized from JSON.
 * An empty body or a JSON value deserialized to `null` gives `null` when [T] is nullable and
 * throws [IllegalStateException] for other JSON result types. Throws [HttpStatusException] for
 * any status outside `200..299`.
 */
inline fun <reified T> HttpResponse<String>.bodyAs(): T {
    val status = statusCode()
    val content = body().orEmpty()
    val objectMapper = objectMapper()
    if (status !in 200..299) {
        throw HttpStatusException(status, content, request().method(), request().uri(), objectMapper, headers())
    }
    return convertBody(content, status, objectMapper)
}

@PublishedApi
internal inline fun <reified T> convertBody(content: String, status: Int, objectMapper: ObjectMapper): T {
    if (T::class == Unit::class) {
        return Unit as T
    }
    if (T::class == String::class) {
        return (if (content.isEmpty() && null is T) null else content) as T
    }
    if (content.isBlank()) {
        if (null is T) return null as T
        throw IllegalStateException("Cannot deserialize empty response body (HTTP $status) to ${T::class.simpleName}")
    }
    val decoded = objectMapper.readValue(content, jacksonTypeRef<T>())
    check(decoded != null || null is T) {
        "Response body deserialized to null (HTTP $status) for non-nullable ${T::class.simpleName}"
    }
    return decoded
}

/**
 * Returns this response when its status is `200..299` and throws [HttpStatusException] otherwise,
 * for when the body does not matter or you want something else from the response:
 *
 * ```
 * val location = shop.post("/orders") { json(order) }.requireSuccess().header("Location")
 * ```
 */
fun HttpResponse<String>.requireSuccess(): HttpResponse<String> {
    if (statusCode() !in 200..299) throw toStatusException()
    return this
}

/** The first value of the response header [name] (case-insensitive), or `null` when it is absent. */
fun HttpResponse<*>.header(name: String): String? = headers().firstValue(name).orElse(null)

/** All values of the response header [name] (case-insensitive) in received order, or an empty list when it is absent. */
fun HttpResponse<*>.headerValues(name: String): List<String> = headers().allValues(name)

/**
 * The exception [bodyAs] would throw for this response, whatever its status. Use it when you
 * branch on the status yourself and want the same message, `method`, `uri`, response headers and
 * error-body handling as the library gives.
 */
fun HttpResponse<String>.toStatusException(): HttpStatusException =
    HttpStatusException(statusCode(), body().orEmpty(), request().method(), request().uri(), objectMapper(), headers())

/**
 * Like [bodyAs], but a `404` gives `null` instead of an [HttpStatusException], as does an empty
 * `2xx` body. Every other status outside `200..299` still throws.
 */
inline fun <reified T : Any> HttpResponse<String>.bodyAsOrNull(): T? =
    if (statusCode() == 404) null else bodyAs<T?>()
