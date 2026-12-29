import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


@dataclass(frozen=True)
class StackProfile:
    name: str
    display_name: str
    guidance: str
    codeql_language: str
    commands: dict[str, list[list[str]]]
    detection: list[dict]

    def checks(self, workspace: str) -> list[list[str]]:
        root = Path(workspace)
        if self.name == "generic":
            if (root / "Makefile").is_file():
                makefile = (root / "Makefile").read_text(encoding="utf-8")
                if "test:" in makefile:
                    return [["make", "test"]]
            if (root / "go.mod").is_file():
                return [["go", "test", "./..."]]
            if (root / "Cargo.toml").is_file():
                return [["cargo", "test", "--locked"]]
            if list(root.glob("*.sln")) or list(root.glob("*.csproj")):
                return [["dotnet", "test"]]
            raise ValueError("No safe test command for this repository. Add a stack profile before publishing")
        if self.name in {"angular", "node"}:
            package = root / "package.json"
            if not package.is_file():
                raise ValueError("A package.json is required for this stack")
            scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts") or {}
            commands = [["npm", "ci", "--prefer-offline", "--no-audit", "--no-fund", "--engine-strict", "--legacy-peer-deps"] if (root / "package-lock.json").is_file() else ["npm", "install", "--ignore-scripts", "--prefer-offline", "--no-audit", "--no-fund", "--engine-strict", "--legacy-peer-deps"]]
            if "test:ci" in scripts:
                commands.append(["npm", "run", "test:ci"])
            elif "test" in scripts and "no test specified" not in scripts["test"].lower():
                commands.append(["npm", "run", "test", "--", "--watch=false"] if self.name == "angular" and "--watch" not in scripts["test"] else ["npm", "run", "test"])
            else:
                raise ValueError("No runnable test script (test or test:ci) in package.json")
            build = "build:prod" if "build:prod" in scripts else "build" if "build" in scripts else None
            if build:
                commands.append(["npm", "run", build])
            elif self.name == "angular":
                raise ValueError("Angular project has no build script")
            return commands
        tool = next((marker for marker in self.commands if marker != "default" and (root / marker).is_file()), "default")
        if tool not in self.commands:
            raise ValueError(f"No supported build file found for stack {self.name}")
        return self.commands[tool]


class StackRegistry:
    def __init__(self, directory=None):
        directory = Path(directory) if directory else Path(__file__).resolve().parent.parent / "stacks"
        self.profiles = {}
        for path in sorted(directory.glob("*.json")):
            profile = StackProfile(**json.loads(path.read_text(encoding="utf-8")))
            if not profile.commands or any(
                not commands or any(not command or not all(isinstance(arg, str) for arg in command) for command in commands)
                for commands in profile.commands.values()
            ):
                raise ValueError(f"Invalid command profile: {profile.name}")
            self.profiles[profile.name] = profile

    def get(self, name):
        if name not in self.profiles:
            raise ValueError(f"Unsupported stack: {name}")
        return self.profiles[name]

    def module_folders(self, paths):
        markers = set()
        for profile in self.profiles.values():
            for rule in profile.detection:
                markers.update(rule.get("files", []))
                markers.update(rule.get("contains", {}))
                if rule.get("dependencies"):
                    markers.add("package.json")
        excluded = {"test", "tests", "docs", "samples", "example", "examples", "vendor",
                    "node_modules", "build", "target", "dist"}
        folders = set()
        for path in map(PurePosixPath, paths):
            parts = path.parts[:-1]
            if 1 <= len(parts) <= 3 and path.name in markers and not any(
                segment.casefold() in excluded or segment.startswith(".") for segment in parts
            ):
                folders.add(path.parent.as_posix())
        return sorted(folders, key=lambda folder: (folder.count("/"), folder))

    def workspace_evidence(self, workspace):
        root = Path(workspace)
        paths = {file.name for file in root.iterdir() if file.is_file() and not file.is_symlink()}
        return self.evidence(paths, lambda name: (root / name).read_text(encoding="utf-8"))

    def evidence(self, files, read):
        matches = {}
        for profile in self.profiles.values():
            for rule in profile.detection:
                names = set(rule.get("files", [])) | set(rule.get("contains", {}))
                if rule.get("dependencies"):
                    names.add("package.json")
                if not names or not names <= files:
                    continue
                try:
                    if any(value not in read(name) for name, value in rule.get("contains", {}).items()):
                        continue
                    if rule.get("dependencies"):
                        package = json.loads(read("package.json"))
                        dependencies = {*package.get("dependencies", {}), *package.get("devDependencies", {})}
                        if not set(rule["dependencies"]) <= dependencies:
                            continue
                except (OSError, ValueError, TypeError):
                    continue
                matches.setdefault(profile.name, set()).update(names)
        if "springboot" in matches:
            matches.pop("java", None)
        if "angular" in matches:
            matches.pop("node", None)
        wrappers = files & {"mvnw", "mvnw.cmd", "gradlew", "gradlew.bat"}
        for name in matches.keys() & {"java", "springboot"}:
            matches[name].update(wrappers)
        return [{"stack": name, "files": sorted(paths)} for name, paths in matches.items()]

    def detect(self, workspace):
        matches = self.workspace_evidence(workspace)
        if len(matches) != 1:
            profiles = ", ".join(row["stack"] for row in matches)
            raise ValueError(f"Select a technology stack explicitly ({profiles or 'no supported manifest detected'})")
        return self.get(matches[0]["stack"])



stacks = StackRegistry()