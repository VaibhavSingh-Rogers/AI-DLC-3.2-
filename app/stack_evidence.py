"""Read only declared stack facts from branch-pinned build files."""
import json
from xml.etree import ElementTree


def describe(files, snippets):
    rows = []

    def add(label, value, file):
        if isinstance(value, str) and 0 < len(value.strip()) <= 140:
            rows.append({"label": label, "value": value.strip(), "file": file})

    if "package.json" in files:
        add("Build tool", "npm", "package.json")
        add("Language", "TypeScript" if "tsconfig.json" in files else "JavaScript / Node.js", "package.json")
        try:
            package = json.loads(snippets.get("package.json", ""))
            engines = package.get("engines") or {}
            add("Node.js", engines.get("node"), "package.json")
            add("npm", engines.get("npm"), "package.json")
            add("Package manager", package.get("packageManager"), "package.json")
            deps = {**(package.get("dependencies") or {}), **(package.get("devDependencies") or {})}
            add("Angular", deps.get("@angular/core"), "package.json")
            add("TypeScript", deps.get("typescript"), "package.json")
            add("React", deps.get("react"), "package.json")
        except (ValueError, TypeError, AttributeError):
            pass
    if "pom.xml" in files:
        add("Build tool", "Maven wrapper" if files & {"mvnw", "mvnw.cmd"} else "Maven", "pom.xml")
        add("Language", "Java / JVM", "pom.xml")
        try:
            pom = ElementTree.fromstring(snippets.get("pom.xml", ""))
            add("Java", pom.findtext("./{*}properties/{*}java.version")
                or pom.findtext("./{*}properties/{*}maven.compiler.release"), "pom.xml")
            if pom.findtext("./{*}parent/{*}groupId") == "org.springframework.boot":
                add("Spring Boot", pom.findtext("./{*}parent/{*}version"), "pom.xml")
        except ElementTree.ParseError:
            pass
    gradle = next((file for file in ("build.gradle.kts", "build.gradle") if file in files), None)
    if gradle:
        add("Build tool", "Gradle wrapper" if files & {"gradlew", "gradlew.bat"} else "Gradle", gradle)
        add("Language", "JVM (Kotlin or Java)", gradle)
    python = next((file for file in ("pyproject.toml", "requirements.txt", "setup.py") if file in files), None)
    if python:
        add("Language", "Python", python)
        if python == "pyproject.toml":
            import tomllib
            try:
                project = tomllib.loads(snippets.get(python, ""))
                add("Python", (project.get("project") or {}).get("requires-python"), python)
            except (ValueError, TypeError, AttributeError):
                pass
    for marker, label in ((".nvmrc", "Node.js"), (".java-version", "Java"), (".python-version", "Python")):
        add(label, snippets.get(marker), marker)
    return rows
