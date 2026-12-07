"""Shared factual delivery evidence for initial verification and recovery."""
from urllib.parse import quote


def delivery_evidence(state):
    story = state.get("requirements") or {}
    sources = (state.get("context_package") or {}).get("sources", [])
    repo = "https://github.com/" + state["repository"]
    sha = state.get("commit_sha")
    branch = state.get("branch")
    return {
        "story_title": story.get("summary") or state.get("story"),
        "requirements": story.get("description"),
        "acceptance_criteria": story.get("acceptance_criteria") or [],
        "test_plan": state.get("tasks", []),
        "architecture": (state.get("architecture") or {}).get("proposal"),
        "context_sources": [{"source": source["source"], "status": source["status"],
            "included": [dict(id=item["id"], title=item.get("title"), url=item.get("url"))
                         for item in source["items"] if item.get("included")]} for source in sources],
        "ignored_findings": state.get("ignored_findings", []),
        "commit_url": f"{repo}/commit/{sha}" if sha and sha != "mock-sha" else None,
        "branch_url": f"{repo}/tree/{quote(branch, safe='')}" if branch and sha != "mock-sha" else None,
    }
