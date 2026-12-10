package io.github.httpkt.dsl

import com.fasterxml.jackson.databind.ObjectMapper
import com.github.tomakehurst.wiremock.WireMockServer
import com.github.tomakehurst.wiremock.client.WireMock.aResponse
import com.github.tomakehurst.wiremock.client.WireMock.get
import com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo
import com.github.tomakehurst.wiremock.common.ConsoleNotifier
import com.github.tomakehurst.wiremock.core.WireMockConfiguration
import org.junit.jupiter.api.AfterAll
import org.junit.jupiter.api.BeforeAll
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import java.lang.reflect.Modifier
import java.net.URI
import java.net.http.HttpClient
import java.net.http.HttpHeaders
import java.net.http.HttpRequest
import java.net.http.HttpResponse
import java.time.Duration
import java.util.Optional
import javax.net.ssl.SSLSession
import kotlin.reflect.KVisibility
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class HttpStatusExceptionHeadersTest {

    private fun baseUrl(): String =
        URI("http", null, "localhost", wiremock.port(), null, null, null).toString()

    private fun requestUrl(path: String): String =
        URI("http", null, "localhost", wiremock.port(), path, null, null).toString()

    @Test
    fun `bodyAs on a 503 exposes Retry-After case-insensitively`() {
        wiremock.stubFor(get(urlEqualTo("/busy")).willReturn(aResponse()
            .withStatus(503)
            .withHeader("Retry-After", "120")
            .withBody("""{"message":"busy"}""")))
        val response = HttpClientDsl(baseUrl()).get("/busy")
        assertEquals(503, response.statusCode())
        assertEquals("120", response.header("Retry-After"))

        val e = assertFailsWith<HttpStatusException> { response.bodyAs<PersonDto>() }

        assertEquals(503, e.status)
        assertEquals("120", e.header("retry-after"), "F001: HttpStatusException.header must return the response's Retry-After")
        assertEquals("120", e.header("Retry-After"))
        assertEquals("120", e.header("RETRY-AFTER"))
        assertEquals("120", e.headers.firstValue("Retry-After").orElse(null))
        assertEquals(listOf("120"), e.headerValues("retry-after"))
        assertEquals(response.headers().map(), e.headers.map(), "F001: exception headers must be the response's headers")
    }

    @Test
    fun `headerValues keeps repeated Link lines in order and does not split on commas`() {
        val nextLink = "</paged?page=2>; rel=\"next\""
        val lastLink = "</paged?page=9>; rel=\"last\""
        wiremock.stubFor(get(urlEqualTo("/paged")).willReturn(aResponse()
            .withStatus(400)
            .withHeader("Link", nextLink, lastLink)
            .withHeader("X-Values", "alpha, beta")
            .withBody("bad request")))
        val response = HttpClientDsl(baseUrl()).get("/paged")
        assertEquals(400, response.statusCode())
        assertEquals(listOf(nextLink, lastLink), response.headerValues("Link"))

        val e = assertFailsWith<HttpStatusException> { response.bodyAs<String>() }

        assertEquals(400, e.status)
        assertEquals(listOf(nextLink, lastLink), e.headerValues("link"), "F001: all Link values in received order")
        assertEquals(listOf(nextLink, lastLink), e.headerValues("Link"))
        assertEquals(nextLink, e.header("Link"))
        assertEquals(listOf("alpha, beta"), e.headerValues("X-Values"))
        assertEquals("alpha, beta", e.header("x-values"))
        assertNull(e.header("X-Missing"))
        assertEquals(emptyList<String>(), e.headerValues("X-Missing"))

        assertEquals(response.header("link"), e.header("link"))
        assertEquals(response.headerValues("x-values"), e.headerValues("x-values"))
        assertEquals(response.header("X-Missing"), e.header("X-Missing"))
        assertEquals(response.headerValues("X-Missing"), e.headerValues("X-Missing"))
    }

    @Test
    fun `requireSuccess, toStatusException and bodyAsOrNull carry the response headers`() {
        wiremock.stubFor(get(urlEqualTo("/limited")).willReturn(aResponse()
            .withStatus(429)
            .withHeader("Retry-After", "45")
            .withHeader("WWW-Authenticate", "Newauth realm=\"synthetic\"")
            .withBody("slow down")))
        wiremock.stubFor(get(urlEqualTo("/fine")).willReturn(aResponse()
            .withStatus(200)
            .withHeader("X-Debug", "synthetic-ok")
            .withBody("ok")))
        wiremock.stubFor(get(urlEqualTo("/gone")).willReturn(aResponse()
            .withStatus(404)
            .withHeader("X-Debug", "synthetic-gone")))
        val http = HttpClientDsl(baseUrl())
        val response = http.get("/limited")
        assertEquals(429, response.statusCode())
        val expected = response.headers().map()
        assertTrue(expected.isNotEmpty())

        val viaRequire = assertFailsWith<HttpStatusException> { response.requireSuccess() }
        val viaToStatus = response.toStatusException()
        val viaOrNull = assertFailsWith<HttpStatusException> { response.bodyAsOrNull<PersonDto>() }

        for (e in listOf(viaRequire, viaToStatus, viaOrNull)) {
            assertEquals(429, e.status)
            assertEquals(expected, e.headers.map(), "F001: every path must carry the response headers")
            assertEquals("45", e.header("retry-after"))
            assertEquals("Newauth realm=\"synthetic\"", e.header("www-authenticate"))
        }

        val fine = http.get("/fine")
        assertEquals(200, fine.statusCode())
        assertEquals("synthetic-ok", fine.toStatusException().header("X-Debug"))

        assertNull(http.get("/gone").bodyAsOrNull<PersonDto>())
    }

    @Test
    fun `exceptions built with a constructor have empty non-null headers`() {
        wiremock.stubFor(get(urlEqualTo("/noisy")).willReturn(aResponse()
            .withStatus(500)
            .withHeader("X-Debug", "synthetic-marker")))
        wiremock.stubFor(get(urlEqualTo("/quiet")).willReturn(aResponse()
            .withStatus(500)))
        val http = HttpClientDsl(baseUrl())
        val noisy = assertFailsWith<HttpStatusException> { http.get("/noisy").requireSuccess() }
        assertEquals("synthetic-marker", noisy.header("X-Debug"))
        val quiet = assertFailsWith<HttpStatusException> { http.get("/quiet").requireSuccess() }
        assertNull(quiet.header("X-Debug"), "headers must not be shared between exceptions")

        val uri = URI("http", null, "localhost", 8080, "/orders", null, null)
        val built = listOf(
            HttpStatusException(500, "boom"),
            HttpStatusException(503, "busy", "GET", uri),
            HttpStatusException(status = 404, body = "", uri = uri),
            HttpStatusException(502, "legacy", "GET", uri, dslObjectMapper),
        )

        for (e in built) {
            assertNotNull(e.headers)
            assertTrue(e.headers.map().isEmpty(), "F001: constructor-built exceptions have empty headers")
            assertNull(e.header("X-Debug"))
            assertNull(e.header("Retry-After"))
            assertEquals(emptyList<String>(), e.headerValues("X-Debug"))
        }
        assertEquals("HTTP status 500", built[0].message)
        assertEquals("HTTP status 503 for GET http://localhost:8080/orders", built[1].message)
    }

    @Test
    fun `a response whose headers() returns null still gives HttpStatusException with empty headers`() {
        val response = nullHeadersResponse(500)
        assertNull(response.headers())
        assertEquals(500, response.statusCode())

        val viaBodyAs = assertFailsWith<HttpStatusException> { response.bodyAs<String>() }
        val viaRequire = assertFailsWith<HttpStatusException> { response.requireSuccess() }
        val viaOrNull = assertFailsWith<HttpStatusException> { response.bodyAsOrNull<PersonDto>() }
        val viaToStatus = response.toStatusException()

        for (e in listOf(viaBodyAs, viaRequire, viaOrNull, viaToStatus)) {
            assertEquals(500, e.status)
            assertEquals("synthetic failure", e.body)
            assertEquals("HTTP status 500 for GET http://localhost/null-headers", e.message)
            assertTrue(e.headers.map().isEmpty(), "F001: null response headers must read as empty")
            assertNull(e.header("Retry-After"))
            assertEquals(emptyList<String>(), e.headerValues("Retry-After"))
        }
    }

    @Test
    fun `header values stay out of message, toString and stack trace but remain readable`() {
        val cookieValue = "session=synthetic-value"
        val debugValue = "synthetic-marker"
        val requestMarker = "synthetic-request-marker"
        wiremock.stubFor(get(urlEqualTo("/leak-check")).willReturn(aResponse()
            .withStatus(500)
            .withHeader("Set-Cookie", cookieValue)
            .withHeader("X-Debug", debugValue)
            .withBody("upstream failure")))
        val response = HttpClientDsl(baseUrl()).get("/leak-check") {
            header("X-Request-Marker", requestMarker)
        }
        assertEquals(500, response.statusCode())
        assertEquals(cookieValue, response.header("Set-Cookie"))
        val expectedMessage = "HTTP status 500 for GET ${requestUrl("/leak-check")}"

        val viaBodyAs = assertFailsWith<HttpStatusException> { response.bodyAs<PersonDto>() }
        val viaRequire = assertFailsWith<HttpStatusException> { response.requireSuccess() }
        val viaToStatus = response.toStatusException()

        for (e in listOf(viaBodyAs, viaRequire, viaToStatus)) {
            assertEquals(cookieValue, e.header("Set-Cookie"))
            assertEquals(cookieValue, e.header("set-cookie"))
            assertEquals(debugValue, e.header("X-Debug"))
            assertEquals(expectedMessage, e.message)
            assertEquals("${HttpStatusException::class.java.name}: $expectedMessage", e.toString())
            val rendered = listOf(e.message.orEmpty(), e.localizedMessage.orEmpty(), e.toString(), e.stackTraceToString())
            for (text in rendered) {
                assertFalse(text.contains(cookieValue), "F001: Set-Cookie value leaked into exception text")
                assertFalse(text.contains("synthetic-value"), "F001: cookie value leaked into exception text")
                assertFalse(text.contains(debugValue), "F001: X-Debug value leaked into exception text")
                assertFalse(text.contains(requestMarker), "request header leaked into exception text")
            }
            assertNull(e.header("X-Request-Marker"), "only response headers may be exposed")
            assertTrue(e.headers.map().values.flatten().none { it.contains(requestMarker) })
        }
    }

    @Test
    fun `constructors keep their JVM signatures and the header accessors are public members`() {
        val intType: Class<*> = Int::class.javaPrimitiveType!!
        val marker: Class<*> = Class.forName("kotlin.jvm.internal.DefaultConstructorMarker")
        val str: Class<*> = String::class.java
        val uri: Class<*> = URI::class.java
        val expected: Set<List<Class<*>>> = setOf(
            listOf(intType, str, str, uri),
            listOf(intType, str, str, uri, intType, marker),
            listOf(intType, str, str, uri, ObjectMapper::class.java),
            listOf(intType, str, str, uri, ObjectMapper::class.java, HttpHeaders::class.java),
        )
        val actual: List<List<Class<*>>> = HttpStatusException::class.java.declaredConstructors.map { it.parameterTypes.toList() }

        assertEquals(4, actual.size)
        assertEquals(expected, actual.toSet())
        assertTrue(Modifier.isPublic(HttpStatusException::class.java.getConstructor(intType, str, str, uri).modifiers))
        assertTrue(Modifier.isPublic(
            HttpStatusException::class.java.getDeclaredConstructor(intType, str, str, uri, ObjectMapper::class.java).modifiers,
        ))

        val publicKotlinConstructors = HttpStatusException::class.constructors
            .filter { it.visibility == KVisibility.PUBLIC }
            .map { c -> c.parameters.map { it.type.classifier } }
        assertEquals(listOf(listOf<Any?>(Int::class, String::class, String::class, URI::class)), publicKotlinConstructors)

        assertEquals(KVisibility.PUBLIC, HttpStatusException::headers.visibility)
        assertEquals(HttpHeaders::class, HttpStatusException::headers.returnType.classifier)
        assertFalse(HttpStatusException::headers.returnType.isMarkedNullable)
        assertEquals(KVisibility.PUBLIC, HttpStatusException::header.visibility)
        assertEquals(KVisibility.PUBLIC, HttpStatusException::headerValues.visibility)
    }

    @Test
    fun `stored response headers are excluded from Java serialization`() {
        val headerFields = HttpStatusException::class.java.declaredFields
            .filter { !Modifier.isStatic(it.modifiers) && HttpHeaders::class.java.isAssignableFrom(it.type) }

        assertTrue(headerFields.isNotEmpty(), "F001: HttpStatusException must store the response headers in a field")
        for (field in headerFields) {
            assertTrue(Modifier.isTransient(field.modifiers), "F001: header field ${field.name} must be transient")
        }
    }

    private fun syntheticRequest(path: String): HttpRequest = object : HttpRequest() {
        override fun bodyPublisher(): Optional<HttpRequest.BodyPublisher> = Optional.empty()
        override fun method(): String = "GET"
        override fun timeout(): Optional<Duration> = Optional.empty()
        override fun expectContinue(): Boolean = false
        override fun uri(): URI = URI("http", null, "localhost", -1, path, null, null)
        override fun version(): Optional<HttpClient.Version> = Optional.empty()
        override fun headers(): HttpHeaders = HttpHeaders.of(emptyMap<String, List<String>>()) { _, _ -> true }
    }

    private fun nullHeadersResponse(status: Int): HttpResponse<String> {
        val request = syntheticRequest("/null-headers")
        return object : HttpResponse<String> {
            override fun statusCode(): Int = status
            override fun request(): HttpRequest = request
            override fun previousResponse(): Optional<HttpResponse<String>> = Optional.empty()
            override fun headers(): HttpHeaders? = null
            override fun body(): String = "synthetic failure"
            override fun sslSession(): Optional<SSLSession> = Optional.empty()
            override fun uri(): URI = request.uri()
            override fun version(): HttpClient.Version = HttpClient.Version.HTTP_1_1
        }
    }

    @BeforeEach
    fun resetStubs() {
        wiremock.resetAll()
    }

    companion object {
        private val wiremock = WireMockServer(WireMockConfiguration.options()
            .dynamicPort()
            .notifier(ConsoleNotifier(true)))

        @BeforeAll @JvmStatic
        fun startWiremock() {
            wiremock.start()
        }

        @AfterAll @JvmStatic
        fun stopWiremock() {
            wiremock.stop()
        }
    }
}
