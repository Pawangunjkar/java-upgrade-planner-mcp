plugins {
    java
    id("org.springframework.boot") version "2.7.18"
}

java {
    toolchain {
        languageVersion.set(JavaLanguageVersion.of(11))
    }
}

dependencies {
    implementation("org.springframework.boot:spring-boot-starter-web:2.7.18")
    testImplementation("org.junit.jupiter:junit-jupiter:5.9.3")
}

tasks.test {
    useJUnitPlatform()
}
