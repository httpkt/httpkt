package io.github.httpkt.core

import java.nio.charset.StandardCharsets
import java.time.Duration
import java.time.Instant
import java.util.Base64

private const val RECURSIVE_FETCH_MESSAGE = "Recursive authorization detected while fetching token."

/** A provider of a full HTTP authorization header value, including its scheme. */
fun interface Authorization {

    /** Returns the header value for the current request attempt. */
    fun headerValue(): String

    /**
     * Reports a 401 for [rejectedHeaderValue]. Return `true` to allow the client to retry once.
     * The default declines a retry. A caching provider can invalidate the rejected value here.
     */
    fun onUnauthorized(rejectedHeaderValue: String): Boolean = false

    companion object {
        /** Creates a fixed Basic header by encoding the credentials as UTF-8 before Base64. */
        fun basic(username: String, password: String): Authorization {
            val credentials = "$username:$password".toByteArray(StandardCharsets.UTF_8)
            val header = "Basic ${Base64.getEncoder().encodeToString(credentials)}"
            return Authorization { header }
        }

        /** Creates a fixed header from a bare token. */
        fun bearer(token: String): Authorization {
            val header = bearerHeader(token)
            return Authorization { header }
        }

        /** Calls [tokenProvider] for a bare token on each header lookup and declines retries. */
        fun bearer(tokenProvider: () -> String): Authorization =
            Authorization { bearerHeader(tokenProvider()) }

        /** Caches a header from [fetchToken] until a matching 401 invalidates it. */
        fun cachedBearer(fetchToken: () -> String): Authorization =
            CachedAuthorization(bearer(fetchToken)::headerValue)

        /**
         * Reuses a token until it reaches [refreshMargin] before expiry or a matching 401 arrives.
         * Calls [fetchToken] under a per-provider lock. Recursive fetches throw [IllegalStateException].
         *
         * @throws IllegalArgumentException if [refreshMargin] is negative.
         */
        fun expiringBearer(
            refreshMargin: Duration = AuthorizationSupport.defaultRefreshMargin,
            fetchToken: () -> ExpiringToken,
        ): Authorization = ExpiringAuthorization(refreshMargin, Instant::now, fetchToken = fetchToken)
    }
}

/**
 * Caches a full header value from [fetch]. A 401 invalidates only the matching header and
 * allows a retry. One fetch runs at a time under the provider's private lock. Same-thread
 * recursive fetches throw [IllegalStateException]. The fetch must not wait for another thread
 * that uses this provider.
 */
class CachedAuthorization(fetch: () -> String) : Authorization {
    private val delegate = fullHeaderCache(fetch, RECURSIVE_FETCH_MESSAGE)

    override fun headerValue(): String = delegate.headerValue()

    override fun onUnauthorized(rejectedHeaderValue: String): Boolean =
        delegate.onUnauthorized(rejectedHeaderValue)
}

/** A bare [token] and its expiry instant [expiresAt]. The string representation omits the token. */
class ExpiringToken(val token: String, val expiresAt: Instant) {

    /** Calculates the expiry from the current instant and the supplied lifetime. */
    constructor(token: String, expiresIn: Duration) : this(token, Instant.now().plus(expiresIn))

    override fun toString(): String = "ExpiringToken(expiresAt=$expiresAt)"
}

/** Integration support for the httpkt client modules' authorization facades. */
object AuthorizationSupport {
    /** The default interval before expiry at which a header lookup refreshes the token. */
    val defaultRefreshMargin: Duration = Duration.ofSeconds(30)

    /** Creates a full-header cache with the client's fixed, credential-free recursion diagnostic. */
    fun cachedAuthorization(fetch: () -> String, recursiveFetchMessage: String): Authorization =
        fullHeaderCache(fetch, recursiveFetchMessage)

    /** Creates an expiry-aware provider using the supplied clock and fixed recursion diagnostic. */
    fun expiringBearer(
        refreshMargin: Duration,
        now: () -> Instant,
        fetchToken: () -> ExpiringToken,
        recursiveFetchMessage: String,
    ): Authorization = ExpiringAuthorization(refreshMargin, now, recursiveFetchMessage, fetchToken)
}

internal class ExpiringAuthorization(
    refreshMargin: Duration = AuthorizationSupport.defaultRefreshMargin,
    now: () -> Instant,
    recursiveFetchMessage: String = RECURSIVE_FETCH_MESSAGE,
    fetchToken: () -> ExpiringToken,
) : Authorization {
    init {
        require(!refreshMargin.isNegative) { "refreshMargin must not be negative, got $refreshMargin" }
    }

    private val delegate = HeaderCache(
        fetch = fetchToken,
        headerOf = { bearerHeader(it.token) },
        isReusable = { now() < it.expiresAt.minus(refreshMargin) },
        recursiveFetchMessage = recursiveFetchMessage,
    )

    override fun headerValue(): String = delegate.headerValue()

    override fun onUnauthorized(rejectedHeaderValue: String): Boolean =
        delegate.onUnauthorized(rejectedHeaderValue)
}

private fun bearerHeader(token: String): String = "Bearer $token"

private fun fullHeaderCache(fetch: () -> String, recursiveFetchMessage: String): Authorization =
    HeaderCache(fetch, headerOf = { it }, isReusable = { true }, recursiveFetchMessage = recursiveFetchMessage)

private class HeaderCache<T : Any>(
    private val fetch: () -> T,
    private val headerOf: (T) -> String,
    private val isReusable: (T) -> Boolean,
    private val recursiveFetchMessage: String,
) : Authorization {
    private var current: T? = null
    private var fetching = false

    @Synchronized
    override fun headerValue(): String {
        current?.takeIf(isReusable)?.let { return headerOf(it) }
        check(!fetching) { recursiveFetchMessage }
        fetching = true
        return try {
            headerOf(fetch().also { current = it })
        } finally {
            fetching = false
        }
    }

    @Synchronized
    override fun onUnauthorized(rejectedHeaderValue: String): Boolean {
        if (current?.let(headerOf) == rejectedHeaderValue) {
            current = null
        }
        return true
    }
}
