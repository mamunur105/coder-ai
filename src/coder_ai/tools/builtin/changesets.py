"""List and roll back AI file changesets (Phase 4.4)."""

from typing import Any

from coder_ai import audit
from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind
from coder_ai.changesets.rollback import RollbackConflict, find_conflicts, rollback_changeset
from coder_ai.changesets.store import ChangesetError, ChangesetStore
from coder_ai.tools.permissions import PermissionLevel
from coder_ai.tools.schema import ParamSpec, ToolError, ToolSpec
from coder_ai.tools.workspace import Workspace

CHANGESET_PARAM = ParamSpec(
    "changeset_id", "string", "The changeset id from list_changesets.",
    required=True, max_length=64)


class ChangesetTools:
    """Handlers for changeset inspection and rollback."""

    def __init__(self, workspace: Workspace) -> None:
        """Bind to one workspace."""
        self.workspace = workspace
        self.store = ChangesetStore(workspace.root)

    def list_changesets(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Return saved AI changesets for this project."""
        del arguments
        summaries = self.store.list_changesets()
        return {
            "changesets": [
                {
                    "id": item.changeset_id,
                    "status": item.status,
                    "created_at": item.created_at,
                    "files": item.entry_count,
                    "tools": list(item.tools),
                }
                for item in summaries
            ],
        }

    def prepare_rollback(self, arguments: dict[str, Any]) -> None:
        """Refuse rollback early if the changeset is invalid or has conflicts."""
        changeset_id = arguments["changeset_id"]
        try:
            changeset = self.store.load(changeset_id)
            self.store.verify_integrity(changeset)
        except ChangesetError as error:
            raise ToolError(str(error)) from error
        conflicts = find_conflicts(self.workspace, changeset)
        if conflicts:
            raise RollbackConflict(conflicts)

    def describe_rollback(self, arguments: dict[str, Any]) -> tuple[str, str, str]:
        """Describe what rollback will restore or remove."""
        changeset_id = arguments["changeset_id"]
        changeset = self.store.load(changeset_id)
        self.store.verify_integrity(changeset)
        conflicts = find_conflicts(self.workspace, changeset)
        lines = [
            f"Changeset {changeset_id} has {len(changeset.entries)} file(s).",
            "Each file is restored only if it still matches the AI change.",
        ]
        for entry in changeset.entries:
            action = "Remove" if entry.kind == "create" else "Restore"
            lines.append(f"- {action} {entry.relative_path}")
        if conflicts:
            lines.append("These paths conflict and block rollback until resolved:")
            for path in conflicts:
                lines.append(f"  * {path}")
        impact = "\n".join(lines)
        return "Roll back AI file changes", self.workspace.root.name, impact

    def rollback_changeset(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Roll back every file in the changeset after approval."""
        changeset_id = arguments["changeset_id"]
        try:
            changeset = self.store.load(changeset_id)
            files = len(changeset.entries)
        except ChangesetError as error:
            raise ToolError(str(error)) from error
        meta = {"changeset_id": changeset_id, "files": files, "conflicts": 0}
        resource = Resource(ResourceKind.CHANGESET, audit.identifier(changeset_id))
        actor = audit.actor("changeset_rollback")
        project = audit.project_ref(self.store.project_id)
        try:
            result = rollback_changeset(self.workspace, changeset_id, store=self.store)
        except ChangesetError as error:
            raise ToolError(str(error)) from error
        except RollbackConflict as error:
            audit.get_journal().record(AuditEvent(
                "changeset.rollback", Outcome.REFUSED, actor, resource=resource,
                project_id=project,
                metadata={"changeset_id": changeset_id, "files": files,
                          "conflicts": len(error.paths)}))
            raise
        except Exception:
            audit.get_journal().record(AuditEvent(
                "changeset.rollback", Outcome.FAILED, actor, resource=resource,
                project_id=project, metadata=meta))
            raise
        audit.get_journal().record(AuditEvent(
            "changeset.rollback", Outcome.SUCCEEDED, actor, resource=resource,
            project_id=project, metadata=meta))
        return result


def changeset_tool_specs(workspace: Workspace) -> list[ToolSpec]:
    """Return changeset tools for this workspace."""
    tools = ChangesetTools(workspace)
    write = PermissionLevel.WRITE_REQUIRES_APPROVAL
    return [
        ToolSpec(
            "list_changesets",
            "List AI file changesets saved for this project (ids, status and file counts).",
            PermissionLevel.READ_ONLY,
            tools.list_changesets,
            ()),
        ToolSpec(
            "rollback_changeset",
            "Restore files to their state before one AI changeset. Refuses if you changed any "
            "file after the AI write. Needs approval and typed confirmation. Does not use Git.",
            write,
            tools.rollback_changeset,
            (CHANGESET_PARAM,),
            destructive=True,
            describe=tools.describe_rollback,
            prepare=tools.prepare_rollback),
    ]