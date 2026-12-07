import re



def description_text(value):
    """Flatten both Jira wiki text and Atlassian Document Format."""
    if isinstance(value, str):
        return re.sub(r"\[([^|\[\]\n]+)\|(https?://[^\]\s]+)\]", r"\1 (\2)", value)
    if isinstance(value, list):
        return "\n".join(filter(None, map(description_text, value)))
    if not isinstance(value, dict):
        return ""
    node_type = value.get("type")
    attrs = value.get("attrs") or {}
    if node_type == "hardBreak":
        return "\n"
    parts = [str(value.get("text") or "")]
    links = [attrs.get("href") or attrs.get("url")]
    links.extend((mark.get("attrs") or {}).get("href") for mark in value.get("marks") or []
                 if isinstance(mark, dict) and mark.get("type") == "link")
    parts.extend(f" ({link})" if parts[0] and parts[0] != link else link
                 for link in dict.fromkeys(links) if isinstance(link, str) and link != parts[0])
    children = [description_text(child) for child in (value.get("content") or [])]
    separator = "" if node_type in {"paragraph", "heading", "codeBlock"} else "\n"
    parts.append(separator.join(children))
    rendered = "".join(parts)
    return f"- {rendered}" if node_type == "listItem" else rendered


def acceptance_criteria(description):
    heading = re.search(r"(?im)^\s*(?:h[1-6]\.\s*|#{1,6}\s*)?\**Acceptance Criteria\**\s*:?[^\S\n]*", description)
    if not heading:
        return []
    block = re.split(r"(?im)^\s*(?:h[1-6]\.\s+|#{1,6}\s+|(?:Notes|Testing|Dependencies|Out of scope|References)\s*:)", description[heading.end():], maxsplit=1)[0]
    return [line for raw in block.splitlines()
            if (line := re.sub(r"^\s*(?:[-*]\s+|\d+[.)]\s+)", "", raw).strip())]



def repository_candidates(description, organization="RogersCommunications"):
    text = description_text(description)
    candidates = set()
    from app.github_references import extract_github
    for link in extract_github(text, organization):
        owner, name = link.repository.split("/", 1)
        if owner.casefold() == organization.casefold():
            candidates.add(f"{organization}/{name}")
    return sorted(candidates, key=str.casefold)


def normalize_issue(issue, organization="RogersCommunications"):
    fields = issue.get("fields") or {}
    description = description_text(fields.get("description"))
    return {
        "key": issue.get("key", ""),
        "summary": fields.get("summary", ""),
        "description": description,
        "status": (fields.get("status") or {}).get("name", "Unknown"),
        "issue_type": (fields.get("issuetype") or {}).get("name", "Issue"),
        "updated": fields.get("updated"),
        "project": (fields.get("project") or {}).get("key"),
        "repository_candidates": repository_candidates(description, organization),
    }