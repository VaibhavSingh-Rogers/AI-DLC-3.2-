"""Hash the exact working-tree state to bind a review to its approved content."""
import hashlib
import os
from pathlib import Path
from app.execution import run_command

async def workspace_digest(workspace, mock=False):
    if mock:
        return "mock-unchanged-digest"
    from app.review import digest
    return await digest(workspace)


async def changed_paths_since(workspace, base_sha):
    """All tracked and untracked paths, including committed agent changes."""
    from app.review import manifest
    return [row['path'] for row in await manifest(Path(workspace).resolve(),base_sha)]
