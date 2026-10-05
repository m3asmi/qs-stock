# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Private capability interface for reception control sheet mutations."""

SERVER_GUARD = object()
SERVER_GUARD_CONTEXT_KEY = "_wms_reception_control_server_guard"


def has_server_guard(recordset):
    """Return whether this call carries the non-serializable capability."""
    return recordset.env.context.get(SERVER_GUARD_CONTEXT_KEY) is SERVER_GUARD
