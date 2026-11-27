"""Plain-text views of project context and sessions for the CLI and terminal UI."""

from pathlib import Path
from typing import Any

from coder_ai.context.index import ScanChanges
from coder_ai.context.manager import ContextManager
from coder_ai.context.schema import Fact, Match


def _facts(facts: list[dict[str, Any]] | list[Fact], limit: int = 8) -> str:
    """Return facts as 'value (basis: source)' items."""
    items = [fact if isinstance(fact, Fact) else Fact(**fact) for fact in facts]
    text = "; ".join(item.describe() for item in items[:limit])
    return text + (f" (+{len(items) - limit} more)" if len(items) > limit else "")


def format_project(manager: ContextManager) -> str:
    """Return the project context summary."""
    info = manager.project_info()
    if not info["available"]:
        return f"Project context is off: {info['unavailable_reason']}"
    lines = [f"Project:      {manager.workspace.root.name}", f"Folder:       {info['root']}"]
    profile = info.get("profile") or {}
    if "files_indexed" not in info:
        lines.append("Index:        not scanned yet")
        return "\n".join(lines)
    scope = "complete" if info["complete"] else "partial: " + ", ".join(info["limits_hit"])
    lines.append(f"Index:        {info['files_indexed']} files, {scope}; {info['freshness']} "
                 f"(scanned {info['scanned_at']})")
    for label, key in (("Type", "types"), ("Frameworks", "frameworks"),
                       ("Entry points", "entry_points")):
        if profile.get(key):
            lines.append(f"{label + ':':<14}{_facts(profile[key])}")
    if profile.get("languages"):
        lines.append("Languages:    " + ", ".join(f"{name} ({count})" for name, count in profile["languages"]))
    if profile.get("dependencies"):
        names = [item["value"] for item in profile["dependencies"]]
        lines.append(f"Dependencies: {', '.join(names[:20])}" + (" ..." if len(names) > 20 else ""))
    if profile.get("description"):
        lines.append(f"Description:  {Fact(**profile['description']).describe()}")
    for label, key in (("Source", "source_dirs"), ("Tests", "test_dirs"), ("Manifests", "manifests"),
                       ("Docs", "docs"), ("Config", "config_files")):
        if profile.get(key):
            lines.append(f"{label + ':':<14}{', '.join(profile[key])}")
    git = profile.get("git")
    if git and git.get("repository"):
        lines.append(f"Git:          branch {git.get('branch') or 'unknown'}, "
                     f"{git.get('changed_files', 0)} changed file(s)")
    elif git is not None:
        lines.append("Git:          not a git repository")
    if info.get("skipped"):
        lines.append("Skipped:      " + ", ".join(f"{count} {reason}" for reason, count in
                                                  sorted(info["skipped"].items())))
    for item in profile.get("unknown", []):
        lines.append(f"Unknown:      {item}")
    for problem in info.get("store_problems", []):
        lines.append(f"Note:         {problem}")
    lines.append(f"Stored in:    {info['stored_at']}")
    return "\n".join(lines)


def format_changes(changes: ScanChanges | None) -> str:
    """Return what a refresh changed."""
    if changes is None:
        return "No project folder is in use."
    lines = [f"Refreshed: {changes.summary()}."]
    for label, items in (("Added", changes.added), ("Modified", changes.modified),
                         ("Deleted", changes.deleted)):
        if items:
            shown = ", ".join(items[:10]) + (f" (+{len(items) - 10} more)" if len(items) > 10 else "")
            lines.append(f"  {label}: {shown}")
    for old, new in changes.renamed[:10]:
        lines.append(f"  Renamed: {old} -> {new}")
    return "\n".join(lines)


def format_session(manager: ContextManager) -> str:
    """Return the current session summary."""
    info = manager.session_info()
    lines = [f"Session:   {info['id']} (started {info['created_at']})"]
    trimmed = f", {info['older_messages_trimmed']} older trimmed" if info["older_messages_trimmed"] else ""
    lines.append(f"Messages:  {info['messages']}{trimmed}")
    if info["saved"] and "path" in info and Path(info["path"]).is_file():
        lines.append(f"Saved to:  {info['path']}")
    elif info["saved"] and "path" in info:
        lines.append("Saved to:  nothing yet; it is saved after the first message")
    elif info.get("save_error"):
        lines.append(f"Not saved: {info['save_error']} (kept in memory for this run only)")
    else:
        lines.append("Not saved: no project folder, so this conversation lasts only until you quit")
    lines.append(f"Task:      {info['task']} ({info['task_source']})" if info["task"] else "Task:      none")
    for label, key in (("Requirements", "requirements"), ("Decisions", "decisions"),
                       ("Open items", "open_items")):
        for number, note in enumerate(info[key], 1):
            lines.append(f"{label if number == 1 else '':<12}{number}. {note}")
    if info["files"]:
        lines.append("Files:     " + ", ".join(info["files"][:12]))
    if info["tool_results"]:
        lines.append(f"Tool results recorded: {info['tool_results']}")
    return "\n".join(lines)


def format_matches(matches: list[Match]) -> str:
    """Return retrieval results with their reasons."""
    if not matches:
        return "No indexed file matched. Try naming a file, function or folder."
    return "\n".join(f"{match.score:6.1f}  {match.path}  ({'; '.join(match.reasons[:3])})"
                     for match in matches)
