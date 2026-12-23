"""A tiny Maven cache for computers that have never built a Spring Boot project (such as CI runners)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

BOOT = "org/springframework/boot"
REAL_M2 = Path.home() / ".m2" / "repository"


def build_fake_m2(root: Path) -> Path:
    def pom(artifact: str, body: str) -> None:
        folder = root / BOOT / artifact / "2.7.18"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{artifact}-2.7.18.pom").write_text(
            f"<project><groupId>org.springframework.boot</groupId><artifactId>{artifact}</artifactId>"
            f"<version>2.7.18</version>{body}</project>",
            encoding="utf-8",
        )

    pom(
        "spring-boot-starter-parent",
        "<parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-dependencies</artifactId>"
        "<version>2.7.18</version></parent>",
    )
    managed = (("org.apache.tomcat.embed", "tomcat-embed-core", "9.0.83"), ("org.mockito", "mockito-core", "4.5.1"))
    pom(
        "spring-boot-dependencies",
        "<dependencyManagement><dependencies>"
        + "".join(
            f"<dependency><groupId>{g}</groupId><artifactId>{a}</artifactId><version>{v}</version></dependency>" for g, a, v in managed
        )
        + "</dependencies></dependencyManagement>",
    )
    prop = {
        "name": "spring.redis.host",
        "deprecation": {"level": "error", "replacement": "spring.data.redis.host"},
    }
    jar_dir = root / BOOT / "spring-boot-autoconfigure" / "3.4.1"
    jar_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(jar_dir / "spring-boot-autoconfigure-3.4.1.jar", "w") as zf:
        zf.writestr("META-INF/spring-configuration-metadata.json", json.dumps({"properties": [prop]}))
    return root


def m2_for_tests(tmp_path: Path) -> Path:
    """The real cache when it holds the Spring Boot files the tests need, else the fake one."""
    if (REAL_M2 / BOOT / "spring-boot-dependencies/2.7.18/spring-boot-dependencies-2.7.18.pom").is_file() and (
        REAL_M2 / BOOT / "spring-boot-autoconfigure/3.4.1/spring-boot-autoconfigure-3.4.1.jar"
    ).is_file():
        return REAL_M2
    return build_fake_m2(tmp_path / "m2")
