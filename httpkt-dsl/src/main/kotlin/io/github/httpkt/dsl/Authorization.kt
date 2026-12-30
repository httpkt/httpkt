package io.github.httpkt.dsl

import io.github.httpkt.core.Authorization as CoreAuthorization
import io.github.httpkt.core.AuthorizationSupport
import io.github.httpkt.core.ExpiringToken as CoreExpiringToken
import java.time.Duration
import java.time.Instant

private const val RECURSIVE_FETCH_MESSAGE =
    "Recursive authorization detected while fetching token. Use withoutAuthorization() on the token request."

/**
 * Produces the full `Authorization` header value, scheme included (e.g. `"Bearer $token"`).
 * The library never decides the scheme; it only asks for the value when a request is sent.
 *
 * A plain lambda is enough for static or always-fresh credentials:
 * `authorization = { "Bearer ${fetchToken()}" }`.
 * Use [Authorization.cachedBearer] to fetch once and refresh only after a 401, and
 * [Authorization.expiringBearer] for tokens with a known lifetime.
 */
fun interface Authorization {

    /** Called once per sent request. */
    fun headerValue(): String

    /**
     * Called when the server answers 401 to a request that carried [rejectedHeaderValue].
     * Return `true` to resend the request once with a fresh [headerValue]. The default never
     * retries, which is right for static credentials. A cache can compare [rejectedHeaderValue]
     * with what it holds, so a late 401 for an old token does not discard a newer one.
     */
    fun onUnauthorized(rejectedHeaderValue: String): Boolean = false

    companion object {
        /** Static HTTP Basic authentication (`Basic <base64(username:password)>`). */
        fun basic(username: String, password: String): Authorization =
            Authorization(CoreAuthorization.basic(username, password)::headerValue)

        /** Static Bearer token (`Bearer <token>`). */
        fun bearer(token: String): Authorization =
            Authorization(CoreAuthorization.bearer(token)::headerValue)

        /** Asks [tokenProvider] for a bare token before every request. Never retries. */
        fun bearer(tokenProvider: () -> String): Authorization =
            Authorization(CoreAuthorization.bearer(tokenProvider)::headerValue)

        /** Fetches a bare Bearer token once, caches `Bearer <token>`, and refreshes once on HTTP 401. */
        fun cachedBearer(fetchToken: () -> String): Authorization =
            CachedAuthorization(CoreAuthorization.bearer(fetchToken)::headerValue)

        /**
         * For tokens that say when they expire, such as OAuth access tokens with `expires_in`.
         * [fetchToken] is called for the first request, again when the token is within
         * [refreshMargin] of its expiry, and again after a 401. Concurrent requests share one fetch.
         *
         * ```
         * Authorization.expiringBearer {
         *     val response = tokenEndpoint.fetch()
         *     ExpiringToken(response.accessToken, expiresIn = Duration.ofSeconds(response.expiresIn))
         * }
         * ```
         *
         * Fetch the token with a client that has no authorization, or with
         * [RequestDsl.withoutAuthorization], otherwise the token request would try to authorize itself.
         *
         * @param refreshMargin how long before the expiry a new token is fetched, so a request never
         * leaves with a token that expires on the way. Must not be negative.
         */
        fun expiringBearer(
            refreshMargin: Duration = AuthorizationSupport.defaultRefreshMargin,
            fetchToken: () -> ExpiringToken,
        ): Authorization = ExpiringAuthorization(refreshMargin, Instant::now, fetchToken)
    }
}

/**
 * A bare token (without `Bearer `) and the moment it stops being valid; see
 * [Authorization.expiringBearer]. `toString()` leaves the token out, so it is safe to log.
 */
class ExpiringToken(val token: String, val expiresAt: Instant) {

    /** For a token response that gives a lifetime (`expires_in`) instead of a point in time. */
    constructor(token: String, expiresIn: Duration) : this(token, CoreExpiringToken(token, expiresIn).expiresAt)

    override fun toString(): String = toCoreToken().toString()
}

private fun ExpiringToken.toCoreToken(): CoreExpiringToken = CoreExpiringToken(token, expiresAt)

/** The implementation behind [Authorization.expiringBearer]; [now] is replaceable for tests. */
internal class ExpiringAuthorization(
    refreshMargin: Duration,
    now: () -> Instant,
    fetchToken: () -> ExpiringToken,
) : Authorization {
    private val delegate = AuthorizationSupport.expiringBearer(
        refreshMargin = refreshMargin,
        now = now,
        fetchToken = { fetchToken().toCoreToken() },
        recursiveFetchMessage = RECURSIVE_FETCH_MESSAGE,
    )

    override fun headerValue(): String = delegate.headerValue()

    override fun onUnauthorized(rejectedHeaderValue: String): Boolean =
        delegate.onUnauthorized(rejectedHeaderValue)
}

/**
 * Caches the header value from [fetch] until the server rejects it with a 401, then
 * fetches again and lets the request be retried once. Concurrent first calls wait for a
 * single fetch rather than each fetching their own.
 *
 * Fetch the token with a client that has no authorization, or with
 * [RequestDsl.withoutAuthorization], otherwise the token request would try to authorize itself.
 *
 * The lock is held while [fetch] runs, so other requests wait for the token instead of each
 * fetching one. [fetch] must therefore not hand the work to another thread that uses this same
 * authorization: that thread would wait for the lock forever.
 */
class CachedAuthorization(fetch: () -> String) : Authorization {
    private val delegate = AuthorizationSupport.cachedAuthorization(fetch, RECURSIVE_FETCH_MESSAGE)

    override fun headerValue(): String = delegate.headerValue()

    override fun onUnauthorized(rejectedHeaderValue: String): Boolean =
        delegate.onUnauthorized(rejectedHeaderValue)
}
