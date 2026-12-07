import asyncio
import base64
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.context_intelligence.collector import collect
from app.integrations.github_client import GitHubError
from app.jira_tickets import description_text, repository_candidates
from app.review import diff_models, manifest
from app.stack_evidence import describe


def test_dae45_pinned_openapi_evidence_when_working_ref_is_different():
    repo = "RogersCommunications/CITSEL-price-plan-ms"
    original = f"https://github.com/{repo}/blob/main/specs/price-plan-ms.yaml"
    document = {"type": "doc", "content": [{"type": "paragraph", "content": [
        {"type": "text", "text": "OpenAPI specification", "marks": [{"type": "link", "attrs": {"href": original}}]}
    ]}]}
    description = description_text(document)
    assert repository_candidates(document) == [repo]
    yaml = "openapi: 3.0.3\ninfo:\n  title: Price Plan API\n"
    rev = "a" * 40
    calls = []

    async def request(method, endpoint, **options):
        calls.append((method, endpoint, options))
        if endpoint == f"/repos/{repo}/commits/main":
            return {"sha": rev}
        if endpoint == f"/repos/{repo}/contents/specs/price-plan-ms.yaml":
            assert options["params"] == {"ref": rev}
            return {"type": "file", "encoding": "base64", "content": base64.b64encode(yaml.encode()).decode()}
        raise GitHubError("Missing candidate", 404)

    github = SimpleNamespace(validate_repository=lambda repo: None, _request=request)
    jira = SimpleNamespace(base_url="https://jira.example", mock=False,
        _request=AsyncMock(return_value={"comments": [], "total": 0}))
    state = {"jira_key": "DAE-45", "repository": repo, "checkout_ref": "feature/DAE-45-work",
             "base_sha": "b" * 40, "requirements": {"summary": "Update price plans", "description": description}}
    package = asyncio.run(collect(SimpleNamespace(mock_mode=False), jira, state, github=github))
    source = next(row for row in package["sources"] if row["source"] == "GitHub")
    assert source["status"] == "ready"
    item = source["items"][0]
    assert (item["url"], item["branch"], item["revision"], item["path"]) == (
        original, "main", rev, "specs/price-plan-ms.yaml")
    assert item["included"] and yaml in item["text"]
    assert any(row["id"] == item["id"] and row["text"] == yaml for row in package["prompt_items"])
    assert all(method == "GET" for method, *_ in calls)


def test_encoded_raw_link_preserves_branch_path_line_range_and_permission_reason():
    from app.github_references import EvidenceResolver, extract_github
    repo = "RogersCommunications/cross-repo"
    raw = f"https://raw.githubusercontent.com/{repo}/feature%2Fdemo/specs/My%20API.yml#L2-L3"
    ref = extract_github(raw)[0]
    assert repository_candidates(raw) == [repo]

    async def request(_, path, **kwargs):
        if path.endswith("/commits/feature%2Fdemo"):
            return {"sha": "c" * 40}
        if path.endswith("/contents/specs/My%20API.yml"):
            return {"type": "file", "encoding": "base64", "content": "b25lCnR3bwp0aHJlZQo="}
        raise GitHubError("Missing candidate", 404)

    github = SimpleNamespace(validate_repository=lambda repo: None, _request=request)
    item = asyncio.run(EvidenceResolver(github, {"repository":"RogersCommunications/working"}).resolve(ref))
    assert item["branch"] == "feature/demo" and item["path"] == "specs/My API.yml"
    assert item["text"] == "two\nthree"

    async def forbidden(*args, **kwargs):
        raise GitHubError("denied", 403)

    github._request = forbidden
    item = asyncio.run(EvidenceResolver(github, {}).resolve(ref))
    assert item["status"] == "unavailable" and "denied access" in item["reason"]


def test_published_comparison_ignores_later_workspace_edits(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()
    git("init")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Example")
    file = tmp_path / "api.yml"
    file.write_text("op: list\n")
    git("add", ".")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD")
    file.write_text("op: get\nname: API\n")
    git("commit", "-am", "published")
    commit = git("rev-parse", "HEAD")
    file.write_text("op: unpublished\n")
    rows = asyncio.run(manifest(tmp_path, base, revision=commit, statistics=True))
    assert rows[0]["additions"] == 2 and rows[0]["deletions"] == 1
    snapshots = asyncio.run(diff_models(tmp_path, base, rows[0]))
    assert "unpublished" not in snapshots["modified"]
    assert snapshots["modified"] == "op: get\nname: API\n"


def test_profile_defaults_and_validates_updates():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as api:
        assert api.get("/api/profile").json()["display_name"] == "Engineer"
        assert api.put("/api/profile", json={"display_name": "  "}).status_code == 422
        assert api.put("/api/profile", json={"display_name": "Name\nControl"}).status_code == 422
        assert api.put("/api/profile", json={"display_name": "  Workspace Reviewer  "}).status_code == 200
        assert api.get("/api/profile").json()["display_name"] == "Workspace Reviewer"


def test_stack_versions_report_only_manifest_evidence():
    pom = """<project><parent><groupId>org.springframework.boot</groupId>
        <version>3.4.2</version></parent><properties><java.version>17</java.version></properties></project>"""
    rows = describe({"pom.xml", "mvnw"}, {"pom.xml": pom})
    assert [(row["label"], row["value"]) for row in rows] == [
        ("Build tool", "Maven wrapper"), ("Language", "Java / JVM"), ("Java", "17"), ("Spring Boot", "3.4.2")]


def test_mermaid_preview_uses_theme_and_escapes_labels():
    from app.v2.diagrams import diagram_svg
    source = 'flowchart TD\nA[Start] --> B[End]'
    assert b"#f8f9ff" in diagram_svg(source)
    dark = diagram_svg(source, "dark")
    assert b"#192139" in dark and b"#eef1ff" in dark


def test_github_repository_tree_commit_pull_and_unsupported_reference():
    from app.github_references import EvidenceResolver, extract_github
    repo = "RogersCommunications/example"
    origin = f"https://github.com/{repo}"
    refs = extract_github(" ".join([origin, origin + "/tree/main/docs", origin + "/commit/abcdef0",
                                  origin + "/pull/12/files", origin + "/issues/10"]))
    revision = "d" * 40

    async def request(_method, endpoint, **options):
        if endpoint.endswith("/commits/main") or endpoint.endswith("/commits/abcdef0"):
            return {"sha": revision, "commit": {"message": "Update API"}, "files": [{"filename": "api.yml"}]}
        if endpoint.endswith("/contents/docs"):
            assert options["params"] == {"ref": revision}
            return [{"type":"file", "name":"contract.yml"}]
        if endpoint.endswith("/pulls/12"):
            return {"title":"Update schema", "state":"open", "body":"Review application contract",
                    "head":{"sha":revision, "ref":"feature/schema"}}
        raise GitHubError("Missing candidate", 404)

    github = SimpleNamespace(validate_repository=lambda repo: None, _request=request,
        repository=AsyncMock(return_value={"default_branch":"main", "description":"API repository"}))

    async def resolve():
        resolver = EvidenceResolver(github, {})
        return await asyncio.gather(*(resolver.resolve(ref) for ref in refs))

    repository, tree, commit, pull, issue = asyncio.run(resolve())
    assert "API repository" in repository["text"] and repository["revision"] == revision
    assert "contract.yml" in tree["text"] and tree["path"] == "docs"
    assert "api.yml" in commit["text"] and commit["revision"] == revision
    assert "Review application contract" in pull["text"] and pull["branch"] == "feature/schema"
    assert issue["status"] == "unavailable" and "Unsupported" in issue["reason"]
