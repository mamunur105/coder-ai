"""Save plans next to the project's sessions in the private CODER AI data folder."""

from pathlib import Path

from coder_ai.agent.schema import PLAN_ID, Plan, PlanDataError
from coder_ai.config.editor import atomic_write_text
from coder_ai.context.store import ContextStore

PLANS_DIR = "plans"
ACTIVE_PLAN_FILE = "active-plan"


class PlanStore:
    """Read and write plans through the project context store; bad files are reported, not fatal."""

    def __init__(self, store: ContextStore | None = None) -> None:
        """Use the given context store, or the default one."""
        self.store = store or ContextStore()

    @property
    def problems(self) -> list[str]:
        """Return problems found while reading stored files."""
        return self.store.problems

    def folder(self, pid: str) -> Path:
        """Return the folder holding one project's plans."""
        return self.store.project_dir(pid) / PLANS_DIR

    def path(self, pid: str, plan_id: str) -> Path:
        """Return the file for one plan, rejecting malformed IDs."""
        if not PLAN_ID.match(plan_id):
            raise ValueError(f"invalid plan ID {plan_id!r}")
        return self.folder(pid) / f"{plan_id}.json"

    def save(self, plan: Plan, active: bool = True) -> None:
        """Save a plan atomically and, by default, make it the project's active plan."""
        self.store.write_json(self.path(plan.project_id, plan.id), plan.to_dict())
        if active:
            atomic_write_text(self.store.project_dir(plan.project_id) / ACTIVE_PLAN_FILE, plan.id + "\n")

    def load(self, pid: str, plan_id: str) -> Plan | None:
        """Return a saved plan, or None if missing, unreadable or another project's."""
        try:
            path = self.path(pid, plan_id)
        except ValueError:
            return None
        data = self.store.read_json(path)
        if data is None:
            return None
        try:
            plan = Plan.from_dict(data)
        except PlanDataError as error:
            self.problems.append(f"Ignored an unreadable plan {plan_id}: {error}")
            return None
        if plan.project_id != pid or plan.id != plan_id:
            self.problems.append(f"Ignored plan {plan_id}: it belongs to another project.")
            return None
        return plan

    def active_id(self, pid: str) -> str | None:
        """Return the ID of the project's active plan, if one is set."""
        try:
            plan_id = (self.store.project_dir(pid) / ACTIVE_PLAN_FILE).read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return plan_id if PLAN_ID.match(plan_id) else None

    def active(self, pid: str) -> Plan | None:
        """Return the project's active plan, if it can be read."""
        plan_id = self.active_id(pid)
        return self.load(pid, plan_id) if plan_id else None

    def clear_active(self, pid: str) -> None:
        """Forget which plan is active; the plans stay saved."""
        (self.store.project_dir(pid) / ACTIVE_PLAN_FILE).unlink(missing_ok=True)

    def ids(self, pid: str) -> list[str]:
        """Return saved plan IDs, newest first."""
        try:
            names = [path.stem for path in self.folder(pid).iterdir() if path.suffix == ".json"]
        except OSError:
            return []
        return sorted((name for name in names if PLAN_ID.match(name)), reverse=True)

    def plans(self, pid: str) -> list[Plan]:
        """Return every readable saved plan, newest first."""
        return [plan for plan in (self.load(pid, plan_id) for plan_id in self.ids(pid)) if plan]

    def clear(self, pid: str) -> int:
        """Delete every saved plan for one project; return how many were deleted.

        The deletion is recorded in the audit journal first and not done if it cannot be.
        """
        from coder_ai import audit
        from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind

        intent = AuditEvent("plan.deleted", Outcome.REQUESTED, audit.USER,
                            resource=Resource(ResourceKind.PLAN, "all"),
                            project_id=audit.project_ref(pid))
        with audit.get_journal().critical(intent) as action:
            count = 0
            for plan_id in self.ids(pid):
                self.path(pid, plan_id).unlink(missing_ok=True)
                count += 1
            self.clear_active(pid)
            action.note(count=count)
        return count
