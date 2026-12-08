# Real Tool Output Fixtures

Every file in this directory was captured from real tool executions on this machine (never hand-written), except where explicitly noted.

| File | Command / Source | Tool Versions / JDK | Date (UTC) |
| --- | --- | --- | --- |
| `jdk25_flags.txt` | `java.exe <flag> -version 2>&1` across 12 JVM flags | JDK 25.0.1+8-LTS-27 | 2026-12-08 |
| `jdeps_jdk25.txt` | `javac -d classes UnsafeHolder.java && jdeps --jdk-internals --multi-release 21 -q classes` (using `sun.misc.Unsafe` because `sun.misc.BASE64Encoder` does not compile on JDK 25) | JDK 25.0.1+8-LTS-27 | 2026-12-08 |
