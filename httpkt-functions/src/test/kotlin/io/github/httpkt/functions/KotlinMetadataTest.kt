package io.github.httpkt.functions

import org.junit.jupiter.api.Test
import kotlin.test.assertEquals

class KotlinMetadataTest {

    /**
     * A project on Kotlin 1.9, which is what Spring Boot 3 sets up, can only compile against
     * classes whose Kotlin metadata is 1.9 or older (2.0 at most). Versions 1.0.0 to 1.1.0 of
     * this library carried 2.1 metadata and failed there with "Module was compiled with an
     * incompatible version of Kotlin".
     */
    @Test
    fun `the library carries Kotlin 1_9 metadata`() {
        val metadata = RequestConfig::class.java.getAnnotation(Metadata::class.java)

        assertEquals(listOf(1, 9), metadata.metadataVersion.take(2))
    }
}
