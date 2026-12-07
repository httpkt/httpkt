package io.github.httpkt.functions

import com.fasterxml.jackson.databind.ObjectMapper
import com.github.tomakehurst.wiremock.WireMockServer
import com.github.tomakehurst.wiremock.client.WireMock.aResponse
import com.github.tomakehurst.wiremock.client.WireMock.delete
import com.github.tomakehurst.wiremock.client.WireMock.get
import com.github.tomakehurst.wiremock.client.WireMock.patch
import com.github.tomakehurst.wiremock.client.WireMock.post
import com.github.tomakehurst.wiremock.client.WireMock.put
import com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo
import com.github.tomakehurst.wiremock.common.ConsoleNotifier
import com.github.tomakehurst.wiremock.core.WireMockConfiguration
import com.github.tomakehurst.wiremock.stubbing.Scenario
import org.junit.jupiter.api.AfterAll
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeAll
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import java.lang.reflect.Modifier
import java.net.URI
import java.net.http.HttpClient
import java.net.http.HttpHeaders
import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.nio.file.Path
import java.util.Collections
import java.util.logging.Handler
import java.util.logging.Level
import java.util.logging.LogRecord
import java.util.logging.Logger

internal class HttpExceptionHeadersTest {

    private fun baseUrl(): String =
        URI("http", null, "localhost", wiremock.port(), null, null, null).toString()

    @Test
    fun `503 with Retry-After on get throws HttpServerException with case-insensitive header`() {
        wiremock.stubFor(
            get(urlEqualTo("/orders/o-1")).willReturn(
                aResponse()
                    .withStatus(503)
                    .withHeader("Retry-After", "120")
                    .withBody("""{"message":"busy"}"""),
            ),
        )
        val config = RequestConfig(url = baseUrl())

        val ex = assertThrows(HttpServerException::class.java) {
            config.get<Foo>("/orders/{id}", pathParams = mapOf("id" to "o-1"))
        }

        assertEquals(503, ex.status)
        assertEquals("120", ex.header("retry-after"))
        assertEquals("120", ex.header("Retry-After"))
        assertEquals("120", ex.headers.firstValue("Retry-After").orElse(null))
        assertNull(ex.header("X-Missing"))
    }

    @Test
    fun `429 with Retry-After on downloadFile throws HttpClientException and leaves destination untouched`(@TempDir tempDir: Path) {
        wiremock.stubFor(
            get(urlEqualTo("/files/new")).willReturn(
                aResponse()
                    .withStatus(429)
                    .withHeader("Retry-After", "45")
                    .withBody("rate limited"),
            ),
        )
        wiremock.stubFor(
            get(urlEqualTo("/files/existing")).willReturn(
                aResponse()
                    .withStatus(429)
                    .withHeader("Retry-After", "60")
                    .withBody("too many requests"),
            ),
        )
        val config = RequestConfig(url = baseUrl())

        val missingDestination = tempDir.resolve("new.bin")
        val exNew = assertThrows(HttpClientException::class.java) {
            config.downloadFile("/files/new", missingDestination)
        }
        assertEquals(429, exNew.status)
        assertEquals("45", exNew.header("Retry-After"))
        assertEquals("45", exNew.headers.firstValue("retry-after").orElse(null))
        assertFalse(Files.exists(missingDestination))
        Files.list(tempDir).use { entries ->
            assertEquals(0L, entries.count())
        }

        val existingDestination = tempDir.resolve("existing.bin")
        Files.writeString(existingDestination, "original-content", StandardCharsets.UTF_8)
        val exExisting = assertThrows(HttpClientException::class.java) {
            config.downloadFile("/files/existing", existingDestination)
        }
        assertEquals(429, exExisting.status)
        assertEquals("60", exExisting.header("Retry-After"))
        assertEquals("original-content", Files.readString(existingDestination, StandardCharsets.UTF_8))
        Files.list(tempDir).use { entries ->
            assertEquals(1L, entries.count())
        }
    }

    @Test
    fun `multi-value response headers preserve all values and header returns first`() {
        wiremock.stubFor(
            get(urlEqualTo("/multi")).willReturn(
                aResponse()
                    .withStatus(400)
                    .withHeader("X-Trace", "a", "b")
                    .withBody("bad request"),
            ),
        )
        val config = RequestConfig(url = baseUrl())

        val ex = assertThrows(HttpClientException::class.java) {
            config.get<String>("/multi")
        }

        assertEquals(400, ex.status)
        assertEquals(listOf("a", "b"), ex.headers.allValues("X-Trace"))
        assertEquals(listOf("a", "b"), ex.headers.allValues("x-trace"))
        assertEquals("a", ex.header("X-Trace"))
        assertEquals("a", ex.header("x-trace"))
        assertNull(ex.header("X-Missing"))
    }

    @Test
    fun `hand-built exceptions have empty headers and existing constructors and statusException overloads keep JVM signatures`() {
        val clientEx = HttpClientException(400, "bad")
        assertTrue(clientEx.headers.map().isEmpty())
        assertNull(clientEx.header("Retry-After"))

        val serverEx = HttpServerException(502, "bad gateway")
        assertTrue(serverEx.headers.map().isEmpty())
        assertNull(serverEx.header("Retry-After"))

        val baseEx = HttpException(418, "teapot", "Custom 418")
        assertTrue(baseEx.headers.map().isEmpty())
        assertNull(baseEx.header("Retry-After"))

        val legacy2 = statusException(503, "b")
        assertTrue(legacy2 is HttpServerException)
        assertEquals("HTTP server error 503", legacy2.message)
        assertTrue(legacy2.headers.map().isEmpty())

        val customMapper = defaultObjectMapper(ignoreUnknownProperties = true)
        val legacy3 = statusException(503, """{"name":"ok","extra":1}""", customMapper)
        assertTrue(legacy3 is HttpServerException)
        assertEquals("HTTP server error 503", legacy3.message)
        assertTrue(legacy3.headers.map().isEmpty())
        assertEquals(Foo("ok"), legacy3.bodyAs<Foo>())

        assertEquals(
            listOf(listOf(Int::class.javaPrimitiveType, String::class.java, String::class.java)),
            HttpException::class.java.declaredConstructors.map { it.parameterTypes.toList() },
        )
        assertEquals(
            listOf(listOf(Int::class.javaPrimitiveType, String::class.java)),
            HttpClientException::class.java.declaredConstructors.map { it.parameterTypes.toList() },
        )
        assertEquals(
            listOf(listOf(Int::class.javaPrimitiveType, String::class.java)),
            HttpServerException::class.java.declaredConstructors.map { it.parameterTypes.toList() },
        )

        val facade = Class.forName("io.github.httpkt.functions.RequestConfigKt")
        val getHeadersMethod = facade.getMethod("getHeaders", HttpException::class.java)
        assertTrue(Modifier.isPublic(getHeadersMethod.modifiers) && Modifier.isStatic(getHeadersMethod.modifiers))
        assertEquals(HttpHeaders::class.java, getHeadersMethod.returnType)
        val headerMethod = facade.getMethod("header", HttpException::class.java, String::class.java)
        assertTrue(Modifier.isPublic(headerMethod.modifiers) && Modifier.isStatic(headerMethod.modifiers))
        assertEquals(String::class.java, headerMethod.returnType)
        assertTrue(HttpException::class.java.declaredMethods.none {
            (Modifier.isPublic(it.modifiers) || Modifier.isProtected(it.modifiers)) &&
                ((it.name == "getHeaders" && it.parameterCount == 0) ||
                    (it.name == "header" && it.parameterTypes.contentEquals(arrayOf(String::class.java))))
        })
        assertTrue(HttpException::class.java.methods.none { it.name == "setHeaders" })

        val getObjectMapperMethod = HttpException::class.java.getMethod("getObjectMapper")
        assertTrue(Modifier.isPublic(getObjectMapperMethod.modifiers))
        assertEquals(ObjectMapper::class.java, getObjectMapperMethod.returnType)
        val setObjectMapperMethod = HttpException::class.java.getMethod("setObjectMapper", ObjectMapper::class.java)
        assertTrue(Modifier.isPublic(setObjectMapperMethod.modifiers))

        val ktClass = Class.forName("io.github.httpkt.functions.HttpFunctionsKt")
        val statusExceptionParams = ktClass.declaredMethods
            .filter {
                it.name == "statusException" &&
                    Modifier.isPublic(it.modifiers) &&
                    Modifier.isStatic(it.modifiers)
            }
            .map { it.parameterTypes.toList() }
            .toSet()

        assertTrue(listOf(Int::class.javaPrimitiveType, String::class.java) in statusExceptionParams)
        assertTrue(listOf(Int::class.javaPrimitiveType, String::class.java, ObjectMapper::class.java) in statusExceptionParams)
        assertTrue(
            listOf(
                Int::class.javaPrimitiveType,
                String::class.java,
                ObjectMapper::class.java,
                HttpHeaders::class.java,
            ) in statusExceptionParams,
        )
    }

    @Test
    fun `header values never appear in message, toString, or DEBUG logs`(@TempDir tempDir: Path) {
        val secretMarker = "synthetic-header-marker-42"
        wiremock.stubFor(
            get(urlEqualTo("/secret-error")).willReturn(
                aResponse()
                    .withStatus(502)
                    .withHeader("X-Internal-Trace", secretMarker)
                    .withHeader("Set-Cookie", "sid=$secretMarker")
                    .withBody("upstream failure"),
            ),
        )
        wiremock.stubFor(
            get(urlEqualTo("/secret-download")).willReturn(
                aResponse()
                    .withStatus(429)
                    .withHeader("X-Internal-Trace", secretMarker)
                    .withHeader("Retry-After", "99")
                    .withBody("throttled"),
            ),
        )
        val config = RequestConfig(url = baseUrl())

        lateinit var ex502: HttpServerException
        lateinit var ex429: HttpClientException
        val logLines = debugLinesOf("io.github.httpkt.functions") {
            ex502 = assertThrows(HttpServerException::class.java) {
                config.get<String>("/secret-error")
            }
            ex429 = assertThrows(HttpClientException::class.java) {
                config.downloadFile("/secret-download", tempDir.resolve("dl.bin"))
            }
        }

        assertEquals("HTTP server error 502", ex502.message)
        assertEquals("${ex502::class.java.name}: ${ex502.message}", ex502.toString())
        assertFalse(ex502.message.orEmpty().contains(secretMarker))
        assertFalse(ex502.toString().contains(secretMarker))
        assertEquals(secretMarker, ex502.header("X-Internal-Trace"))

        assertEquals("HTTP client error 429", ex429.message)
        assertEquals("${ex429::class.java.name}: ${ex429.message}", ex429.toString())
        assertFalse(ex429.message.orEmpty().contains(secretMarker))
        assertFalse(ex429.toString().contains(secretMarker))
        assertEquals("99", ex429.header("Retry-After"))

        assertTrue(logLines.isNotEmpty())
        assertTrue(logLines.none { it.contains(secretMarker) })
    }

    @Test
    fun `headers come from the final response after a 401 resend, and unretried 401 keeps its headers`(@TempDir tempDir: Path) {
        wiremock.stubFor(
            get(urlEqualTo("/resend-get"))
                .inScenario("get-401")
                .whenScenarioStateIs(Scenario.STARTED)
                .willReturn(
                    aResponse()
                        .withStatus(401)
                        .withHeader("X-First-Only", "one")
                        .withHeader("X-Attempt", "first"),
                )
                .willSetStateTo("retried"),
        )
        wiremock.stubFor(
            get(urlEqualTo("/resend-get"))
                .inScenario("get-401")
                .whenScenarioStateIs("retried")
                .willReturn(
                    aResponse()
                        .withStatus(503)
                        .withHeader("X-Attempt", "second")
                        .withHeader("Retry-After", "15"),
                ),
        )

        var tokenIndex = 0
        val retryAuth = object : Authorization {
            override fun headerValue(): String = if (tokenIndex == 0) "Custom one" else "Custom two"
            override fun onUnauthorized(rejectedHeaderValue: String): Boolean {
                tokenIndex++
                return rejectedHeaderValue == "Custom one"
            }
        }
        val retryConfig = RequestConfig(url = baseUrl(), authorization = retryAuth)

        val getEx = assertThrows(HttpServerException::class.java) {
            retryConfig.get<String>("/resend-get")
        }
        assertEquals(503, getEx.status)
        assertNull(getEx.header("X-First-Only"))
        assertEquals(listOf("second"), getEx.headers.allValues("X-Attempt"))
        assertEquals("15", getEx.header("Retry-After"))

        wiremock.stubFor(
            get(urlEqualTo("/resend-download"))
                .inScenario("dl-401")
                .whenScenarioStateIs(Scenario.STARTED)
                .willReturn(
                    aResponse()
                        .withStatus(401)
                        .withHeader("X-First-Only", "one"),
                )
                .willSetStateTo("retried"),
        )
        wiremock.stubFor(
            get(urlEqualTo("/resend-download"))
                .inScenario("dl-401")
                .whenScenarioStateIs("retried")
                .willReturn(
                    aResponse()
                        .withStatus(429)
                        .withHeader("Retry-After", "30"),
                ),
        )

        tokenIndex = 0
        val dlDestination = tempDir.resolve("resend.bin")
        val dlEx = assertThrows(HttpClientException::class.java) {
            retryConfig.downloadFile("/resend-download", dlDestination)
        }
        assertEquals(429, dlEx.status)
        assertNull(dlEx.header("X-First-Only"))
        assertEquals("30", dlEx.header("Retry-After"))
        assertFalse(Files.exists(dlDestination))

        wiremock.stubFor(
            get(urlEqualTo("/unretried-401")).willReturn(
                aResponse()
                    .withStatus(401)
                    .withHeader("WWW-Authenticate", """Newauth realm="shop""""),
            ),
        )
        val noRetryConfig = RequestConfig(url = baseUrl(), authorization = Authorization.bearer("tok-1"))
        val ex401 = assertThrows(HttpClientException::class.java) {
            noRetryConfig.get<String>("/unretried-401")
        }
        assertEquals(401, ex401.status)
        assertEquals("""Newauth realm="shop"""", ex401.header("WWW-Authenticate"))
    }

    @Test
    fun `all request methods and unfollowed 3xx expose headers on error while getOrNull on 404 returns null`() {
        wiremock.stubFor(
            post(urlEqualTo("/err")).willReturn(aResponse().withStatus(422).withHeader("X-Call", "post")),
        )
        wiremock.stubFor(
            put(urlEqualTo("/err")).willReturn(aResponse().withStatus(422).withHeader("X-Call", "put")),
        )
        wiremock.stubFor(
            patch(urlEqualTo("/err")).willReturn(aResponse().withStatus(422).withHeader("X-Call", "patch")),
        )
        wiremock.stubFor(
            delete(urlEqualTo("/err")).willReturn(aResponse().withStatus(500).withHeader("X-Call", "delete")),
        )
        wiremock.stubFor(
            get(urlEqualTo("/err-bytes")).willReturn(aResponse().withStatus(502).withHeader("X-Call", "bytes")),
        )
        wiremock.stubFor(
            get(urlEqualTo("/err-exchange")).willReturn(aResponse().withStatus(409).withHeader("X-Call", "exchange")),
        )
        wiremock.stubFor(
            get(urlEqualTo("/missing")).willReturn(aResponse().withStatus(404).withHeader("X-Call", "not-found")),
        )
        wiremock.stubFor(
            get(urlEqualTo("/redirect-302")).willReturn(aResponse().withStatus(302).withHeader("Location", "/next")),
        )

        val config = RequestConfig(url = baseUrl())

        val postEx = assertThrows(HttpClientException::class.java) { config.post<Foo>("/err", body = Foo("a")) }
        assertEquals("post", postEx.header("X-Call"))

        val putEx = assertThrows(HttpClientException::class.java) { config.put<Foo>("/err", body = Foo("a")) }
        assertEquals("put", putEx.header("X-Call"))

        val patchEx = assertThrows(HttpClientException::class.java) { config.patch<Foo>("/err", body = Foo("a")) }
        assertEquals("patch", patchEx.header("X-Call"))

        val deleteEx = assertThrows(HttpServerException::class.java) { config.delete<Unit>("/err") }
        assertEquals("delete", deleteEx.header("X-Call"))

        val bytesEx = assertThrows(HttpServerException::class.java) { config.get<ByteArray>("/err-bytes") }
        assertEquals("bytes", bytesEx.header("X-Call"))

        val exchangeEx = assertThrows(HttpClientException::class.java) { config.exchange<Foo>(Method.GET, "/err-exchange") }
        assertEquals("exchange", exchangeEx.header("X-Call"))

        assertNull(config.getOrNull<Foo>("/missing"))

        val noRedirectClient = HttpClient.newBuilder().followRedirects(HttpClient.Redirect.NEVER).build()
        val noRedirectConfig = RequestConfig(url = baseUrl(), httpClient = noRedirectClient)
        val redirectEx = assertThrows(HttpException::class.java) { noRedirectConfig.get<Foo>("/redirect-302") }
        assertEquals(302, redirectEx.status)
        assertEquals("Unexpected HTTP status 302", redirectEx.message)
        assertEquals("/next", redirectEx.header("Location"))
    }

    @Test
    fun `response headers are excluded from Java serialization`() {
        val storedHeadersField = HttpException::class.java.getDeclaredField("storedHeaders")
        assertTrue(Modifier.isTransient(storedHeadersField.modifiers))
    }

    private fun debugLinesOf(loggerName: String, block: () -> Unit): List<String> {
        val lines = Collections.synchronizedList(mutableListOf<String>())
        val handler = object : Handler() {
            override fun publish(record: LogRecord) {
                lines += record.message
            }
            override fun flush() = Unit
            override fun close() = Unit
        }
        val backend = Logger.getLogger(loggerName)
        val previousLevel = backend.level
        val previousUseParent = backend.useParentHandlers
        backend.level = Level.FINE
        backend.useParentHandlers = false
        backend.addHandler(handler)
        try {
            block()
        } finally {
            backend.removeHandler(handler)
            backend.useParentHandlers = previousUseParent
            backend.level = previousLevel
        }
        return lines.toList()
    }

    @BeforeEach
    fun resetStubs() {
        wiremock.resetAll()
    }

    companion object {
        private val wiremock: WireMockServer = WireMockServer(
            WireMockConfiguration.options()
                .dynamicPort()
                .notifier(ConsoleNotifier(true)),
        )

        @BeforeAll
        @JvmStatic
        fun startWiremock() = wiremock.start()

        @AfterAll
        @JvmStatic
        fun stopWiremock() = wiremock.stop()
    }
}
