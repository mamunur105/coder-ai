"""Coordinate planning, validation, approval, task states and storage. Nothing is executed."""

import threading
from dataclasses import replace
from typing import Any

from coder_ai.agent.decomposer import ModelOutputError, ModelPlan, build_tasks, clean_text
from coder_ai.agent.dependencies import DependencyGraph
from coder_ai.agent.persistence import PlanStore
from coder_ai.agent.planner import (
    PlanningError,
    apply_proposal,
    ask_model,
    failed,
    new_plan,
    request_message,
)
from coder_ai.agent.progress import (
    PlanError,
    Progress,
    finish_if_done,
    next_task,
    progress,
    record,
    transition,
    update_readiness,
)
from coder_ai.agent.replanner import PlanChanges, replan_message, replan_problems, revise
from coder_ai.agent.schema import (
    BLOCKED,
    CANCELLED,
    COMPLETED,
    FAILED,
    IN_PROGRESS,
    PENDING,
    PLAN_APPROVED,
    PLAN_CANCELLED,
    PLAN_COMPLETED,
    PLAN_DRAFT,
    PLAN_REJECTED,
    PRIORITIES,
    READY,
    SOURCE_USER,
    Item,
    Plan,
    Task,
)
from coder_ai.agent.validator import ValidationReport, validate_plan
from coder_ai.context.limits import ContextOverflow
from coder_ai.context.manager import ContextManager

MAX_NOTE_CHARS = 500
# Task actions you can take, and the status each one sets.
TASK_ACTIONS = {
    "start": IN_PROGRESS,
    "done": COMPLETED,
    "fail": FAILED,
    "block": BLOCKED,
    "unblock": PENDING,
    "pause": READY,
    "reopen": READY,
    "cancel": CANCELLED,
}


def new_plan_problems(proposal: ModelPlan) -> list[str]:
    """Return dependency problems in a proposal for a new plan."""
    try:
        tasks, _ = build_tasks(proposal, "check", None, None)
    except ModelOutputError as error:
        return [str(error)]
    graph = DependencyGraph(tasks)
    problems = [f"{task} depends on {dep}, which does not exist" for task, dep in graph.missing()]
    problems += [f"{task} depends on itself" for task in graph.self_dependencies()]
    cycle = graph.find_cycle()
    if cycle:
        problems.append("circular dependency: " + " -> ".join(cycle))
    return problems


class PlanOrchestrator:
    """The active plan for one project, and every change you make to it."""

    def __init__(self, context: ContextManager, store: PlanStore | None = None) -> None:
        """Use the project's context manager and its private storage."""
        self.context = context
        self.store = store or PlanStore(context.store)
        self.plan: Plan | None = None
        self.save_error: str | None = None
        self.notes: list[str] = []
        self.last_changes: PlanChanges | None = None
        self._lock = threading.RLock()

    @property
    def project_id(self) -> str:
        """Return the project ID plans are stored under."""
        return self.context.project_id or "no-project"

    @property
    def persisted(self) -> bool:
        """Return True if plans are being saved to disk."""
        return self.context.available and self.save_error is None

    def load(self) -> Plan | None:
        """Load the project's active plan, if one is saved."""
        if self.context.available:
            with self._lock:
                from coder_ai.agent.regression import heal_stale_verifications
                from coder_ai.agent.runner import heal_interrupted_executions
                from coder_ai.agent.verification import heal_interrupted_verifications

                plan = self.store.active(self.project_id)
                if plan is not None:
                    healed = heal_stale_verifications(
                        heal_interrupted_verifications(heal_interrupted_executions(plan)))
                    plan = self._save(healed) if healed is not plan else healed
                self.plan = plan
        return self.plan

    def _save(self, plan: Plan) -> Plan:
        """Keep the plan as the active one and save it; a failed save is remembered."""
        with self._lock:
            self.plan = plan
            if self.context.available:
                try:
                    self.store.save(plan)
                    self.save_error = None
                except OSError as error:
                    self.save_error = str(error)
        return plan

    def _active(self) -> Plan:
        """Return the active plan or explain how to create one."""
        if self.plan is None:
            raise PlanError("There is no active plan. Create one with: plan create REQUEST")
        return self.plan

    # Planning with the model ---------------------------------------------------------

    def _audit(self, type_: str, outcome: Any, plan: Plan, **fields: Any) -> Any:
        """Return an audit event about plan (never its request, tasks or notes)."""
        from coder_ai import audit
        from coder_ai.audit import AuditEvent, Resource, ResourceKind

        return AuditEvent(type_, outcome, fields.pop("actor", audit.USER),
                          resource=Resource(ResourceKind.PLAN, audit.identifier(plan.id)),
                          project_id=audit.project_ref(self.project_id), **fields)

    def _record_task(self, plan: Plan, task_id: str, action: str, before: str,
                     after: str) -> None:
        """Record a task's status change you made (normal importance: warn and continue).

        Only the task ID, the action, both statuses, the plan's status and whether the plan
        was saved are kept; never task titles, notes, reasons or the request. A failed save
        is recorded as failed.
        """
        from coder_ai import audit
        from coder_ai.audit import ErrorSummary, Outcome

        failed = self.context.available and self.save_error is not None
        audit.get_journal().record(self._audit(
            "task.state_changed", Outcome.FAILED if failed else Outcome.SUCCEEDED, plan,
            error=ErrorSummary("save_failed") if failed else None,
            metadata={"task": task_id, "action": action, "from_status": before,
                      "to_status": after, "plan_status": plan.status,
                      "saved": self.persisted}))

    def create(self, request: str, provider: Any, model: str,
               cancel: threading.Event | None = None) -> Plan:
        """Plan a request with the local model and return the draft; it is never approved here.

        The result (not the request) is recorded in the audit journal.
        """
        from coder_ai import audit
        from coder_ai.audit import Outcome

        request = request.strip()
        if not request:
            raise PlanError("Describe what you want to build or change.")
        self.notes = []
        self.last_changes = None
        draft = self._save(new_plan(self.project_id, request, model))
        plan = self._plan(draft, provider, model, cancel)
        audit.get_journal().record(self._audit(
            "plan.created", Outcome.FAILED if plan.planning_error else Outcome.SUCCEEDED, plan,
            metadata={"tasks": len(plan.tasks)}))
        return plan

    def _plan(self, plan: Plan, provider: Any, model: str, cancel: threading.Event | None) -> Plan:
        """Ask the model for the plan's tasks; a failure is recorded and the request kept."""
        message = request_message(plan.request, plan.requirements, plan.questions)
        try:
            reply = ask_model(self.context, provider, model, message, check=new_plan_problems,
                              cancel=cancel)
        except (PlanningError, ContextOverflow) as error:
            return self._save(failed(plan, error))
        plan = replace(plan, model=model, status=PLAN_DRAFT)
        plan, self.notes = apply_proposal(plan, reply, self.context)
        return self._save(plan)

    def retry(self, provider: Any, model: str, cancel: threading.Event | None = None) -> Plan:
        """Plan the active draft's request again from scratch, keeping your requirements and answers."""
        plan = self._active()
        if plan.status != PLAN_DRAFT:
            raise PlanError(f"The plan is {plan.status}; use replan to change it.")
        self.notes = []
        return self._plan(plan, provider, model, cancel)

    def answer(self, number: int, text: str, provider: Any, model: str,
               cancel: threading.Event | None = None) -> tuple[Plan, bool]:
        """Record your answer; after the last blocking answer, plan again. Returns (plan, replanned)."""
        plan = self._active()
        text = clean_text(text, MAX_NOTE_CHARS)
        question = next((q for q in plan.questions if q.number == number), None)
        if question is None:
            raise PlanError(f"There is no question {number}.")
        if not text:
            raise PlanError("Give an answer after the question number.")
        questions = tuple(replace(q, answer=text) if q.number == number else q for q in plan.questions)
        plan = self._save(record(replace(plan, questions=questions), "answer",
                                 f"Question {number} answered by you"))
        if not question.blocking or plan.blocking_questions:
            return plan, False
        if plan.status == PLAN_DRAFT and not any(t.status in (IN_PROGRESS, COMPLETED) for t in plan.tasks):
            return self._plan(plan, provider, model, cancel), True
        plan, _ = self.replan(f"The user answered question {number}: {text}", provider, model, cancel,
                              keep_change=False)
        return plan, True

    def replan(self, change: str, provider: Any, model: str, cancel: threading.Event | None = None,
               keep_change: bool = True) -> tuple[Plan, PlanChanges]:
        """Revise the plan for a change you describe; finished work is kept.

        If the revision changes the tasks of an approved plan, it returns to draft and
        needs your approval again. On failure the plan is unchanged and PlanError is raised.
        """
        plan = self._active()
        change = clean_text(change, MAX_NOTE_CHARS)
        if not change:
            raise PlanError("Describe what should change.")
        if not plan.tasks:
            raise PlanError("The plan has no tasks yet; use retry to plan the request again.")
        if plan.status == PLAN_CANCELLED:
            raise PlanError("The plan was cancelled; create a new plan instead.")
        if keep_change:
            plan = replace(plan, requirements=(*plan.requirements, Item(f"Change: {change}", SOURCE_USER)))
        try:
            reply = ask_model(self.context, provider, model, replan_message(plan, change),
                              check=replan_problems(plan), cancel=cancel)
        except (PlanningError, ContextOverflow) as error:
            self._save(record(self._active(), "failed", f"Replanning failed: {error}"))
            raise PlanError(f"Replanning failed: {error} The plan was not changed.") from error
        revised, changes, self.notes = revise(plan, reply, self.context, change)
        self.last_changes = changes
        return self._save(replace(revised, model=model)), changes

    # Your decisions --------------------------------------------------------------------

    def validation(self) -> ValidationReport:
        """Return the active plan's validation report."""
        return validate_plan(self._active())

    def approve(self) -> Plan:
        """Approve the active draft; refused while it has errors or blocking questions."""
        plan = self._active()
        if plan.status != PLAN_DRAFT:
            raise PlanError(f"Only a draft can be approved; this plan is {plan.status}.")
        report = validate_plan(plan)
        if not report.ok:
            raise PlanError("The plan cannot be approved yet:\n" + "\n".join(f"- {e}" for e in report.errors))
        self._decide(plan, approved=True)
        plan = replace(plan, status=PLAN_APPROVED, approved_revision=plan.revision)
        plan = record(update_readiness(plan), "approved", f"Revision {plan.revision} approved by you")
        return self._save(finish_if_done(plan))

    def _decide(self, plan: Plan, approved: bool) -> None:
        """Durably record your approval or rejection before it takes effect.

        Raises AuditUnavailable, changing nothing, if the decision cannot be recorded.
        """
        from coder_ai import audit
        from coder_ai.audit import Action, Approval, Decision, Outcome

        audit.get_journal().require(self._audit(
            "plan.decided", Outcome.ALLOWED if approved else Outcome.DENIED, plan,
            action=Action.APPROVE if approved else Action.REJECT,
            approval=Approval(Decision.APPROVED if approved else Decision.DENIED),
            metadata={"revision": plan.revision}))

    def reject(self, reason: str = "") -> Plan:
        """Reject a draft, or cancel an approved plan; its history is kept."""
        plan = self._active()
        reason = clean_text(reason, MAX_NOTE_CHARS)
        if plan.status == PLAN_DRAFT:
            status = PLAN_REJECTED
        elif plan.status == PLAN_APPROVED:
            status = PLAN_CANCELLED
        else:
            raise PlanError(f"The plan is already {plan.status}.")
        self._decide(plan, approved=False)
        detail = f"{'Rejected' if status == PLAN_REJECTED else 'Cancelled'} by you" + (f": {reason}" if reason else "")
        return self._save(record(replace(plan, status=status), status, detail))

    def task_action(self, action: str, task_id: str, text: str = "",
                    *, override_verification: bool = False) -> Task:
        """Change a task's status as you say.

        Marking done requires passed verification unless override_verification is set (audited).
        The change is recorded in the audit journal (task.state_changed) after it is saved.
        """
        if action not in TASK_ACTIONS:
            raise PlanError(f"Unknown task action {action!r}; use one of {', '.join(TASK_ACTIONS)}.")
        plan = self._active()
        task = plan.task(task_id)
        if task is None:
            raise PlanError(f"No task {task_id.upper()} in this plan.")
        expected = {"unblock": (BLOCKED,), "pause": (IN_PROGRESS,), "reopen": (FAILED,)}.get(action)
        if expected and task.status not in expected:
            raise PlanError(f"{task.id} is {task.status.replace('_', ' ')}; {action} applies to "
                            f"{' or '.join(expected).replace('_', ' ')} tasks.")
        text = clean_text(text, MAX_NOTE_CHARS)
        status = TASK_ACTIONS[action]
        if status == COMPLETED:
            if override_verification:
                from coder_ai.agent.verification import audit_override
                from dataclasses import replace as dc_replace

                audit_override(plan, task.id, text)
                stamped = task.verification_record
                if stamped is not None:
                    stamped = dc_replace(stamped, overridden=True, override_note=text.strip() or None)
                    plan = dc_replace(plan, tasks=tuple(
                        dc_replace(task, verification_record=stamped) if item.id == task.id else item
                        for item in plan.tasks))
                    task = plan.task(task.id) or task
            plan = transition(plan, task.id, status, note=text,
                              override_verification=override_verification)
        else:
            plan = transition(plan, task.id, status, reason=text or None)
        self._save(plan)
        changed = plan.task(task.id)
        self._record_task(plan, task.id, action, task.status, changed.status)
        return changed

    def add_requirement(self, text: str) -> Plan:
        """Record a requirement from you; the tasks change only when you replan."""
        plan = self._active()
        text = clean_text(text, MAX_NOTE_CHARS)
        if not text:
            raise PlanError("Give the requirement text.")
        plan = replace(plan, requirements=(*plan.requirements, Item(text, SOURCE_USER)),
                       stale="you added a requirement; replan to update the tasks")
        return self._save(record(plan, "requirement", f"Requirement added by you: {text}"))

    def remove_task(self, task_id: str) -> Plan:
        """Remove a task from a draft (recorded in the audit journal); approved plans cancel tasks instead."""
        plan = self._active()
        task = plan.task(task_id)
        if task is None:
            raise PlanError(f"No task {task_id.upper()} in this plan.")
        if plan.status != PLAN_DRAFT:
            raise PlanError(f"The plan is {plan.status}; use task cancel {task.id} instead, which "
                            "keeps its history.")
        dependents = DependencyGraph(plan.tasks).dependents(task.id)
        if dependents:
            raise PlanError(f"{', '.join(dependents)} depend{'s' if len(dependents) == 1 else ''} on "
                            f"{task.id}; remove or replan those first.")
        plan = replace(plan, tasks=tuple(item for item in plan.tasks if item.id != task.id))
        plan = self._save(record(plan, "removed", f"{task.id} ({task.title}) removed by you"))
        self._record_task(plan, task.id, "remove", task.status, "removed")
        return plan

    def set_priority(self, task_id: str, priority: str) -> Task:
        """Change a task's priority; this does not need approval again."""
        plan = self._active()
        priority = priority.strip().lower()
        if priority not in PRIORITIES:
            raise PlanError(f"Priority must be one of {', '.join(PRIORITIES)}.")
        task = plan.task(task_id)
        if task is None:
            raise PlanError(f"No task {task_id.upper()} in this plan.")
        if task.status in (COMPLETED, CANCELLED):
            raise PlanError(f"{task.id} is {task.status}; its priority no longer matters.")
        if plan.status in (PLAN_REJECTED, PLAN_CANCELLED, PLAN_COMPLETED):
            raise PlanError(f"The plan is {plan.status}.")
        updated = replace(task, priority=priority)
        plan = replace(plan, tasks=tuple(updated if item.id == task.id else item for item in plan.tasks))
        self._save(record(plan, "priority", f"{task.id} priority {task.priority} -> {priority} (by you)"))
        return updated

    # Choosing and reporting ----------------------------------------------------------

    def plans(self) -> list[Plan]:
        """Return the project's saved plans, newest first (or just the unsaved active one)."""
        if not self.context.available:
            return [self.plan] if self.plan else []
        return self.store.plans(self.project_id)

    def use(self, plan_id: str) -> Plan:
        """Make a saved plan the active one."""
        plan = self.store.load(self.project_id, plan_id) if self.context.available else None
        if plan is None:
            raise PlanError(f"No readable saved plan {plan_id!r} for this project.")
        return self._save(plan)

    def progress(self) -> Progress:
        """Return the active plan's progress."""
        return progress(self._active())

    def next_task(self) -> Task | None:
        """Return the task to work on next, if the plan is approved."""
        return next_task(self._active())

    def run_task(
        self,
        task_id: str,
        provider: Any,
        model: str,
        registry: Any,
        approver: Any,
        capability: Any,
        *,
        recover: bool = False,
        cancel: threading.Event | None = None,
        verify: bool = True,
        allow_retry: bool = True,
        ai_review: bool = False,
        review_provider: str | None = None,
        egress_approver: Any | None = None,
        apply_supervisor: bool = True,
        on_event: Any | None = None,
    ) -> Any:
        """Run one task with tools; saves the plan and returns TaskRunResult."""
        from dataclasses import replace as dc_replace

        from coder_ai.agent.failure import (
            classify_for_task,
            classify_verification_failure,
        )
        from coder_ai.agent.retry_audit import record_failure_classified, record_retry_decided
        from coder_ai.agent.retry_policy import (
            clear_execution_for_retry,
            decide_automatic_retry,
            plan_after_failure,
            retry_decision_message,
        )
        from coder_ai.agent.runner import run_task as execute_task
        from coder_ai.autonomy.approver import wrap_approver
        from coder_ai.autonomy.config import load_autonomy_settings
        from coder_ai.autonomy.levels import allows_task_execution
        from coder_ai.agent.schema import (
            COMPLETED,
            EXEC_SUCCEEDED,
            PLAN_APPROVED,
            SOURCE_VERIFICATION,
            TaskSupervisorRecord,
            VERIF_PASSED,
            now,
        )
        from coder_ai.agent.verification import verify_task
        from coder_ai.review.config import load_reviewer_settings
        from coder_ai.supervisor.audit import record_supervisor_evaluation
        from coder_ai.supervisor.evaluate import evaluate_task

        autonomy = load_autonomy_settings()
        if not allows_task_execution(autonomy.level):
            raise PlanError(
                "Autonomy is suggest-only: tool execution is disabled. "
                "Raise autonomy (`coder autonomy set approve_each_action`) or change tasks manually."
            )
        effective_approver = wrap_approver(approver, autonomy)
        lock_root = self.store.store.root if self.context.available else None
        plan = self._active()
        task = plan.task(task_id)
        if task is None:
            raise PlanError(f"No task {task_id.upper()} in this plan")
        if plan.status == PLAN_APPROVED:
            from coder_ai.model_registry import ModelRegistry
            from coder_ai.routing.audit import record_routing_decision
            from coder_ai.routing.router import TaskRouter

            router = TaskRouter(ModelRegistry(provider), capability)
            decision = router.route_execution(task, provider, model, capability)
            record_routing_decision(
                decision,
                plan_id=plan.id,
                project_id=self.context.project_id,
            )
            if decision.outcome != "selected":
                raise PlanError(decision.summary())

        retry_rounds = 0
        classification = None
        while True:
            result = execute_task(
                plan, task_id, self.context, provider, model, registry, effective_approver,
                capability, recover=recover, cancel=cancel, lock_root=lock_root,
                on_event=on_event)
            plan = result.plan
            recover = False
            if result.execution.status == EXEC_SUCCEEDED:
                break
            task_now = plan.task(task_id)
            if task_now is None:
                break
            classification = classify_for_task(task_now, result)
            record_failure_classified(
                plan_id=plan.id,
                task_id=task_id,
                classification=classification,
                project_id=self.context.project_id,
                tool_calls=result.execution.tool_calls,
            )
            decision = decide_automatic_retry(
                classification, task_now, allow_retry=allow_retry)
            record_retry_decided(
                plan_id=plan.id,
                task_id=task_id,
                decision=decision,
                project_id=self.context.project_id,
            )
            incremented = decision.action == "retry"
            plan = plan_after_failure(plan, task_id, classification, incremented_retry=incremented)
            if decision.action != "retry":
                plan = self._save(plan)
                result = dc_replace(
                    result,
                    plan=plan,
                    error=(result.error or classification.summary()
                           + " " + retry_decision_message(decision)),
                )
                break
            plan = clear_execution_for_retry(plan, task_id)
            plan = self._save(plan)
            retry_rounds += 1
        verification = None
        will_review = False
        if verify and result.execution.status == EXEC_SUCCEEDED and not (cancel and cancel.is_set()):
            will_review = bool(ai_review or load_reviewer_settings().enabled)
        if (verify and result.execution.status == EXEC_SUCCEEDED
                and not (cancel and cancel.is_set())):
            verified = verify_task(
                plan, task_id, self.context.workspace, cancel=cancel,
                auto_complete=not (apply_supervisor or will_review),
            )
            plan = verified.plan
            verification = verified.verification
            if verification.status != VERIF_PASSED:
                vf = classify_verification_failure(verification)
                record_failure_classified(
                    plan_id=plan.id,
                    task_id=task_id,
                    classification=vf,
                    project_id=self.context.project_id,
                    tool_calls=result.execution.tool_calls,
                )
        ai_review_record = None
        if (
            (ai_review or load_reviewer_settings().enabled)
            and verification is not None
            and verification.status == VERIF_PASSED
        ):
            from coder_ai.review.config import load_reviewer_settings
            from coder_ai.review.workflow import review_plan_task

            reviewed = review_plan_task(
                plan,
                task_id,
                self.context.workspace.root,
                load_reviewer_settings(),
                explicit_provider=review_provider,
                approver=egress_approver,
                project_id=self.context.project_id,
            )
            plan = reviewed.plan
            ai_review_record = reviewed.review
        supervisor_decision = None
        if apply_supervisor:
            task_now = plan.task(task_id)
            if task_now is not None:
                supervisor_decision = evaluate_task(task_now)
                record_supervisor_evaluation(
                    plan_id=plan.id,
                    task_id=task_id,
                    decision=supervisor_decision,
                    project_id=self.context.project_id,
                )
                stamp = now()
                record = TaskSupervisorRecord(
                    stamp,
                    supervisor_decision.outcome,
                    supervisor_decision.primary_reason,
                    supervisor_decision.requires_user,
                    supervisor_decision.may_mark_complete,
                )
                from dataclasses import replace as dc_replace_task

                plan = dc_replace(
                    plan,
                    tasks=tuple(
                        dc_replace_task(task_now, supervisor=record)
                        if item.id == task_id
                        else item
                        for item in plan.tasks
                    ),
                )
                if (
                    result.execution.status == EXEC_SUCCEEDED
                    and supervisor_decision.may_mark_complete
                    and verification is not None
                    and verification.status == VERIF_PASSED
                    and task_now.status != COMPLETED
                ):
                    plan = transition(
                        plan,
                        task_id,
                        COMPLETED,
                        note="Verification passed; supervisor accepted.",
                        completed_by=SOURCE_VERIFICATION,
                    )
        plan = self._save(plan)
        return dc_replace(
            result,
            plan=plan,
            verification=verification,
            failure_classification=classification,
            retry_rounds=retry_rounds,
            ai_review=ai_review_record,
            supervisor_decision=supervisor_decision,
        )

    def run_ai_review(
        self,
        task_id: str,
        *,
        review_provider: str | None = None,
        egress_approver: Any | None = None,
    ) -> Any:
        """Run AI review for one task after deterministic verification."""
        from coder_ai.review.config import load_reviewer_settings
        from coder_ai.review.workflow import review_plan_task

        outcome = review_plan_task(
            self._active(),
            task_id,
            self.context.workspace.root,
            load_reviewer_settings(),
            explicit_provider=review_provider,
            approver=egress_approver,
            project_id=self.context.project_id,
        )
        self._save(outcome.plan)
        return outcome

    def verify_task(self, task_id: str, *, cancel: threading.Event | None = None) -> Any:
        """Re-run deterministic verification for one task."""
        from coder_ai.agent.verification import verify_task as run_verify

        result = run_verify(self._active(), task_id, self.context.workspace, cancel=cancel)
        self._save(result.plan)
        return result

    def coordinate_plan(
        self,
        provider: Any,
        model: str,
        registry: Any,
        approver: Any,
        capability: Any,
        **kwargs: Any,
    ) -> Any:
        """Run tasks sequentially in dependency order (Phase 8.3)."""
        from coder_ai.coordination.coordinator import coordinate_plan_sequential

        return coordinate_plan_sequential(
            self,
            provider=provider,
            model=model,
            registry=registry,
            approver=approver,
            capability=capability,
            **kwargs,
        )
