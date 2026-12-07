"""Untruncated change manifest, on-demand diffs and safe workspace text editing."""
import asyncio
import hashlib
import os
import stat
from pathlib import Path, PurePosixPath
from difflib import unified_diff


def safe_env():
    return {k:v for k,v in os.environ.items() if not k.upper().startswith(('GITHUB_', 'GH_TOKEN', 'JIRA_', 'FIGMA_', 'SONAR_', 'RAG_', 'API_TOKEN', 'DATABASE_URL', 'CONFLUENCE_', 'DYNATRACE_', 'GIT_CONFIG_', 'COPILOT_GITHUB_TOKEN'))}


def restricted(name):
    p = PurePosixPath(name); n = p.name.lower()
    return (p.is_absolute() or '..' in p.parts or '.git' in p.parts or '\\' in name or ':' in name
            or n == '.env' or (n.startswith('.env.') and n != '.env.example')
            or p.suffix.lower() in {'.pem','.key','.p12','.pfx'}
            or n in {'.npmrc','.pypirc','credentials.json','id_rsa','id_ed25519'})


async def git_bytes(root, *args):
    proc = await asyncio.create_subprocess_exec('git', *args, cwd=root, env={**safe_env(),'GIT_LITERAL_PATHSPECS':'1'}, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), 120)
    except BaseException:
        if proc.returncode is None:
            proc.kill(); await proc.wait()
        raise
    if proc.returncode:
        raise ValueError('Git inspection failed: '+args[0])
    return out


async def manifest(root, base, *, revision=None, statistics=False):
    args = (base, revision) if revision else (base,)
    display = "--numstat" if statistics else "--name-only"
    tracked, untracked = await asyncio.gather(
        git_bytes(root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", display, "-z", *args, "--"),
        git_bytes(root, "ls-files", "--others", "--exclude-standard", "-z") if not revision else asyncio.sleep(0, result=b""),
    )

    def names(raw):
        return set(raw.decode("utf-8", "strict").rstrip("\0").split("\0")) - {""}

    counts = {}
    if statistics:
        for row in tracked.split(b"\0"):
            if not row:
                continue
            adds, drops, name = row.split(b"\t", 2)
            counts[name.decode("utf-8")] = (int(adds), int(drops)) if adds.isdigit() and drops.isdigit() else (None, None)
        tracked_paths = set(counts)
    else:
        tracked_paths = names(tracked)
    untracked_paths = names(untracked)

    def scan():
        files = []
        for name in sorted(tracked_paths | untracked_paths):
            path = root / name
            blocked = restricted(name)
            if not revision:
                blocked = blocked or not path.resolve().is_relative_to(root) or path.is_symlink()
                if path.exists() and not path.is_file():
                    blocked = True
            try:
                info = path.stat() if not revision and not blocked and path.is_file() else None
            except FileNotFoundError:
                info = None
            size = info.st_size if info else None
            additions, deletions = counts.get(name, (None, None))
            if statistics and not blocked and size is not None and name in untracked_paths:
                with path.open("rb") as stream:
                    head = stream.read(8192)
                    if b"\0" not in head:
                        additions, last = head.count(b"\n"), head[-1:]
                        for chunk in iter(lambda: stream.read(131072), b""):
                            additions += chunk.count(b"\n")
                            last = chunk[-1:]
                        additions += int(bool(last and last != b"\n"))
                        deletions = 0
            files.append({"path": name, "kind": "new" if name in untracked_paths else "tracked",
                          "size": size, "blocked": blocked, "revision": revision,
                          "additions": additions, "deletions": deletions,
                          "modified_ns": info.st_mtime_ns if info else None})
        return files

    return await asyncio.to_thread(scan)


async def digest(root, base='HEAD'):
    """Hash HEAD, path identities, modes and actual file bytes, including untracked files."""
    root=Path(root).resolve()
    rows=await manifest(root,base)
    head=await git_bytes(root,'rev-parse','HEAD')
    def calculate():
        h=hashlib.sha256(head)
        for row in rows:
            name=row['path']; p=root/name
            h.update(name.encode()+b'\0')
            if p.is_symlink(): h.update(b'link\0'+os.readlink(p).encode()); continue
            if not p.exists(): h.update(b'deleted\0'); continue
            if not p.resolve().is_relative_to(root) or not p.is_file(): raise ValueError('Unsafe changed path')
            h.update(str(stat.S_IMODE(p.stat().st_mode)).encode()+b'\0')
            file_hash=hashlib.sha256()
            with p.open('rb') as f:
                for chunk in iter(lambda:f.read(1024*1024),b''): file_hash.update(chunk)
            h.update(file_hash.digest())
        return h.hexdigest()
    return await asyncio.to_thread(calculate)


async def file_diff(root, base, row, offset=0, limit=120000):
    name=row['path']; p=root/name
    if row['blocked']: raise ValueError('Restricted or unsafe file')
    if not row.get("revision") and p.is_file() and p.stat().st_size > 2_000_000:
        return {"path": name, "diff": "This file exceeds the 2 MB review preview limit. Inspect the workspace or published commit.",
                "offset": 0, "total": 0, "next_offset": None}
    if row['kind']=='new':
        raw=await asyncio.to_thread(p.read_bytes)
        try:
            text=raw.decode('utf-8'); assert '\0' not in text
            data=''.join(unified_diff([],text.splitlines(keepends=True),fromfile='/dev/null',tofile='b/'+name))
        except (UnicodeError,AssertionError): data=f'Binary file: {name} ({len(raw)} bytes; SHA-256 {hashlib.sha256(raw).hexdigest()})'
    else:
        args = (base, row["revision"]) if row.get("revision") else (base,)
        data = (await git_bytes(root, "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                                *args, "--", name)).decode("utf-8", "replace")
    return {'path':name,'diff':data[offset:offset+limit],'offset':offset,'total':len(data),'next_offset':offset+limit if len(data)>offset+limit else None}


async def diff_models(root, base, row, limit=400_000):
    """Return bounded UTF-8 snapshots for a continuous Monaco comparison."""
    path = row["path"]
    file = root / path
    revision = row.get("revision")
    if row["blocked"]:
        return None
    if not revision and (file.is_symlink() or not file.resolve().is_relative_to(root)):
        return None
    if not revision and file.exists() and (not file.is_file() or file.stat().st_size > limit):
        return None

    async def snapshot(ref):
        tree = await git_bytes(root, "ls-tree", "-z", ref, "--", path)
        if not tree:
            return b""
        if tree.split(b" ", 1)[0] not in {b"100644", b"100755"}:
            return None
        if int(await git_bytes(root, "cat-file", "-s", f"{ref}:{path}")) > limit:
            return None
        return await git_bytes(root, "show", f"{ref}:{path}")

    def read():
        if not file.is_file():
            return b""
        with file.open("rb") as stream:
            return stream.read(limit + 1)

    original, modified = await asyncio.gather(
        snapshot(base) if row["kind"] != "new" else asyncio.sleep(0, result=b""),
        snapshot(revision) if revision else asyncio.to_thread(read),
    )
    if any(raw is None or len(raw) > limit or b"\0" in raw for raw in (original, modified)):
        return None
    try:
        return {"original": original.decode("utf-8"), "modified": modified.decode("utf-8")}
    except UnicodeError:
        return None
