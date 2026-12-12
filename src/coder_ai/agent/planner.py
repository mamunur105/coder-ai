"""Ask the local model for a plan, using the project context and conversation memory."""

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from coder_ai.agent.decomposer import (
    PLAN_JSON_SCHEMA,
    ModelOutputError,
    ModelPlan,
    build_tasks,
    clean_text,
    parse_model_plan,
)
from coder_ai.agent.progress import record
from coder_ai.agent.schema import (
    PLAN_DRAFT,
    SOURCE_MODEL,
    SOURCE_PROJECT,
    SOURCE_UNKNOWN,
    SOURCE_USER,
    Analysis,
    Item,
    Plan,
    Question,
    now,
)
from coder_ai.context.limits import ContextOverflow
from coder_ai.context.manager import ContextManager
from coder_ai.context.memory import new_session_id
from coder_ai.context.schema import BuiltContext
from coder_ai.providers.base import GenerationOptions, ProviderError
from coder_ai.providers.registry import as_provider
from coder_ai.untrusted import neutralize

PLAN_SYSTEM_PROMPT = (
    "You are the planning component of CODER AI, a local coding assistant. Write a development "
    "plan only. You cannot open files, run commands or change anything, and nothing you write "
    "is executed. Use only the project context in the data message; never claim you "
    "inspected a file, and "
    "never invent files, functions or dependencies. Reply with one JSON object and nothing else.\n"
    "Fields: summary (one sentence); goal; expected_outcome; scope (what is in and out); "
    "requirements (what the user asked for); constraints (limits to respect); assumptions "
    "(anything you assume but were not told); risks; questions (only information without which "
    "the plan would be wrong; blocking=true only then, at most 3); verification_strategy (how the "
    "whole result is checked); tasks.\n"
    "Tasks: 2 to 8 small tasks, each with one objective, ids T1, T2, ... in a sensible order. "
    "depends_on lists ids that must be finished first. files lists relative paths shown in the "
    "context, or new files to create. acceptance_criteria are measurable checks. verification "
    "says how to check the task (for example which test to run). priority is high, medium or "
    "low; complexity is small, medium or large. Keep every text short."
)
PLAN_TEMPERATURE = 0
PLAN_OUTPUT_TOKENS = 1536
RETRY_NOTE_TOKENS = 120
MAX_ATTEMPTS = 2


class PlanningError(Exception):
    """Planning failed; the message says why, and the request is kept."""


class PlanningCancelled(PlanningError):
    """Planning was cancelled by the user."""


@dataclass(frozen=True)
class PlannerReply:
    """A parsed proposal and how it was obtained."""

    proposal: ModelPlan
    built: BuiltContext
    attempts: int
    rejected: tuple[str, ...] = ()


def output_tokens(window_tokens: int) -> int:
    """Return how many tokens a plan reply may use: at most half the window."""
    return min(PLAN_OUTPUT_TOKENS, window_tokens // 2)


def _check_cancel(cancel: threading.Event | None) -> None:
    """Raise PlanningCancelled if cancel is set."""
    if cancel is not None and cancel.is_set():
        raise PlanningCancelled("Planning was cancelled. Your request is kept; use retry to plan again.")


def ask_model(context: ContextManager, provider: Any, model: str, message: str, *,
              check: Callable[[ModelPlan], Sequence[str]] | None = None,
              cancel: threading.Event | None = None) -> PlannerReply:
    """Send one planning request (and at most one corrected retry) and return the proposal.

    The reply must be JSON matching PLAN_JSON_SCHEMA and pass check(); otherwise the
    problems are sent back once. Raises PlanningError, PlanningCancelled or ContextOverflow.
    """
    _check_cancel(cancel)
    provider = as_provider(provider)
    window = context.window(provider, model)
    out = output_tokens(window.tokens)
    base_response = min(context.settings.response_tokens, window.tokens // 4)
    built = context.prepare(message, provider, model, base_system=PLAN_SYSTEM_PROMPT,
                            reserved_tokens=max(0, out - base_response) + RETRY_NOTE_TOKENS)
    options = GenerationOptions(temperature=PLAN_TEMPERATURE, max_output_tokens=out)
    messages = built.messages
    rejected: list[str] = []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        _check_cancel(cancel)
        try:
            reply = provider.chat(messages, options=options, model=model, output_schema=PLAN_JSON_SCHEMA)
        except ProviderError as error:
            raise PlanningError(f"Could not get a plan from {provider.info.name}: {error}") from error
        _check_cancel(cancel)
        try:
            if not reply.content:
                raise ModelOutputError("the reply had no text")
            proposal = parse_model_plan(reply.content)
            problems = list(check(proposal)) if check is not None else []
            if problems:
                raise ModelOutputError("; ".join(problems))
            return PlannerReply(proposal, built, attempt, tuple(rejected))
        except ModelOutputError as error:
            rejected.append(str(error))
        # The reason may quote the model's own output, so it never enters the system message
        # (Phase 4.2); it follows the request as a note from CODER AI.
        note = (f"Your previous reply was rejected: "
                f"{neutralize(clean_text(rejected[-1], 300))}. Reply again to the request above "
                "with valid JSON, at most 5 tasks and shorter text.")
        messages = [*built.messages, {"role": "user", "content": note}]
    raise PlanningError(f"The model did not return a usable plan after {MAX_ATTEMPTS} attempts "
                        f"({rejected[-1]}). Your request is kept; retry, or rephrase it.")


def project_facts(context: ContextManager) -> tuple[Item, ...]:
    """Return confirmed and inferred project facts from the index, never from the model."""
    index = context.index
    if not context.available:
        return (Item(f"No project folder: {context.unavailable_reason}", SOURCE_UNKNOWN),)
    if index is None or index.profile is None:
        return (Item("Project type: not scanned yet", SOURCE_UNKNOWN),)
    profile = index.profile
    facts = [Item(f"Project type: {fact.describe()}", SOURCE_PROJECT) for fact in profile.types[:3]]
    facts += [Item(f"Framework: {fact.describe()}", SOURCE_PROJECT) for fact in profile.frameworks[:6]]
    if profile.languages:
        facts.append(Item("Languages by file count: " + ", ".join(
            f"{name} {count}" for name, count in profile.languages[:5]), SOURCE_PROJECT))
    if not index.complete:
        facts.append(Item("The project index is partial: " + ", ".join(index.limits_hit), SOURCE_PROJECT))
    facts += [Item(f"Unknown: {item}", SOURCE_UNKNOWN) for item in profile.unknown[:3]]
    return tuple(facts) or (Item("Project type: unknown", SOURCE_UNKNOWN),)


def request_message(request: str, requirements: Sequence[Item] = (),
                    questions: Sequence[Question] = ()) -> str:
    """Return the user message for planning a request, with your requirements and answers."""
    lines = [f"Development request:\n{request}"]
    mine = [item.text for item in requirements if item.source == SOURCE_USER]
    if mine:
        lines.append("Requirements from the user (keep all of them):\n" + "\n".join(f"- {text}" for text in mine))
    answered = [question for question in questions if question.answer is not None]
    if answered:
        lines.append("Answers from the user:\n" + "\n".join(
            f"- Q: {question.text}\n  A: {question.answer}" for question in answered))
    return "\n\n".join(lines)


def items(texts: Sequence[str], source: str) -> tuple[Item, ...]:
    """Return texts as items from one source."""
    return tuple(Item(text, source) for text in texts)


def merge_items(kept: Sequence[Item], texts: Sequence[str], source: str = SOURCE_MODEL) -> tuple[Item, ...]:
    """Return kept items followed by new ones whose text is not already present."""
    seen = {item.text.lower() for item in kept}
    return tuple(kept) + tuple(Item(text, source) for text in texts if text.lower() not in seen)


def analysis_from(proposal: ModelPlan, facts: tuple[Item, ...]) -> Analysis:
    """Return the analysis part of a plan."""
    return Analysis(goal=proposal.goal, expected_outcome=proposal.expected_outcome,
                    scope=proposal.scope, project_facts=facts, risks=proposal.risks,
                    verification_strategy=proposal.verification_strategy)


def questions_from(proposal: ModelPlan, kept: Sequence[Question] = ()) -> tuple[Question, ...]:
    """Return kept questions plus the model's new ones, numbered after them."""
    known = {question.text.lower() for question in kept}
    number = max((question.number for question in kept), default=0)
    result = list(kept)
    for question in proposal.questions:
        if question.text.lower() not in known:
            number += 1
            result.append(Question(number, question.text, question.reason, question.blocking))
    return tuple(result)


def new_plan(project_id: str, request: str, model: str, requirements: Sequence[Item] = ()) -> Plan:
    """Return an empty draft that keeps the request while the model is planning."""
    stamp = now()
    plan = Plan(id=new_session_id(), project_id=project_id, request=clean_text(request, 4000),
                status=PLAN_DRAFT, summary="(planning not finished)", created_at=stamp,
                updated_at=stamp, model=model, requirements=tuple(requirements))
    return record(plan, "created", "Request received")


def apply_proposal(plan: Plan, reply: PlannerReply, context: ContextManager) -> tuple[Plan, list[str]]:
    """Return the draft filled in with the model's proposal, and notes about what was dropped."""
    proposal = reply.proposal
    tasks, notes = build_tasks(proposal, plan.id, context.workspace, context.index, plan.revision)
    kept_requirements = [item for item in plan.requirements if item.source == SOURCE_USER]
    plan = replace(
        plan, summary=proposal.summary, analysis=analysis_from(proposal, project_facts(context)),
        requirements=merge_items(kept_requirements, proposal.requirements),
        constraints=merge_items([item for item in plan.constraints if item.source == SOURCE_USER],
                                proposal.constraints),
        assumptions=items(proposal.assumptions, SOURCE_MODEL),
        questions=questions_from(proposal, [q for q in plan.questions if not q.open]),
        tasks=tasks, planning_error=None, stale=None)
    notes = list(proposal.notes) + notes
    attempts = f" after {reply.attempts} attempts" if reply.attempts > 1 else ""
    return record(plan, "planned", f"{len(tasks)} task(s) proposed by {plan.model}{attempts}"), notes


def failed(plan: Plan, error: Exception) -> Plan:
    """Return the draft with the planning failure recorded; the request is kept."""
    message = str(error)
    if isinstance(error, ContextOverflow):
        message = "the request is too large for the model's context window: " + message
    return record(replace(plan, planning_error=message), "failed", message)
