import os
import inspect
import asyncio
import time
from langgraph.config import get_stream_writer
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt
from langgraph.checkpoint.memory import InMemorySaver
from app.security import workspace_digest
from app.workflow.state import AIDLCState
from app.execution import run_command
from app.stacks import stacks
from app.integrations.figma_client import prompt_context as figma_prompt
from app.context_intelligence.collector import collect, prompt_context as evidence_prompt

def prompt_context(state):
    return evidence_prompt(state) + figma_prompt(state)



def story_for_prompt(state):
    story = state["requirements"]
    description = story.get("description")
    evidence = (state.get("context_package") or {}).get("prompt_items", [])
    if any(item["id"] == "JIRA-1" and item["text"] == description for item in evidence):
        return {**story, "description": "See the JIRA-1 evidence below."}
    return story

def build_graph(services, checkpointer=None):
    jira, github, sonar, copilot, settings = services

    async def load_story(state):
        story = (await jira.get_story(state["jira_key"]) if state.get("status") == "context_refresh_requested"
                 else state.get("requirements") or await jira.get_story(state["jira_key"]))
        package = await collect(settings, jira, {**state,"requirements":story}, github=github)
        previous = state.get("context_package") or {}
        refreshed = state.get("status") == "context_refresh_requested"
        previous_sources = [(source.get("source"), source.get("status")) for source in previous.get("sources", [])]
        current_sources = [(source["source"], source["status"]) for source in package["sources"]]
        unchanged = (refreshed and story == state.get("requirements") and
                     previous.get("prompt_items") == package["prompt_items"] and previous_sources == current_sources)
        return {"story": story["summary"], "requirements": story, "context_package": package,
                "status": "context_unchanged" if unchanged else "requirements_loaded"}

    async def architecture(state):
        profile = stacks.get(state["stack"])
        result = await copilot.run_agent(
            f"{profile.name}-architect",
            f"Inspect the repository without modifying it. Propose a concise architecture and test plan for this exact Jira story:\n{story_for_prompt(state)}\nReviewer feedback: {state.get('review_feedback', 'none')}\nDo not invent requirements or use a fixed example endpoint." + prompt_context(state),
            state["workspace"], guidance=profile.guidance, read_only=True, run_id=state["run_id"], session_tag="architecture", model=state.get("copilot_model"),
        )
        return {
            "architecture": {
                "stack": profile.name,
                "proposal": result["summary"],
                "guidance": profile.guidance,
            },
            "status": "architecture_ready"
        }

    def human_approval(state):
        decision = interrupt({
            "type": "architecture_approval",
            "message": "Approve plan before coding.",
            "architecture": state["architecture"]
        })
        if decision.get("action") == "refresh_context":
            return {"status": "context_refresh_requested"}
        if decision.get("action") == "revise":
            return {"status": "architecture_revision_requested", "review_feedback": decision["comment"],
                    "human_revisions": state.get("human_revisions", 0) + 1, "approval": decision}
        if not decision.get("approved"):
            return {"status": "rejected", "approval": decision}
        return {"status": "approved", "approval": decision}

    async def code_approval(state):
        digest_before = await workspace_digest(state["repository_workspace"], settings.mock_mode)
        decision = interrupt({
            "type": "code_approval",
            "message": "Tests passed. Review the live diff before allowing this run to push only the feature branch. PR creation is optional at the end.",
            "branch": state["branch"],
            "test_result": state["test_result"],
            "diff_url": f"/api/workflows/{state['run_id']}/diff",
            "change_digest": digest_before,
        })
        if decision.get("action") == "revalidate":
            return {"status":"manual_revalidation_requested"}
        if decision.get("approved") and decision.get("action") != "revise" and (decision.get("change_digest") != digest_before or
                                         state.get("validation_digest",digest_before) != digest_before or
                                         await workspace_digest(state["repository_workspace"], settings.mock_mode) != digest_before):
            raise ValueError("Code changed after the review snapshot; approval invalidated")
        if decision.get("action") == "revise":
            return {"status": "code_revision_requested", "review_feedback": decision["comment"],
                    "human_revisions": state.get("human_revisions", 0) + 1, "approval": decision}
        if not decision.get("approved"):
            return {"status": "rejected", "approval": decision}
        return {"status": "code_approved", "approval": decision}

    def plan(state):
        profile = stacks.get(state["stack"])
        return {
            "tasks": [
                {"id": "T1", "agent": f"{profile.name}-developer", "description": "Implement the approved story and architecture"},
                {"id": "T2", "agent": f"{profile.name}-developer", "description": "Add tests covering the story acceptance criteria"}
            ],
            "status": "planned"
        }

    async def develop(state):
        profile = stacks.get(state["stack"])
        prompt = f"""
    Implement Jira story {state['jira_key']} in the {profile.display_name} target.

Story:
{story_for_prompt(state)}

Architecture:
{state['architecture']}

Tasks:
{state['tasks']}

Reviewer feedback / correction:
{state.get('review_feedback', 'None')}

Approved edit scope:
- Maximum changed files: {state.get('max_changed_files', 10)}
- Allowed path patterns: {state.get('allowed_paths') or 'Only files strictly necessary for the story'}
- If additional files are needed, explain the requirement and stop rather than editing outside the scope.

Rules:
- Inspect the existing repository before editing.
- Reuse existing patterns and dependencies.
- Do not change unrelated code.
- Follow the selected stack guidance and approved architecture.
- Add/update tests in this invocation. The orchestrator runs validation. Do not run full builds, package installation, or test suites.
- Do not commit, push, change branches, merge or deploy.
- Report changed files and tests written; do not claim that unexecuted tests passed.
"""
        prompt += prompt_context(state)
        writer = get_stream_writer()
        result = await copilot.run_agent(f"{profile.name}-developer", prompt, state["workspace"], guidance=profile.guidance,
                                         on_event=writer, run_id=state["run_id"], session_tag="implementation", model=state.get("copilot_model"))
        return {"agent_outputs": state.get("agent_outputs", []) + [result], "status": "developed"}

    async def implementation_review(state):
        decision=interrupt({"type":"implementation_review", "message":"Review or manually edit the generated files before starting build and tests.","diff_url":f"/api/workflows/{state['run_id']}/diff"})
        if decision.get('action')=='revise':
            return {"status":"implementation_revision_requested","review_feedback":decision['comment'],"human_revisions":state.get('human_revisions',0)+1}
        return {"status":"implementation_reviewed" if decision.get('approved') else "rejected"}

    async def tests(state):
        profile = stacks.get(state["stack"])
        writer = get_stream_writer()
        # Invocation-local counters: remediation and human revisions start at zero.
        total = completed = 0

        def progress(phase, command_index=None, command=None, event="progress", **details):
            writer({"stage": "tests", "event": event, "phase": phase,
                    "command_index": command_index, "total_commands": total,
                    "completed_commands": completed,
                    "percent": completed * 100 / total if total else 0,
                    "command": command, **details})

        progress("preparing", percent=None)
        result = {"summary": "Tests authored during implementation; validation is orchestrator-owned"}
        checks = []
        if settings.mock_mode:
            checks = [{"passed": True, "output": "Mock checks; no commands executed"}]
            progress("completed", mock=True, activity="Mock checks; no commands executed")
        else:
            env = {key: value for key, value in os.environ.items()
                   if not key.upper().startswith(("GITHUB_", "GH_TOKEN", "JIRA_", "FIGMA_", "SONAR_", "RAG_", "API_TOKEN", "DATABASE_URL", "CONFLUENCE_", "DYNATRACE_", "GIT_CONFIG_"))}
            env["CI"] = "true"
            commands = [list(command) for command in profile.checks(state["workspace"])]
            total = len(commands)
            progress("preparing")
            if not commands:
                checks = [{"passed": False, "exit_code": None, "output": "No check commands configured"}]
                progress("failed", passed=False, activity="No check commands configured")
            for index, command in enumerate(commands, 1):
                progress("running", index, command)
                try:
                    check = await run_command(
                        command, state["workspace"], settings.command_timeout_seconds, env,
                        on_output=lambda chunk, index=index, command=command:
                            progress("running", index, command, event="output", output=chunk),
                    )
                except asyncio.CancelledError:
                    progress("failed", index, command, passed=False, activity="Command cancelled")
                    raise
                except Exception:
                    progress("failed", index, command, passed=False, activity="Unable to execute command")
                    raise
                checks.append({**check, "command": command})
                completed += 1
                progress("completed" if check["passed"] else "failed", index, command,
                         passed=check["passed"], exit_code=check.get("exit_code"),
                         activity=None if check["passed"] else check.get("output", "")[-10000:])
                if not check["passed"]:
                    break
        passed = bool(checks) and all(check["passed"] for check in checks)
        # The build may have generated files; never silently allow extra edited files.
        scope_result = {}
        if passed and not settings.mock_mode:
            from app.change_scope import check_scope
            from app.security import changed_paths_since
            changed = await changed_paths_since(state["repository_workspace"], state["base_sha"])
            scope_result = check_scope(changed, state.get("max_changed_files", 10), state.get("allowed_paths", []))
        validation_digest = await workspace_digest(state["repository_workspace"], settings.mock_mode) if passed else None
        return {"validation_digest":validation_digest,"scope_result": scope_result, "test_result": {"status": "PASSED" if passed else "FAILED", "checks": checks, "agent": result},
                "status": "tested" if passed else "tests_failed"}

    def tests_route(state):
        if state["test_result"]["status"] == "PASSED":
            return "code_approval"
        return "failed" if state.get("remediation_attempts", 0) >= settings.max_remediation_attempts or any(c.get("exit_code") is None or "Command timed out" in c.get("output", "") for c in state["test_result"].get("checks", [])) else "remediate"

    def code_approval_route(state):
        return ("tests" if state.get("status") == "manual_revalidation_requested" else
                "develop" if state.get("status") == "code_revision_requested" else
                "publish" if state.get("status") == "code_approved" else "end")

    async def publish(state):
        """Only after a digest-bound human review; never creates a PR or merges."""
        branch = state["branch"]
        if state.get("validation_digest") and await workspace_digest(state["repository_workspace"],settings.mock_mode) != state["validation_digest"]:
            raise ValueError("Workspace changed since validation; refusing publication")
        sha = "mock-sha" if settings.mock_mode else await github.publish(
            state["repository_workspace"], branch, f"[AI-DLC] {state['jira_key']}: {state['story']}",
            allow_unchanged=False, expected_remote_sha=state.get("commit_sha"),
        )
        return {"commit_sha": sha, "status": "feature_branch_pushed", "pushed_branch": branch}

    async def quality(state):
        """Read-only verification against actual Actions and Sonar results for this SHA."""
        from app.quality_monitor import inspect_quality
        writer = get_stream_writer()
        result = await inspect_quality(github, sonar, settings, state, on_progress=writer)
        return {"ci_result": result["ci"], "sonar_result": result["sonar"],
                "codeql_result": {"status": "INCLUDED_IN_EXISTING_CI", "passed": None},
                "quality_result": result,
                "status": "quality_passed" if result["passed"] else "quality_failed"}

    def quality_route(state):
        result = state["quality_result"]
        if result.get("passed"):
            return "summary"
        # Don't make unrelated code edits for missing/unreachable CI evidence.
        return "quality_review" if state.get("review_before_validation") else (
            "remediate" if result.get("remediable") and
            state.get("remediation_attempts", 0) < settings.max_remediation_attempts else "failed")

    def quality_review(state):
        result = state["quality_result"]
        ignored = state.get("ignored_findings", [])
        ignored_ids = {item["id"] for item in ignored if item.get("commit_sha") == state["commit_sha"]}
        active = [item for item in result.get("findings", []) if item["id"] not in ignored_ids]
        fix_allowed = any(item["fixable"] for item in active) and result.get("remediable") and (
            state.get("remediation_attempts", 0) < settings.max_remediation_attempts)
        decision = interrupt({"type": "quality_review", "message": "Review the evidence for the pushed commit.",
                              "findings": active, "fix_allowed": bool(fix_allowed)})
        action = decision.get("action")
        ids = set(decision.get("finding_ids") or [])
        if action == "recheck_quality":
            return {"status": "quality_recheck_requested"}
        if action in {"fix_all", "fix_selected"} and fix_allowed:
            findings = [item for item in active if item["fixable"] and (action == "fix_all" or item["id"] in ids)]
            if findings:
                return {"status": "quality_fixes_requested", "selected_findings": findings}
        if action == "ignore_findings":
            acknowledged = [{**item, "commit_sha": state["commit_sha"],
                             "reviewer": decision.get("approver"), "review_note": decision.get("comment")}
                            for item in active if item["id"] in ids]
            return {"status": "quality_findings_ignored", "ignored_findings": ignored + acknowledged}
        return {"status": "quality_review_closed"}

    async def summary(state):
        """Produce a durable factual summary, including a branch-only delivery option."""
        if settings.mock_mode:
            files = ["src/example.ts"]
            commits = ["Mock implementation commit"]
        else:
            env = {key: value for key, value in os.environ.items()
                   if not key.upper().startswith(("GITHUB_", "GH_TOKEN", "JIRA_", "FIGMA_", "SONAR_", "RAG_", "API_TOKEN", "DATABASE_URL", "CONFLUENCE_", "DYNATRACE_", "GIT_CONFIG_"))}
            workspace = state["repository_workspace"]
            from app.review import git_bytes
            files_raw, history = await asyncio.gather(
                git_bytes(workspace, "diff", "--no-renames", "--name-only", "-z",
                          state["base_sha"], state["commit_sha"], "--"),
                run_command(["git", "log", "--format=%h %s", "--max-count=30",
                             f"{state['base_sha']}..{state['commit_sha']}"],
                            workspace, timeout=60, env=env, output_limit=10000))
            if not history["passed"]:
                raise ValueError("Unable to generate exact published change summary")
            files = [name for name in files_raw.decode("utf-8", errors="replace").split("\0") if name]
            commits = [line for line in history["output"].splitlines() if line]
        from app.delivery_summary import delivery_evidence
        return {"change_summary": {
            **delivery_evidence(state),
            "jira_key": state["jira_key"], "repository": state["repository"],
            "base_branch": state["repo_config"]["default_branch"],
            "feature_branch": state["branch"], "commit_sha": state["commit_sha"],
            "changed_files": files, "commit_messages": commits,
            "local_tests": state.get("test_result", {}),
            "ci": state.get("ci_result", {}), "sonarqube": state.get("sonar_result", {}),
            "remediation_attempts": state.get("remediation_attempts", 0),
        }, "status": "ready_for_final_decision"}

    async def final_decision(state):
        decision = interrupt({
            "type": "completion_decision",
            "message": "Your approved feature branch was pushed and CI passed. Create an optional pull request into a selected branch (e.g. release/12345), or finish without a PR. Nothing will be merged automatically.",
            "repository": state["repository"], "feature_branch": state["branch"],
            "commit_sha": state["commit_sha"], "change_summary": state["change_summary"],
        })
        if not decision.get("approved"):
            return {"status": "rejected", "approval": decision}
        action = decision.get("action")
        if action not in ("create_pr", "skip_pr"):
            raise ValueError("Final decision requires action 'create_pr' or 'skip_pr'")
        target = (decision.get("target_branch") or "").strip()
        if action == "create_pr":
            github.validate_branch_name(target)
            if target == state["branch"]:
                raise ValueError("Pull request destination cannot be the feature branch")
        return {"status": "final_decision_recorded", "approval": decision,
                "completion_choice": action, "pr_target_branch": target if action == "create_pr" else None}

    async def finish(state):
        if not settings.mock_mode and await github.branch_sha(state["repository"], state["branch"]) != state["commit_sha"]:
            raise ValueError("Remote feature branch changed after quality gate; do not create a PR from an unverified SHA")
        choice = state["completion_choice"]
        if choice == "skip_pr":
            return {"status": "completed_without_pr", "pr_created": False, "pr_url": None,
                    "completion_summary": {**state["change_summary"], "pr_created": False, "pr_target_branch": None}}
        base = state["pr_target_branch"]
        # Validate the destination exists; GitHub will still enforce branch protections and PR policy.
        await github.branch_sha(state["repository"], base)
        report = state["change_summary"]
        body = (f"AI-DLC generated changes for {state['jira_key']}. Human reviewed code before push.\n\n"
                f"Source: `{state['branch']}` ({state['commit_sha']})\n"
                f"Destination: `{base}`\n\n"
                f"Changed files: {len(report['changed_files'])}\n"
                f"CI status: {report['ci'].get('status')}\n"
                f"SonarQube: {report['sonarqube'].get('status')}\n\n"
                "This PR has not been merged or deployed. Review manually.")
        pr = await github.create_pr(state["repository"],
                                    f"[AI-DLC] {state['jira_key']}: {state['story']}",
                                    state["branch"], base, body)
        return {"status": "completed_with_pr", "pr_created": True, "pr_number": pr["number"],
                "pr_url": pr["html_url"],
                "completion_summary": {**report, "pr_created": True, "pr_target_branch": base,
                                       "pr_url": pr["html_url"]}}

    async def remediate(state):
        profile = stacks.get(state["stack"])
        attempt = state.get("remediation_attempts", 0) + 1
        prompt = f"""
The AI-DLC quality gate failed.

SonarQube:
{state.get('sonar_result')}

GitHub CI checks and failures:
{state.get('ci_result')}

CodeQL (if configured through existing CI):
{state.get('codeql_result')}

Tests:
{state.get('test_result')}

Remediation attempt: {attempt}

Inspect the repository and current changes. Fix genuine findings caused by this story.
Do not run full builds or tests; the orchestrator validates after fixing. Do not commit, push, change branches, merge or deploy.
"""
        if state.get("selected_findings"):
            selected = state["selected_findings"]
            prompt = ("Fix only these selected findings and only where the evidence supports a code change. "
                      "Do not run builds, commit or push. Selected evidence: " + str(selected))
        writer = get_stream_writer()
        result = await copilot.run_agent(f"{profile.name}-remediation", prompt + prompt_context(state), state["workspace"], guidance=profile.guidance,
                                         on_event=writer, run_id=state["run_id"], session_tag="implementation", model=state.get("copilot_model"))
        return {
            "remediation_attempts": attempt,
            "selected_findings": [],
            "agent_outputs": state.get("agent_outputs", []) + [result],
            "status": "remediated"
        }

    def failed(state):
        reason = (state.get("quality_result") or {}).get("status")
        message = (f"Quality verification ended: {reason}; CI={(state.get('ci_result') or {}).get('status')}, "
                   f"Sonar={(state.get('sonar_result') or {}).get('status')}. See detailed checks; no PR was created."
                   if reason else "Local tests failed after remediation attempts; inspect build log")
        return {"status": "failed", "errors": state.get("errors", []) + [message]}

    async def tracked(name, fn, state):
        writer = get_stream_writer()
        started = time.monotonic()
        writer({"stage": name, "event": "started"})
        result = fn(state)
        if inspect.isawaitable(result):
            result = await result
        duration = round((time.monotonic() - started) * 1000)
        writer({"stage": name, "event": "completed", "status": result.get("status"), "duration_ms": duration})
        return result

    def make_tracked(name, fn):
        async def node(state):
            return await tracked(name, fn, state)
        return node

    builder = StateGraph(AIDLCState)
    for name, fn in [
        ("load_story", load_story), ("architecture", architecture),
        ("human_approval", human_approval), ("code_approval", code_approval), ("plan", plan),
        ("develop", develop), ("implementation_review",implementation_review), ("tests", tests), ("publish", publish),
        ("quality", quality), ("quality_review", quality_review), ("remediate", remediate), ("summary", summary),
        ("final_decision", final_decision), ("finish", finish), ("failed", failed)
    ]:
        builder.add_node(name, make_tracked(name, fn))

    builder.add_edge(START, "load_story")
    builder.add_conditional_edges("load_story", lambda state:
        "human_approval" if state.get("status") == "context_unchanged" else "architecture",
        {"human_approval": "human_approval", "architecture": "architecture"})
    builder.add_edge("architecture", "human_approval")
    builder.add_conditional_edges("human_approval", lambda state: ("refresh" if state["status"] == "context_refresh_requested" else
                                  "architecture" if state["status"] == "architecture_revision_requested" else
                                  "plan" if state["status"] == "approved" else "end"),
                                  {"refresh": "load_story", "architecture": "architecture", "plan": "plan", "end": END})
    builder.add_edge("plan", "develop")
    builder.add_conditional_edges("develop",lambda s:"review" if s.get("review_before_validation") else "tests",{"review":"implementation_review","tests":"tests"})
    builder.add_conditional_edges("implementation_review",lambda s:"develop" if s["status"]=="implementation_revision_requested" else "tests" if s["status"]=="implementation_reviewed" else "end",{"develop":"develop","tests":"tests","end":END})
    builder.add_conditional_edges("tests", tests_route, {"code_approval": "code_approval", "remediate": "remediate", "failed": "failed"})
    builder.add_conditional_edges("code_approval", code_approval_route, {"publish": "publish", "develop": "develop", "tests":"tests", "end": END})
    builder.add_edge("publish", "quality")
    builder.add_conditional_edges("quality", quality_route, {
        "summary": "summary",
        "quality_review": "quality_review",
        "remediate": "remediate",
        "failed": "failed"
    })
    builder.add_conditional_edges("quality_review", lambda state: state["status"], {
        "quality_recheck_requested": "quality", "quality_fixes_requested": "remediate",
        "quality_findings_ignored": "quality_review", "quality_review_closed": "failed"})
    builder.add_edge("remediate", "tests")
    builder.add_edge("summary", "final_decision")
    builder.add_conditional_edges("final_decision", lambda state: "finish" if state.get("status") == "final_decision_recorded" else "end",
                                  {"finish": "finish", "end": END})
    builder.add_edge("finish", END)
    builder.add_edge("failed", END)

    return builder.compile(checkpointer=checkpointer or InMemorySaver())
