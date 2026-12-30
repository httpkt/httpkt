package io.github.httpkt.core

import java.time.Duration
import java.time.Instant
import java.util.concurrent.CountDownLatch
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertSame
import kotlin.test.assertTrue

class AuthorizationTest {

    @Test
    fun basicEncodesAscii() {
        val auth = Authorization.basic("alice", "pass1")

        assertEquals("Basic YWxpY2U6cGFzczE=", auth.headerValue())
        assertEquals("Basic YWxpY2U6cGFzczE=", auth.headerValue())
    }

    @Test
    fun basicEncodesUtf8() {
        val auth = Authorization.basic("åse", "pø")

        assertEquals("Basic w6VzZTpww7g=", auth.headerValue())
    }

    @Test
    fun basicDeclinesRetry() {
        val auth = Authorization.basic("alice", "pass1")
        val header = auth.headerValue()

        assertFalse(auth.onUnauthorized(header))
    }

    @Test
    fun samDeclinesRetry() {
        val auth = Authorization { "Custom tok-1" }

        assertEquals("Custom tok-1", auth.headerValue())
        assertFalse(auth.onUnauthorized("Custom tok-1"))
    }

    @Test
    fun staticBearerReusesHeader() {
        val auth = Authorization.bearer("tok-static")

        assertEquals("Bearer tok-static", auth.headerValue())
        assertEquals("Bearer tok-static", auth.headerValue())
    }

    @Test
    fun staticBearerDeclinesRetry() {
        val auth = Authorization.bearer("tok-static")

        assertFalse(auth.onUnauthorized("Bearer tok-static"))
    }

    @Test
    fun dynamicBearerFetchesPerCall() {
        var calls = 0
        val auth = Authorization.bearer { "tok-${++calls}" }

        assertEquals("Bearer tok-1", auth.headerValue())
        assertEquals("Bearer tok-2", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun dynamicBearerDeclinesRetry() {
        var calls = 0
        val auth = Authorization.bearer { "tok-${++calls}" }
        val header = auth.headerValue()

        assertFalse(auth.onUnauthorized(header))
        assertEquals(1, calls)
    }

    @Test
    fun cachedBearerAddsSchemeAndReusesHeader() {
        var calls = 0
        val auth = Authorization.cachedBearer { "tok-${++calls}" }

        assertEquals("Bearer tok-1", auth.headerValue())
        assertEquals("Bearer tok-1", auth.headerValue())
        assertEquals(1, calls)
    }

    @Test
    fun cachedAuthorizationKeepsFullHeader() {
        var calls = 0
        val auth = CachedAuthorization { "Custom scheme-${++calls}" }

        assertEquals("Custom scheme-1", auth.headerValue())
        assertEquals("Custom scheme-1", auth.headerValue())
        assertEquals(1, calls)
    }

    @Test
    fun cachedConcurrentFirstCallsShareFetch() {
        val calls = AtomicInteger()
        val inFetch = CountDownLatch(1)
        val releaseFetch = CountDownLatch(1)
        val auth = Authorization.cachedBearer {
            val count = calls.incrementAndGet()
            if (count == 1) {
                inFetch.countDown()
                assertTrue(releaseFetch.await(5, TimeUnit.SECONDS))
            }
            "tok-$count"
        }

        val (first, second) = runContendedCalls(auth, inFetch, releaseFetch)

        assertEquals("Bearer tok-1", first)
        assertEquals("Bearer tok-1", second)
        assertEquals(1, calls.get())
    }

    @Test
    fun cachedConcurrentCallsShareRefreshAfterRejection() {
        val calls = AtomicInteger()
        val inRefresh = CountDownLatch(1)
        val releaseRefresh = CountDownLatch(1)
        val auth = Authorization.cachedBearer {
            val count = calls.incrementAndGet()
            if (count == 2) {
                inRefresh.countDown()
                assertTrue(releaseRefresh.await(5, TimeUnit.SECONDS))
            }
            "tok-$count"
        }

        assertEquals("Bearer tok-1", auth.headerValue())
        assertTrue(auth.onUnauthorized("Bearer tok-1"))

        val (first, second) = runContendedCalls(auth, inRefresh, releaseRefresh)

        assertEquals("Bearer tok-2", first)
        assertEquals("Bearer tok-2", second)
        assertEquals(2, calls.get())
    }

    @Test
    fun cachedMatchingRejectionClearsCurrent() {
        var calls = 0
        val auth = Authorization.cachedBearer { "tok-${++calls}" }

        assertEquals("Bearer tok-1", auth.headerValue())
        assertTrue(auth.onUnauthorized("Bearer tok-1"))
        assertEquals("Bearer tok-2", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun cachedStaleRejectionKeepsReplacement() {
        var calls = 0
        val auth = Authorization.cachedBearer { "tok-${++calls}" }

        assertEquals("Bearer tok-1", auth.headerValue())
        assertTrue(auth.onUnauthorized("Bearer tok-1"))
        assertEquals("Bearer tok-2", auth.headerValue())
        assertTrue(auth.onUnauthorized("Bearer tok-1"))
        assertEquals("Bearer tok-2", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun cachedEmptyRejectionAllowsRetry() {
        var calls = 0
        val auth = Authorization.cachedBearer { "tok-${++calls}" }

        assertTrue(auth.onUnauthorized("Bearer tok-0"))
        assertEquals("Bearer tok-1", auth.headerValue())
        assertEquals(1, calls)
    }

    @Test
    fun expiringBearerAddsSchemeWithDefaultMargin() {
        assertEquals(Duration.ofSeconds(30), AuthorizationSupport.defaultRefreshMargin)

        var calls = 0
        val auth = Authorization.expiringBearer {
            ExpiringToken("tok-${++calls}", Instant.now().plusSeconds(300))
        }

        assertEquals("Bearer tok-1", auth.headerValue())
        assertEquals("Bearer tok-1", auth.headerValue())
        assertEquals(1, calls)
    }

    @Test
    fun expiringExplicitMarginRefreshesAtCutoff() {
        var clock = Instant.parse("2026-11-28T10:00:00Z")
        var calls = 0
        val auth = ExpiringAuthorization(
            refreshMargin = Duration.ofSeconds(10),
            now = { clock },
        ) {
            ExpiringToken("tok-${++calls}", clock.plusSeconds(60))
        }

        assertEquals("Bearer tok-1", auth.headerValue())
        clock = clock.plusSeconds(49)
        assertEquals("Bearer tok-1", auth.headerValue())
        clock = clock.plusSeconds(1)
        assertEquals("Bearer tok-2", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun expiringDefaultMarginRefreshesAtThirtySeconds() {
        var clock = Instant.parse("2026-11-28T10:00:00Z")
        var calls = 0
        val auth = ExpiringAuthorization(now = { clock }) {
            ExpiringToken("tok-${++calls}", clock.plusSeconds(120))
        }

        assertEquals("Bearer tok-1", auth.headerValue())
        clock = clock.plusSeconds(89)
        assertEquals("Bearer tok-1", auth.headerValue())
        clock = clock.plusSeconds(1)
        assertEquals("Bearer tok-2", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun expiringZeroMarginRefreshesAtExpiry() {
        var clock = Instant.parse("2026-11-28T10:00:00Z")
        var calls = 0
        val auth = ExpiringAuthorization(
            refreshMargin = Duration.ZERO,
            now = { clock },
        ) {
            ExpiringToken("tok-${++calls}", clock.plusSeconds(60))
        }

        assertEquals("Bearer tok-1", auth.headerValue())
        clock = clock.plusSeconds(59)
        assertEquals("Bearer tok-1", auth.headerValue())
        clock = clock.plusSeconds(1)
        assertEquals("Bearer tok-2", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun expiringReturnsNewTokenInsideMargin() {
        val clock = Instant.parse("2026-11-28T10:00:00Z")
        var calls = 0
        val auth = ExpiringAuthorization(
            refreshMargin = Duration.ofSeconds(30),
            now = { clock },
        ) {
            ExpiringToken("tok-${++calls}", clock.plusSeconds(20))
        }

        assertEquals("Bearer tok-1", auth.headerValue())
        assertEquals("Bearer tok-2", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun expiringConcurrentFirstCallsShareFetch() {
        val clock = Instant.parse("2026-11-28T10:00:00Z")
        val calls = AtomicInteger()
        val inFetch = CountDownLatch(1)
        val releaseFetch = CountDownLatch(1)
        val auth = ExpiringAuthorization(
            refreshMargin = Duration.ofSeconds(30),
            now = { clock },
        ) {
            val count = calls.incrementAndGet()
            if (count == 1) {
                inFetch.countDown()
                assertTrue(releaseFetch.await(5, TimeUnit.SECONDS))
            }
            ExpiringToken("tok-$count", clock.plusSeconds(60))
        }

        val (first, second) = runContendedCalls(auth, inFetch, releaseFetch)

        assertEquals("Bearer tok-1", first)
        assertEquals("Bearer tok-1", second)
        assertEquals(1, calls.get())
    }

    @Test
    fun expiringConcurrentCallsShareExpiryRefresh() {
        var clock = Instant.parse("2026-11-28T10:00:00Z")
        val calls = AtomicInteger()
        val inRefresh = CountDownLatch(1)
        val releaseRefresh = CountDownLatch(1)
        val auth = ExpiringAuthorization(
            refreshMargin = Duration.ofSeconds(30),
            now = { clock },
        ) {
            val count = calls.incrementAndGet()
            if (count == 2) {
                inRefresh.countDown()
                assertTrue(releaseRefresh.await(5, TimeUnit.SECONDS))
            }
            ExpiringToken("tok-$count", clock.plusSeconds(60))
        }

        assertEquals("Bearer tok-1", auth.headerValue())
        clock = clock.plusSeconds(30)

        val (first, second) = runContendedCalls(auth, inRefresh, releaseRefresh)

        assertEquals("Bearer tok-2", first)
        assertEquals("Bearer tok-2", second)
        assertEquals(2, calls.get())
    }

    @Test
    fun expiringMatchingRejectionRefreshesBeforeExpiry() {
        val clock = Instant.parse("2026-11-28T10:00:00Z")
        var calls = 0
        val auth = ExpiringAuthorization(
            refreshMargin = Duration.ofSeconds(30),
            now = { clock },
        ) {
            ExpiringToken("tok-${++calls}", clock.plusSeconds(120))
        }

        assertEquals("Bearer tok-1", auth.headerValue())
        assertTrue(auth.onUnauthorized("Bearer tok-1"))
        assertEquals("Bearer tok-2", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun expiringStaleRejectionKeepsReplacement() {
        val clock = Instant.parse("2026-11-28T10:00:00Z")
        var calls = 0
        val auth = ExpiringAuthorization(
            refreshMargin = Duration.ofSeconds(30),
            now = { clock },
        ) {
            ExpiringToken("tok-${++calls}", clock.plusSeconds(120))
        }

        assertEquals("Bearer tok-1", auth.headerValue())
        assertTrue(auth.onUnauthorized("Bearer tok-1"))
        assertEquals("Bearer tok-2", auth.headerValue())
        assertTrue(auth.onUnauthorized("Bearer tok-1"))
        assertEquals("Bearer tok-2", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun expiringEmptyRejectionAllowsRetry() {
        val clock = Instant.parse("2026-11-28T10:00:00Z")
        var calls = 0
        val auth = ExpiringAuthorization(
            refreshMargin = Duration.ofSeconds(30),
            now = { clock },
        ) {
            ExpiringToken("tok-${++calls}", clock.plusSeconds(120))
        }

        assertTrue(auth.onUnauthorized("Bearer tok-0"))
        assertEquals("Bearer tok-1", auth.headerValue())
        assertEquals(1, calls)
    }

    @Test
    fun expiringMatchingRejectionClearsExpiredEntry() {
        val start = Instant.parse("2026-11-28T10:00:00Z")
        var clock = start
        var calls = 0
        val auth = ExpiringAuthorization(
            refreshMargin = Duration.ofSeconds(30),
            now = { clock },
        ) {
            ExpiringToken("tok-${++calls}", start.plusSeconds(60))
        }

        assertEquals("Bearer tok-1", auth.headerValue())
        clock = start.plusSeconds(61)
        assertTrue(auth.onUnauthorized("Bearer tok-1"))
        clock = start
        assertEquals("Bearer tok-2", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun cachedRecursionIsRejectedAndRecovers() {
        lateinit var auth: Authorization
        var calls = 0
        auth = Authorization.cachedBearer {
            calls++
            if (calls == 1) auth.headerValue() else "tok-ok"
        }

        val error = assertFailsWith<IllegalStateException> { auth.headerValue() }

        assertEquals("Recursive authorization detected while fetching token.", error.message)
        assertEquals("Bearer tok-ok", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun expiringRecursionIsRejectedAndRecovers() {
        lateinit var auth: Authorization
        var calls = 0
        auth = Authorization.expiringBearer {
            calls++
            if (calls == 1) {
                auth.headerValue()
            }
            ExpiringToken("tok-ok", Duration.ofSeconds(60))
        }

        val error = assertFailsWith<IllegalStateException> { auth.headerValue() }

        assertEquals("Recursive authorization detected while fetching token.", error.message)
        assertEquals("Bearer tok-ok", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun supportCachedAuthorizationUsesCustomRecursionMessage() {
        lateinit var auth: Authorization
        var calls = 0
        auth = AuthorizationSupport.cachedAuthorization(
            fetch = {
                calls++
                if (calls == 1) auth.headerValue() else "Custom tok-ok"
            },
            recursiveFetchMessage = "Custom cached recursion advice.",
        )

        val error = assertFailsWith<IllegalStateException> { auth.headerValue() }

        assertEquals("Custom cached recursion advice.", error.message)
        assertEquals("Custom tok-ok", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun supportExpiringBearerUsesCustomRecursionMessage() {
        val clock = Instant.parse("2026-11-28T10:00:00Z")
        lateinit var auth: Authorization
        var calls = 0
        auth = AuthorizationSupport.expiringBearer(
            refreshMargin = Duration.ofSeconds(30),
            now = { clock },
            fetchToken = {
                calls++
                if (calls == 1) {
                    auth.headerValue()
                }
                ExpiringToken("tok-ok", clock.plusSeconds(60))
            },
            recursiveFetchMessage = "Custom expiring recursion advice.",
        )

        val error = assertFailsWith<IllegalStateException> { auth.headerValue() }

        assertEquals("Custom expiring recursion advice.", error.message)
        assertEquals("Bearer tok-ok", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun cachedProviderFailureIsPropagatedAndCanRetry() {
        val boom = IllegalStateException("provider down")
        var calls = 0
        val auth = Authorization.cachedBearer {
            calls++
            if (calls == 1) throw boom else "tok-ok"
        }

        val thrown = assertFailsWith<IllegalStateException> { auth.headerValue() }

        assertSame(boom, thrown)
        assertEquals("Bearer tok-ok", auth.headerValue())
        assertEquals(2, calls)
    }

    @Test
    fun expiringRefreshFailureIsPropagatedAndCanRetry() {
        var clock = Instant.parse("2026-11-28T10:00:00Z")
        val boom = IllegalStateException("refresh down")
        var calls = 0
        val auth = ExpiringAuthorization(
            refreshMargin = Duration.ofSeconds(30),
            now = { clock },
        ) {
            calls++
            if (calls == 2) throw boom
            ExpiringToken("tok-$calls", clock.plusSeconds(60))
        }

        assertEquals("Bearer tok-1", auth.headerValue())
        clock = clock.plusSeconds(30)

        val thrown = assertFailsWith<IllegalStateException> { auth.headerValue() }

        assertSame(boom, thrown)
        assertEquals("Bearer tok-3", auth.headerValue())
        assertEquals(3, calls)
    }

    @Test
    fun expiringNegativeMarginIsRejectedBeforeFetch() {
        var calls = 0

        val error = assertFailsWith<IllegalArgumentException> {
            Authorization.expiringBearer(refreshMargin = Duration.ofSeconds(-1)) {
                calls++
                ExpiringToken("tok-1", Duration.ofSeconds(60))
            }
        }

        assertEquals("refreshMargin must not be negative, got PT-1S", error.message)
        assertEquals(0, calls)
    }

    @Test
    fun expiringTokenStoresAbsoluteExpiry() {
        val expiry = Instant.parse("2026-11-28T12:00:00Z")
        val token = ExpiringToken("tok-abs", expiry)

        assertEquals("tok-abs", token.token)
        assertEquals(expiry, token.expiresAt)
    }

    @Test
    fun expiringTokenDurationUsesCurrentInstant() {
        val lifetime = Duration.ofSeconds(90)
        val before = Instant.now()
        val token = ExpiringToken("tok-dur", lifetime)
        val after = Instant.now()

        assertEquals("tok-dur", token.token)
        assertFalse(token.expiresAt.isBefore(before.plus(lifetime)))
        assertFalse(token.expiresAt.isAfter(after.plus(lifetime)))
    }

    @Test
    fun expiringTokenRedactsToken() {
        val expiry = Instant.parse("2026-11-28T12:00:00Z")
        val token = ExpiringToken("secret-tok", expiry)

        assertEquals("ExpiringToken(expiresAt=$expiry)", token.toString())
    }

    private fun runContendedCalls(
        auth: Authorization,
        inFetch: CountDownLatch,
        releaseFetch: CountDownLatch,
    ): Pair<String, String> {
        val firstTask = FutureTask { auth.headerValue() }
        val secondTask = FutureTask { auth.headerValue() }
        val firstThread = Thread(firstTask, "auth-first")
        val secondThread = Thread(secondTask, "auth-second")
        try {
            firstThread.start()
            assertTrue(inFetch.await(5, TimeUnit.SECONDS))
            secondThread.start()
            val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5)
            while (secondThread.state != Thread.State.BLOCKED && System.nanoTime() < deadline) {
                Thread.onSpinWait()
            }
            assertEquals(Thread.State.BLOCKED, secondThread.state)
            releaseFetch.countDown()
            return firstTask.get(5, TimeUnit.SECONDS) to secondTask.get(5, TimeUnit.SECONDS)
        } finally {
            releaseFetch.countDown()
            firstThread.join(5000)
            secondThread.join(5000)
        }
    }
}
