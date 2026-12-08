package io.github.httpkt.functions

import com.fasterxml.jackson.databind.ObjectMapper
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Assertions.fail
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import java.io.File
import java.lang.reflect.InvocationTargetException
import java.lang.reflect.Modifier
import java.net.URLClassLoader
import java.net.http.HttpHeaders
import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.Paths
import java.util.Locale
import javax.tools.Diagnostic
import javax.tools.DiagnosticCollector
import javax.tools.JavaFileObject
import javax.tools.ToolProvider

internal class HttpExceptionSubclassCompatibilityTest {

    @Test
    fun `published exception constructor retains status body and message`() {
        val exception = HttpException(503, "unavailable", "synthetic error")
        assertEquals(503, exception.status)
        assertEquals("unavailable", exception.body)
        assertEquals("synthetic error", exception.message)
    }

    @Test
    fun `HttpException, HttpClientException, and HttpServerException declare no public or protected getHeaders or header(String)`() {
        val hierarchy = listOf(
            HttpException::class.java,
            HttpClientException::class.java,
            HttpServerException::class.java,
        )
        for (cls in hierarchy) {
            val colliding = cls.declaredMethods
                .filter { Modifier.isPublic(it.modifiers) || Modifier.isProtected(it.modifiers) }
                .filter { method ->
                    (method.name == "getHeaders" && method.parameterCount == 0) ||
                        (method.name == "header" && method.parameterTypes.contentEquals(arrayOf(String::class.java)))
                }
                .map { "${it.name}(${it.parameterTypes.joinToString(", ") { p -> p.simpleName }})" }
            assertTrue(
                colliding.isEmpty(),
                "[F007 regression] ${cls.simpleName} must not declare public or protected getHeaders() or header(String), found: $colliding",
            )
        }
    }

    @Test
    fun `RequestConfigKt exposes static getHeaders and header with case-insensitive and multi-value semantics`(@TempDir tempDir: Path) {
        val ktClass = Class.forName("io.github.httpkt.functions.RequestConfigKt")
        val getHeadersMethod = runCatching {
            ktClass.getMethod("getHeaders", HttpException::class.java)
        }.getOrNull()
        assertNotNull(
            getHeadersMethod,
            "[F007 regression] RequestConfigKt.getHeaders(HttpException) must exist",
        )
        val headerMethod = runCatching {
            ktClass.getMethod("header", HttpException::class.java, String::class.java)
        }.getOrNull()
        assertNotNull(
            headerMethod,
            "[F007 regression] RequestConfigKt.header(HttpException, String) must exist",
        )

        val getHeaders = getHeadersMethod!!
        val header = headerMethod!!
        assertTrue(Modifier.isPublic(getHeaders.modifiers) && Modifier.isStatic(getHeaders.modifiers))
        assertEquals(HttpHeaders::class.java, getHeaders.returnType)
        assertTrue(Modifier.isPublic(header.modifiers) && Modifier.isStatic(header.modifiers))
        assertEquals(String::class.java, header.returnType)

        val constructed = listOf(
            HttpException(418, "teapot", "Custom 418"),
            HttpClientException(400, "bad"),
            HttpServerException(502, "bad gateway"),
        )
        for (ex in constructed) {
            val headers = getHeaders.invoke(null, ex) as HttpHeaders
            assertTrue(headers.map().isEmpty())
            assertNull(header.invoke(null, ex, "Retry-After"))
        }

        val responseHeaders = HttpHeaders.of(
            mapOf(
                "Retry-After" to listOf("120"),
                "X-Trace" to listOf("a", "b"),
            ),
        ) { _, _ -> true }
        val populated = statusException(503, "busy", defaultObjectMapper(), responseHeaders)
        val extracted = getHeaders.invoke(null, populated) as HttpHeaders
        assertEquals(listOf("a", "b"), extracted.allValues("X-Trace"))
        assertEquals("120", header.invoke(null, populated, "retry-after"))
        assertEquals("120", header.invoke(null, populated, "Retry-After"))
        assertEquals("a", header.invoke(null, populated, "X-Trace"))
        assertNull(header.invoke(null, populated, "X-Missing"))

        val classesDir = tempDir.resolve("facade-subclass-classes")
        val compileResult = compileJava(
            sources = mapOf(
                "FacadeTestSubclass.java" to """
                    import io.github.httpkt.functions.HttpException;
                    import java.net.http.HttpHeaders;
                    import java.util.Collections;

                    public class FacadeTestSubclass extends HttpException {
                        public FacadeTestSubclass(int status, String body, String message) {
                            super(status, body, message);
                        }
                        public String header(String name) {
                            return "own:" + name;
                        }
                        public HttpHeaders getHeaders() {
                            return HttpHeaders.of(
                                Collections.singletonMap("X-Own", Collections.singletonList("yes")),
                                (k, v) -> true
                            );
                        }
                    }
                """.trimIndent(),
            ),
            outputDir = classesDir,
            classpath = currentClasspath(),
            tempRoot = tempDir,
        )
        assertTrue(
            compileResult.success,
            "[F007 regression] Subclass with own header(String) and getHeaders() must compile: ${compileResult.diagnostics}",
        )

        URLClassLoader(arrayOf(classesDir.toUri().toURL()), HttpException::class.java.classLoader).use { loader ->
            val subClass = Class.forName("FacadeTestSubclass", true, loader)
            val instance = subClass
                .getConstructor(Int::class.javaPrimitiveType, String::class.java, String::class.java)
                .newInstance(429, "slow down", "Rate limited") as HttpException
            assertEquals("own:Retry-After", subClass.getMethod("header", String::class.java).invoke(instance, "Retry-After"))
            val ownHeaders = subClass.getMethod("getHeaders").invoke(instance) as HttpHeaders
            assertEquals(listOf("yes"), ownHeaders.allValues("X-Own"))
            assertTrue((getHeaders.invoke(null, instance) as HttpHeaders).map().isEmpty())
            assertNull(header.invoke(null, instance, "Retry-After"))
        }
    }

    @Test
    fun `Java subclasses with own header(String) and getHeaders() compile and run against current HttpException`(@TempDir tempDir: Path) {
        val classesDir = tempDir.resolve("current-subclass-classes")
        val compileResult = compileJava(
            sources = mapOf(
                "ExactDescriptorSubclass.java" to """
                    import io.github.httpkt.functions.HttpException;
                    import java.net.http.HttpHeaders;
                    import java.util.Collections;

                    public class ExactDescriptorSubclass extends HttpException {
                        public ExactDescriptorSubclass(int status, String body, String message) {
                            super(status, body, message);
                        }
                        public String header(String name) {
                            return "exact:" + name;
                        }
                        public HttpHeaders getHeaders() {
                            return HttpHeaders.of(
                                Collections.singletonMap("X-Exact", Collections.singletonList("1")),
                                (k, v) -> true
                            );
                        }
                    }
                """.trimIndent(),
                "ObjectReturnSubclass.java" to """
                    import io.github.httpkt.functions.HttpException;

                    public class ObjectReturnSubclass extends HttpException {
                        public ObjectReturnSubclass(int status, String body, String message) {
                            super(status, body, message);
                        }
                        public String header(String name) {
                            return "object:" + name;
                        }
                        public Object getHeaders() {
                            return "object-headers";
                        }
                    }
                """.trimIndent(),
            ),
            outputDir = classesDir,
            classpath = currentClasspath(),
            tempRoot = tempDir,
        )
        assertTrue(
            compileResult.success,
            "[F007 regression] Java subclasses with own header(String) and getHeaders() must compile against current HttpException: ${compileResult.diagnostics}",
        )

        URLClassLoader(arrayOf(classesDir.toUri().toURL()), HttpException::class.java.classLoader).use { loader ->
            val exactClass = Class.forName("ExactDescriptorSubclass", true, loader)
            val exactInstance = exactClass
                .getConstructor(Int::class.javaPrimitiveType, String::class.java, String::class.java)
                .newInstance(503, "busy", "Unavailable") as HttpException
            assertEquals(503, exactInstance.status)
            assertEquals("exact:Retry-After", exactClass.getMethod("header", String::class.java).invoke(exactInstance, "Retry-After"))
            val exactHeaders = exactClass.getMethod("getHeaders").invoke(exactInstance) as HttpHeaders
            assertEquals(listOf("1"), exactHeaders.allValues("X-Exact"))

            val objectClass = Class.forName("ObjectReturnSubclass", true, loader)
            val objectInstance = objectClass
                .getConstructor(Int::class.javaPrimitiveType, String::class.java, String::class.java)
                .newInstance(400, "bad", "Bad request") as HttpException
            assertEquals(400, objectInstance.status)
            assertEquals("object:Retry-After", objectClass.getMethod("header", String::class.java).invoke(objectInstance, "Retry-After"))
            assertEquals("object-headers", objectClass.getMethod("getHeaders").invoke(objectInstance))
        }
    }

    @Test
    fun `Java subclasses compiled against 1_1_2 shape link and run without LinkageError`(@TempDir tempDir: Path) {
        val stubClassesDir = tempDir.resolve("stub-1_1_2-classes")
        val stubCompile = compileJava(
            sources = mapOf(
                "io/github/httpkt/functions/HttpException.java" to """
                    package io.github.httpkt.functions;

                    public class HttpException extends RuntimeException {
                        private final int status;
                        private final String body;

                        public HttpException(int status, String body, String message) {
                            super(message);
                            this.status = status;
                            this.body = body;
                        }

                        public int getStatus() {
                            return status;
                        }

                        public String getBody() {
                            return body;
                        }
                    }
                """.trimIndent(),
            ),
            outputDir = stubClassesDir,
            classpath = "",
            tempRoot = tempDir,
        )
        assertTrue(stubCompile.success, "1.1.2 stub compilation failed: ${stubCompile.diagnostics}")

        val legacyClassesDir = tempDir.resolve("legacy-binary-classes")
        val legacyCompile = compileJava(
            sources = mapOf(
                "LegacyExactSubclass.java" to """
                    import io.github.httpkt.functions.HttpException;
                    import java.net.http.HttpHeaders;
                    import java.util.Collections;

                    public class LegacyExactSubclass extends HttpException {
                        public LegacyExactSubclass(int status, String body, String message) {
                            super(status, body, message);
                        }
                        public String header(String name) {
                            return "legacy-exact:" + name;
                        }
                        public HttpHeaders getHeaders() {
                            return HttpHeaders.of(
                                Collections.singletonMap("X-Legacy", Collections.singletonList("ok")),
                                (k, v) -> true
                            );
                        }
                    }
                """.trimIndent(),
                "LegacyObjectSubclass.java" to """
                    import io.github.httpkt.functions.HttpException;

                    public class LegacyObjectSubclass extends HttpException {
                        public LegacyObjectSubclass(int status, String body, String message) {
                            super(status, body, message);
                        }
                        public String header(String name) {
                            return "legacy-object:" + name;
                        }
                        public Object getHeaders() {
                            return "legacy-object-headers";
                        }
                    }
                """.trimIndent(),
            ),
            outputDir = legacyClassesDir,
            classpath = stubClassesDir.toAbsolutePath().toString(),
            tempRoot = tempDir,
        )
        assertTrue(legacyCompile.success, "Legacy subclass compilation against stub failed: ${legacyCompile.diagnostics}")

        URLClassLoader(arrayOf(legacyClassesDir.toUri().toURL()), HttpException::class.java.classLoader).use { loader ->
            try {
                val exactClass = Class.forName("LegacyExactSubclass", true, loader)
                val exactInstance = exactClass
                    .getConstructor(Int::class.javaPrimitiveType, String::class.java, String::class.java)
                    .newInstance(418, "teapot", "Legacy") as HttpException
                assertEquals(418, exactInstance.status)
                assertEquals("teapot", exactInstance.body)
                assertEquals("Legacy", exactInstance.message)
                assertEquals("legacy-exact:Retry-After", exactClass.getMethod("header", String::class.java).invoke(exactInstance, "Retry-After"))
                val exactHeaders = exactClass.getMethod("getHeaders").invoke(exactInstance) as HttpHeaders
                assertEquals(listOf("ok"), exactHeaders.allValues("X-Legacy"))

                val objectClass = Class.forName("LegacyObjectSubclass", true, loader)
                val objectInstance = objectClass
                    .getConstructor(Int::class.javaPrimitiveType, String::class.java, String::class.java)
                    .newInstance(500, "err", "Legacy obj") as HttpException
                assertEquals(500, objectInstance.status)
                assertEquals("legacy-object:Retry-After", objectClass.getMethod("header", String::class.java).invoke(objectInstance, "Retry-After"))
                assertEquals("legacy-object-headers", objectClass.getMethod("getHeaders").invoke(objectInstance))
            } catch (e: LinkageError) {
                fail<Unit>("[F007 regression] Legacy 1.1.2-compiled subclass failed to link against current HttpException: ${e.javaClass.simpleName}: ${e.message}")
            } catch (e: InvocationTargetException) {
                val cause = e.cause
                if (cause is LinkageError) {
                    fail<Unit>("[F007 regression] Legacy 1.1.2-compiled subclass failed to link against current HttpException: ${cause.javaClass.simpleName}: ${cause.message}")
                }
                throw e
            }
        }
    }

    private data class CompileResult(
        val success: Boolean,
        val diagnostics: String,
    )

    private fun compileJava(
        sources: Map<String, String>,
        outputDir: Path,
        classpath: String,
        tempRoot: Path,
    ): CompileResult {
        val compiler = ToolProvider.getSystemJavaCompiler()
        assertNotNull(compiler, "JDK JavaCompiler must be available")
        Files.createDirectories(outputDir)
        val sourceDir = Files.createTempDirectory(tempRoot, "src-")
        val sourceFiles = sources.map { (relativePath, content) ->
            val file = sourceDir.resolve(relativePath)
            Files.createDirectories(file.parent)
            Files.writeString(file, content, StandardCharsets.UTF_8)
            file.toFile()
        }
        val diagnostics = DiagnosticCollector<JavaFileObject>()
        compiler.getStandardFileManager(diagnostics, Locale.ROOT, StandardCharsets.UTF_8).use { fileManager ->
            val compilationUnits = fileManager.getJavaFileObjectsFromFiles(sourceFiles)
            val options = buildList {
                add("--release")
                add("11")
                add("-d")
                add(outputDir.toAbsolutePath().toString())
                if (classpath.isNotBlank()) {
                    add("-classpath")
                    add(classpath)
                }
            }
            val success = compiler.getTask(null, fileManager, diagnostics, options, null, compilationUnits).call() == true
            val errorText = diagnostics.diagnostics
                .filter { it.kind == Diagnostic.Kind.ERROR }
                .joinToString("\n") { d ->
                    "${d.source?.name ?: "<unknown>"}:${d.lineNumber}: ${d.getMessage(Locale.ROOT)}"
                }
            return CompileResult(success = success, diagnostics = errorText)
        }
    }

    private fun currentClasspath(): String {
        val entries = linkedSetOf<String>()
        listOf(
            HttpException::class.java,
            ObjectMapper::class.java,
            Unit::class.java,
        ).forEach { cls ->
            cls.protectionDomain?.codeSource?.location?.let { url ->
                entries += Paths.get(url.toURI()).toString()
            }
        }
        System.getProperty("java.class.path")
            ?.split(File.pathSeparator)
            ?.filter { it.isNotBlank() }
            ?.let { entries.addAll(it) }
        return entries.joinToString(File.pathSeparator)
    }
}
