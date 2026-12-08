package consumer

import com.sun.net.httpserver.HttpServer
import io.github.httpkt.dsl.HttpClientDsl
import io.github.httpkt.dsl.HttpStatusException
import io.github.httpkt.dsl.bodyAs
import io.github.httpkt.dsl.defaultObjectMapper as dslObjectMapper
import io.github.httpkt.functions.HttpClientException
import io.github.httpkt.functions.RequestConfig
import io.github.httpkt.functions.defaultObjectMapper as functionsObjectMapper
import io.github.httpkt.functions.get
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Test
import java.net.InetSocketAddress

class PackagedClientTest {
    data class Customer(val id: String, val label: String = "default")

    @Test
    fun `DSL reads a generic result and exposes an HTTP error`() = withServer { baseUrl ->
        val api = HttpClientDsl(baseUrl, objectMapper = dslObjectMapper())
        assertEquals(listOf(Customer("c-1")), api.get("/customers").bodyAs<List<Customer>>())

        val error = assertThrows(HttpStatusException::class.java) {
            api.get("/missing").bodyAs<List<Customer>>()
        }
        assertEquals(404, error.status)
    }

    @Test
    fun `functions reads a generic result and exposes an HTTP error`() = withServer { baseUrl ->
        val api = RequestConfig(baseUrl, objectMapper = functionsObjectMapper())
        assertEquals(listOf(Customer("c-1")), api.get<List<Customer>>("/customers"))

        val error = assertThrows(HttpClientException::class.java) {
            api.get<List<Customer>>("/missing")
        }
        assertEquals(404, error.status)
    }

    @Test
    fun `the Kotlin runtime matches the consumer version`() {
        assertEquals(System.getProperty("consumer.kotlin.version"), KotlinVersion.CURRENT.toString())
    }

    private fun withServer(block: (String) -> Unit) {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/customers") { exchange ->
            val body = """[{"id":"c-1"}]""".encodeToByteArray()
            exchange.responseHeaders.set("Content-Type", "application/json")
            exchange.sendResponseHeaders(200, body.size.toLong())
            exchange.responseBody.use { it.write(body) }
        }
        server.createContext("/missing") { exchange ->
            exchange.sendResponseHeaders(404, -1)
            exchange.close()
        }
        server.start()
        try {
            block("http://127.0.0.1:${server.address.port}")
        } finally {
            server.stop(0)
        }
    }
}
