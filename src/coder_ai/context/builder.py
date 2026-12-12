"""Build the messages sent to the model, keeping the most important context within the budget."""

from collections.abc import Sequence

from coder_ai.context.index import ProjectIndex
from coder_ai.context.limits import (
    CHARS_PER_TOKEN,
    DEFAULT_RESPONSE_TOKENS,
    MESSAGE_OVERHEAD_TOKENS,
    ContextOverflow,
    ContextWindow,
    estimate_tokens,
)
from coder_ai.context.memory import USER, Session, Turn
from coder_ai.context.schema import SOURCE, BuiltContext, Excerpt, ProjectProfile
from coder_ai.untrusted import (
    UNTRUSTED_DATA_RULES,
    WRAPPER_TEXT,
    data_message,
    fence,
    neutralize,
    new_boundary,
)

CHAT_SYSTEM_PROMPT = (
    "You are CODER AI, a local coding assistant running through Ollama. CODER AI gathers "
    "project context read-only from the user's project folder and sends it as a separate data "
    "message before the user's request. In this conversation you "
    "cannot open files or run commands: rely on the context given, and say plainly when "
    "something you would need is not shown. Never invent files, functions or dependencies. "
    "Facts marked 'inferred' are guesses from file names and counts, not confirmed."
)
MAX_TREE_PATHS = 40
MIN_TRUNCATED_TOKENS = 60
MIN_EXCERPT_TOKENS = 120
TRUNCATION_MARK = "\n[... truncated to fit the context window]"


def _fit(text: str, max_tokens: int) -> tuple[str | None, bool]:
    """Return text cut to max_tokens (and whether it was cut), or None if too little room."""
    if estimate_tokens(text) <= max_tokens:
        return text, False
    if max_tokens < MIN_TRUNCATED_TOKENS:
        return None, True
    cut = max_tokens * CHARS_PER_TOKEN - len(TRUNCATION_MARK)
    return text[:cut].rstrip() + TRUNCATION_MARK, True


def format_memory(session: Session) -> str:
    """Return the session's task, notes, files and tool results as prompt text."""
    lines = []
    if session.task:
        lines.append(f"Active task ({session.task_source}): {session.task}")
    for kind, title in (("requirements", "Requirements the user approved"),
                        ("decisions", "Decisions made"), ("open_items", "Open items and questions")):
        notes = getattr(session, kind)
        if notes:
            lines.append(f"{title}:")
            lines.extend(f"- {note}" for note in notes)
    if session.files:
        lines.append("Files involved so far: " + ", ".join(session.files[:12]))
    return "\n".join(lines)


def format_tool_results(session: Session) -> str:
    """Return recent tool results as prompt text."""
    return "\n".join(f"- {item.get('tool')} ({item.get('status')}): {item.get('summary')}"
                     for item in session.tool_results[-8:])


def _facts(label: str, facts: Sequence, limit: int = 10) -> str | None:
    """Return one line listing facts with their basis."""
    if not facts:
        return None
    shown = "; ".join(fact.describe() for fact in facts[:limit])
    more = f" (+{len(facts) - limit} more)" if len(facts) > limit else ""
    return f"{label}: {shown}{more}"


def format_overview(profile: ProjectProfile | None, index: ProjectIndex | None) -> str:
    """Return the project profile and a short file list as prompt text."""
    if profile is None or index is None:
        return ""
    lines = [f"Project folder name: {profile.name}"]
    for line in (
        _facts("Project type", profile.types),
        _facts("Frameworks", profile.frameworks),
        _facts("Declared dependencies", profile.dependencies, 25),
        _facts("Entry points", profile.entry_points),
    ):
        if line:
            lines.append(line)
    if profile.languages:
        lines.append("Languages by file count: " +
                     ", ".join(f"{name} {count}" for name, count in profile.languages))
    if profile.description:
        lines.append(f"Description: {profile.description.describe()}")
    for label, values in (("Source folders (inferred)", profile.source_dirs),
                          ("Test folders (inferred)", profile.test_dirs),
                          ("Manifests", profile.manifests), ("Docs", profile.docs),
                          ("Config files", profile.config_files)):
        if values:
            lines.append(f"{label}: {', '.join(values)}")
    if profile.git and profile.git.get("repository"):
        lines.append(f"Git: branch {profile.git.get('branch') or 'unknown'}, "
                     f"{profile.git.get('changed_files', 0)} changed file(s) at the last scan")
    elif profile.git is not None:
        lines.append("Git: not a git repository")
    scope = "complete" if index.complete else "partial (" + ", ".join(index.limits_hit) + ")"
    lines.append(f"Index: {len(index.entries)} files, {scope}; secrets, dependencies and "
                 "ignored files are excluded")
    if profile.unknown:
        lines.append("Unknown: " + "; ".join(profile.unknown))
    sources = sorted(path for path, entry in index.entries.items() if entry.category == SOURCE)
    if sources:
        shown = sources[:MAX_TREE_PATHS]
        more = f" (+{len(sources) - len(shown)} more)" if len(sources) > len(shown) else ""
        lines.append("Source files: " + ", ".join(shown) + more)
    return "\n".join(lines)


def format_excerpt(excerpt: Excerpt) -> str:
    """Return one excerpt as a fenced block that the file's own text cannot close."""
    return f"### {excerpt.heading()}\n{fence(excerpt.text)}"


def build_context(
    request: str,
    window: ContextWindow,
    *,
    base_system: str = CHAT_SYSTEM_PROMPT,
    memory_text: str = "",
    turns: Sequence[Turn] = (),
    overview: str = "",
    excerpts: Sequence[Excerpt] = (),
    tool_results: str = "",
    response_tokens: int = DEFAULT_RESPONSE_TOKENS,
    reserved_tokens: int = 0,
) -> BuiltContext:
    """Return the messages for one request, adding context in priority order until full.

    Priority: the request itself, then the task and notes, recent conversation, the
    project overview, relevant file excerpts and finally earlier tool results. The
    request is never dropped: if it cannot fit, ContextOverflow is raised.

    The system message holds only base_system and the untrusted-data rules. Everything
    gathered (notes, overview, excerpts, tool results) is untrusted data: it goes into one
    separate data message just before the request, between per-request boundary markers
    (coder_ai/untrusted.py). Earlier model replies are neutralized too. An empty base_system
    (the tool path, which has its own system prompt) gives an empty system text.
    """
    system_text = f"{base_system}\n\n{UNTRUSTED_DATA_RULES}" if base_system else ""
    boundary = new_boundary()
    response = min(response_tokens, window.tokens // 4)
    budget = window.tokens - response - reserved_tokens
    fixed = (estimate_tokens(system_text) + MESSAGE_OVERHEAD_TOKENS
             + estimate_tokens(WRAPPER_TEXT) + MESSAGE_OVERHEAD_TOKENS)
    request_cost = estimate_tokens(request) + MESSAGE_OVERHEAD_TOKENS
    if fixed + request_cost > budget:
        raise ContextOverflow(request_cost, max(0, budget - fixed))
    left = budget - fixed - request_cost
    sections: list[str] = []
    included: list[str] = []
    omitted: list[str] = []

    def add_section(title: str, text: str, share: float, label: str) -> None:
        """Add a titled section using at most share of what is left."""
        nonlocal left
        if not text:
            return
        heading = f"## {title}\n"
        fitted, cut = _fit(text, int(left * share) - estimate_tokens(heading))
        if fitted is None:
            omitted.append(label)
            return
        sections.append(heading + fitted)
        left -= estimate_tokens(heading + fitted) + 1
        included.append(label + (" (shortened)" if cut else ""))
        if cut:
            omitted.append(f"part of the {label}")

    add_section("Conversation memory", memory_text, 0.25, "task and notes")

    history: list[dict[str, str]] = []
    turn_room = int(left * 0.5)
    kept = 0
    for turn in reversed(turns):
        content = turn.content if turn.role == USER else neutralize(turn.content)
        cost = estimate_tokens(content) + MESSAGE_OVERHEAD_TOKENS
        if cost > turn_room:
            if not history:
                fitted, _ = _fit(content, turn_room - MESSAGE_OVERHEAD_TOKENS)
                if fitted is not None:
                    history.insert(0, {"role": turn.role, "content": fitted})
                    turn_room -= estimate_tokens(fitted) + MESSAGE_OVERHEAD_TOKENS
                    kept += 1
            break
        history.insert(0, {"role": turn.role, "content": content})
        turn_room -= cost
        kept += 1
    if kept:
        left -= sum(estimate_tokens(item["content"]) + MESSAGE_OVERHEAD_TOKENS for item in history)
        included.append(f"{kept} earlier message(s)")
    if len(turns) > kept:
        omitted.append(f"{len(turns) - kept} older message(s)")

    add_section("Project overview", overview, 0.45, "project overview")

    files: list[str] = []
    blocks: list[str] = []
    excerpt_heading = "## Relevant project files (current contents, secrets redacted)\n"
    excerpt_room = left - estimate_tokens(excerpt_heading) - 1 \
        - (min(150, left // 5) if tool_results else 0)
    for excerpt in excerpts:
        block = format_excerpt(excerpt)
        cost = estimate_tokens(block) + 1
        if cost > excerpt_room:
            if excerpt_room < MIN_EXCERPT_TOKENS:
                omitted.append(f"file {excerpt.path}")
                continue
            block, _ = _fit(block, excerpt_room - 4)
            block = (block or "") + "\n```"
            cost = estimate_tokens(block) + 1
            omitted.append(f"part of {excerpt.path}")
        blocks.append(block)
        files.append(excerpt.path)
        excerpt_room -= cost
    if blocks:
        left = excerpt_room + (min(150, left // 5) if tool_results else 0)
    tail = len(sections)

    def compose() -> tuple[str, int]:
        """Return the data message and the estimated total for the current pieces."""
        parts = sections[:tail] + ([excerpt_heading + "\n\n".join(blocks)] if blocks else []) \
            + sections[tail:]
        text = data_message(parts, boundary)
        total = (estimate_tokens(system_text) + MESSAGE_OVERHEAD_TOKENS + request_cost
                 + (estimate_tokens(text) + MESSAGE_OVERHEAD_TOKENS if text else 0)
                 + sum(estimate_tokens(item["content"]) + MESSAGE_OVERHEAD_TOKENS for item in history))
        return text, total

    add_section("Earlier tool results", tool_results, 1.0, "tool results")
    context_text, used = compose()
    # Estimates of the parts can round differently from the whole: never exceed the budget.
    while used > budget and blocks:
        blocks.pop()
        omitted.append(f"file {files.pop()}")
        context_text, used = compose()
    while used > budget and len(sections) > tail:
        sections.pop()
        omitted.append("tool results")
        included[:] = [item for item in included if not item.startswith("tool results")]
        context_text, used = compose()
    if files:
        included.append("files: " + ", ".join(files))
    messages = [{"role": "system", "content": system_text}, *history,
                *([{"role": "user", "content": context_text}] if context_text else []),
                {"role": "user", "content": request}]
    used += reserved_tokens
    return BuiltContext(messages=messages, system_text=system_text, context_text=context_text,
                        history=history,
                        estimated_tokens=used, budget_tokens=budget + reserved_tokens,
                        window_tokens=window.tokens, window_source=window.source,
                        included=included, omitted=omitted, files=files)
