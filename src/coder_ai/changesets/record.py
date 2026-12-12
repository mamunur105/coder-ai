"""Record successful AI writes into changesets."""

from __future__ import annotations

import re
from pathlib import Path

from coder_ai import audit
from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind, current_correlation_id
from coder_ai.changesets.store import KIND_CREATE, KIND_MODIFY, ChangesetError as StoreChangesetError, ChangesetStore


class ChangesetError(Exception):
    """The changeset could not be saved."""

_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_COMPONENT = audit.actor("changeset_recorder")


def record_successful_write(
    project_root: Path,
    *,
    tool: str,
    relative_path: str,
    before: bytes | None,
    after: bytes,
    mode: int | None,
    store: ChangesetStore | None = None,
) -> str:
    """Append an entry for one successful write. Return the changeset id."""
    correlation = current_correlation_id()
    changeset_id = correlation if correlation and _TOKEN.fullmatch(correlation) else audit.new_correlation_id()
    kind = KIND_CREATE if before is None else KIND_MODIFY
    changeset_store = store or ChangesetStore(project_root)
    try:
        updated = changeset_store.append_entry(
            changeset_id,
            correlation,
            relative_path="/".join(relative_path.split("/")),
            kind=kind,
            tool=tool,
            before=before,
            after=after,
            mode=mode,
        )
    except StoreChangesetError as error:
        raise ChangesetError(str(error)) from error
    except OSError as error:
        raise ChangesetError("The changeset could not be saved after the write.") from error
    audit.get_journal().record(AuditEvent(
        "changeset.recorded",
        Outcome.SUCCEEDED,
        _COMPONENT,
        resource=Resource(ResourceKind.CHANGESET, audit.identifier(updated.changeset_id)),
        project_id=audit.project_ref(changeset_store.project_id),
        metadata={"changeset_id": updated.changeset_id,
                  "entries": len(updated.entries),
                  "files": len(updated.entries)},
    ))
    return updated.changeset_id