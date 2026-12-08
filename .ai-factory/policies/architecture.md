# Architecture policy

Keep `httpkt-dsl` and `httpkt-functions` independently consumable on the JDK HTTP client and the existing runtime dependency footprint. Keep HTTP behavior explicit and reuse existing module-local logic. Adding `httpkt-core`, merging modules or adding runtime dependencies requires a separate owner decision. This factory uses local files and existing build tools.

Check signatures, JVM class and file facade names, module names and inline helper compatibility. Follow the Java and Kotlin compatibility levels in [AGENTS.md](../../AGENTS.md). Treat intentional behavior changes separately from source and binary compatibility.
