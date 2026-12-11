# Quality policy

Use Maven compilation, JUnit with Surefire reports, WireMock on local dynamic ports, and the packaged Kotlin consumer checks. For behavior changes, first demonstrate the intended assertion failing against the approved baseline. Preserve the exact command, JDK and Maven versions, counts and exit code. Then verify the full reactor and consumers on the candidate. CI covers Java 11 and 21. Record which JDKs actually ran.

Use dependency analysis for POM or dependency findings, coverage when it answers a specific test gap, and release validation only when the owner authorizes the appropriate scope. Report blocked or skipped gates explicitly. AI reviews supplement source evidence and executable verification.
