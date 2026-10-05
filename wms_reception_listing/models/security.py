# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Private, non-serializable capability for workflow mutations."""

SERVER_GUARD = object()
SERVER_GUARD_CONTEXT_KEY = "_wms_reception_listing_server_guard"


def has_server_guard(recordset):
    """An RPC context cannot forge this identity-only server capability."""
    return recordset.env.context.get(SERVER_GUARD_CONTEXT_KEY) is SERVER_GUARD
