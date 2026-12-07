"""Parse Jira GitHub links and resolve read-only evidence against an exact ref."""
import asyncio
import base64
import re
from dataclasses import dataclass
from hashlib import sha256
from urllib.parse import quote, unquote, urlsplit

from app.integrations.github_client import GitHubError
from app.review import git_bytes, restricted

HOSTS = {"github.com", "www.github.com", "raw.githubusercontent.com"}
URLS = re.compile(r'https?://[^\s<>"\]\[)]+', re.I)
REPO_PART = re.compile(r"[A-Za-z0-9_.-]+")
SHA = re.compile(r"[a-fA-F0-9]{40}")
LINE = re.compile(r"L(\d+)(?:-L?(\d+))?$")


@dataclass(frozen=True)
class GitHubReference:
    url: str
    repository: str
    kind: str
    parts: tuple[str, ...]
    fragment: str


def extract_github(text, organization=None):
    references = {}
    for match in URLS.finditer(text):
        url = match[0].rstrip(".,;:'")
        try:
            parsed = urlsplit(url)
            if parsed.hostname not in HOSTS or parsed.username or parsed.password or parsed.port:
                continue
        except ValueError:
            continue
        path = parsed.path.strip("/").split("/")
        if len(path) < 2:
            continue
        owner, repo = (unquote(part) for part in path[:2])
        repo = repo.removesuffix(".git")
        if any(part in {".", ".."} or not REPO_PART.fullmatch(part) for part in (owner, repo)):
            continue
        if parsed.hostname == "raw.githubusercontent.com":
            kind, tail = "raw", path[2:]
        elif len(path) == 2:
            kind, tail = "repository", []
        else:
            kind, tail = path[2].lower(), path[3:]
        # Context needs the repository path/ref; signed or secret query strings do not participate in resolution.
        if re.search(r'(?i)(?:^|&)[^=&]*(?:token|signature|credential|secret|apikey)[^=&]*=', parsed.query):
            url = parsed._replace(query="").geturl()
        references.setdefault(url, GitHubReference(url, f"{owner}/{repo}", kind, tuple(tail), parsed.fragment))
    if organization:
        existing = {ref.repository.casefold() for ref in references.values()}
        mentions = re.compile(r"(?<![A-Za-z0-9_.-])" + re.escape(organization) +
                              r"/([A-Za-z0-9_.-]+)(?![A-Za-z0-9_.-])", re.I)
        for match in mentions.finditer(text):
            name = match[1].removesuffix(".git").rstrip(".")
            if not name or name.casefold() in {"repositories", ".", ".."}:
                continue
            repo = f"{organization}/{name}"
            if repo.casefold() in existing:
                continue
            url = f"https://github.com/{repo}"
            references[url] = GitHubReference(url, repo, "repository", (), "")
            existing.add(repo.casefold())
    return list(references.values())


def split_ref_candidates(parts, *, file_required):
    # Split before decoding, so feature%2Fstory remains one ref segment.
    decoded = [unquote(part) for part in parts]
    if decoded[:2] == ["refs", "heads"] or decoded[:2] == ["refs", "tags"]:
        namespace, decoded = "/".join(decoded[:2]) + "/", decoded[2:]
    else:
        namespace = ""
    stop = len(decoded) - int(file_required)
    for index in range(stop, max(0, stop - 16), -1):
        ref = namespace + "/".join(decoded[:index])
        path = "/".join(decoded[index:])
        if not ref or any(part in {".", "..", ""} for part in ref.split("/")):
            continue
        yield ref, path


def text_excerpt(content, fragment):
    line = LINE.fullmatch(fragment)
    if line:
        start = int(line[1])
        end = max(start, int(line[2] or line[1]))
        rows = content.splitlines()
        if start < 1 or start > len(rows) or end > len(rows):
            raise ValueError("Linked line range does not exist in the resolved file")
        excerpt = "\n".join(rows[start-1:min(end, start + 399)])
        return excerpt[:20000], end >= start + 400 or len(excerpt) > 20000
    return content[:20000], len(content) > 20000


class EvidenceResolver:
    def __init__(self, github, state):
        self.github = github
        self.state = state
        self.queries = {}
        self.limit = asyncio.Semaphore(5)

    async def api(self, endpoint, *, ref=None):
        key = (endpoint, ref)
        if key not in self.queries:
            async def request():
                async with self.limit:
                    return await self.github._request("GET", endpoint, **({"params": {"ref": ref}} if ref else {}))
            self.queries[key] = asyncio.create_task(request())
        return await self.queries[key]

    async def revision(self, repo, ref):
        data = await self.api(f"/repos/{repo}/commits/{quote(ref, safe='')}")
        revision = data.get("sha")
        if not revision or not SHA.fullmatch(revision):
            raise ValueError("GitHub did not return an immutable commit SHA")
        return revision, data

    async def local_text(self, repo, revision, path):
        root = self.state.get("repository_workspace")
        if not root or repo.casefold() != self.state.get("repository", "").casefold() or revision != self.state.get("base_sha"):
            return None
        try:
            tree = await git_bytes(root, "ls-tree", "-z", revision, "--", path)
            if tree.split(b" ", 1)[0] not in {b"100644", b"100755"}:
                return None
            size = int(await git_bytes(root, "cat-file", "-s", f"{revision}:{path}"))
            if size > 200000:
                raise ValueError("Linked file exceeds the 200 KB evidence limit")
            content = await git_bytes(root, "show", f"{revision}:{path}")
        except (OSError, ValueError) as error:
            if "200 KB" in str(error):
                raise
            return None
        return self.decode(content)

    @staticmethod
    def decode(content):
        if b"\0" in content:
            raise ValueError("Binary files cannot be included as text evidence")
        try:
            return content.decode("utf-8")
        except UnicodeError:
            raise ValueError("Linked file is not valid UTF-8") from None

    async def file_text(self, root, repo, revision, path):
        if restricted(path) or any(part in {"", ".", ".."} for part in path.split("/")):
            raise ValueError("Linked path is restricted or invalid")
        local = await self.local_text(repo, revision, path)
        if local is not None:
            return local
        data = await self.api(f"{root}/contents/{quote(path, safe='/')}", ref=revision)
        if not isinstance(data, dict) or data.get("type") != "file" or data.get("encoding") != "base64":
            raise ValueError("GitHub did not return a readable text file at the exact path")
        if data.get("size", 0) > 200000:
            raise ValueError("Linked file exceeds the 200 KB evidence limit")
        return self.decode(base64.b64decode(data["content"]))

    async def resolve(self, link):
        repo = link.repository
        item = {"id": "GIT-" + sha256(link.url.encode()).hexdigest()[:10], "title": repo,
                "url": link.url, "repository": repo, "reference_type": link.kind}
        root = f"/repos/{repo}"
        try:
            if self.github:
                self.github.validate_repository(repo)
            if link.kind in {"blob", "tree", "raw"}:
                ref, path, revision = await self.resolve_path(link)
                item.update(branch=ref, path=path, revision=revision, title=path or repo)
                if link.kind == "tree":
                    if path and restricted(path):
                        raise ValueError("Linked directory is restricted")
                    entries = await self.api(f"{root}/contents/{quote(path, safe='/')}", ref=revision)
                    if not isinstance(entries, list):
                        raise ValueError("The tree URL does not identify a directory")
                    excerpt = "\n".join(f"{row['type']} {row['name']}" for row in entries[:80]
                                        if row.get("name") and not restricted(row["name"]))
                    truncated = len(entries) > 80
                else:
                    source = await self.file_text(root, repo, revision, path)
                    excerpt, truncated = text_excerpt(source, link.fragment)
                    if LINE.fullmatch(link.fragment):
                        item["lines"] = link.fragment
            elif link.kind == "repository":
                metadata = await self.github.repository(repo)
                ref = metadata.get("default_branch")
                revision, _ = await self.revision(repo, ref) if ref else (None, None)
                item.update(branch=ref, revision=revision)
                excerpt = f"Repository: {repo}\nDefault branch: {ref or 'unavailable'}"
                if metadata.get("description"):
                    excerpt += "\n" + metadata["description"]
                truncated = False
            elif link.kind == "commit" and len(link.parts) == 1 and re.fullmatch(r"[a-fA-F0-9]{7,40}", link.parts[0]):
                revision, data = await self.revision(repo, link.parts[0])
                item["revision"] = revision
                message = (data.get("commit") or {}).get("message", "")
                paths = [row.get("filename", "") for row in data.get("files", [])[:80]]
                excerpt, truncated = text_excerpt(message + "\n\nChanged files\n" + "\n".join(
                    path for path in paths if path and not restricted(path)), "")
            elif link.kind == "pull" and link.parts and re.fullmatch(r"[0-9]{1,12}", link.parts[0]):
                pull = await self.api(f"{root}/pulls/{link.parts[0]}")
                head = pull.get("head") or {}
                revision = head.get("sha")
                if not revision or not SHA.fullmatch(revision):
                    raise ValueError("Pull request has no immutable head revision")
                item.update(branch=head.get("ref"), revision=revision, title=pull.get("title") or repo)
                text = f"Pull request #{link.parts[0]} · {pull.get('state', 'unknown')}\n{item['title']}\n{pull.get('body') or ''}"
                excerpt, truncated = text_excerpt(text, "")
            else:
                raise ValueError(f"Unsupported GitHub reference ({link.kind})")
            return {**item, "status": "ready", "text": excerpt, "truncated": truncated}
        except GitHubError as error:
            reason = {401: "GitHub authentication required", 403: "GitHub or repository policy denied access",
                      404: "GitHub could not find this ref or path, or this identity cannot see it",
                      422: "GitHub rejected the linked reference", 503: "Could not connect to GitHub"}.get(
                          error.status_code, "GitHub service unavailable")
            return {**item, "status": "unavailable", "reason": reason}
        except (OSError, KeyError, ValueError, TypeError, AttributeError) as error:
            reason = str(error) if isinstance(error, ValueError) else "GitHub evidence could not be read"
            return {**item, "status": "unavailable", "reason": reason}

    async def resolve_path(self, link):
        for ref, path in split_ref_candidates(link.parts, file_required=link.kind != "tree"):
            if not self.github:
                local_ref = self.state.get("checkout_ref") or (self.state.get("repo_config") or {}).get("default_branch")
                base = self.state.get("base_sha")
                if base and ref in (local_ref, base):
                    return ref, path, base
                continue
            try:
                revision, _ = await self.revision(link.repository, ref)
                return ref, path, revision
            except GitHubError as error:
                if error.status_code not in {404, 422}:
                    raise
        raise ValueError("No matching linked ref was found, or this identity cannot see it")
