# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def _closure(group_ids, implied, skip):
    """Groups reached from `group_ids` through `implied` (group id: implied ids),
    leaving out the edge `skip` (from id, to id)."""
    seen = set()
    todo = list(group_ids)
    while todo:
        group_id = todo.pop()
        if group_id in seen:
            continue
        seen.add(group_id)
        todo.extend(
            target for target in implied.get(group_id, ()) if (group_id, target) != skip
        )
    return seen


def migrate(cr, version):
    """From 20.0.1.3.0, Hold no longer implies Inventory User. Before the module's
    data drops that link (security/qs_lot_hold_groups.xml, (3, ...)), the users who
    had Inventory User only through it (Hold, Release, or any group implying Hold)
    get it directly: their rights do not change on upgrade. A user who reaches it
    by another path needs nothing; for a user with roles, the roles decide, and one
    warning names each role user who loses it. Idempotent: once the link is gone, nothing is
    left to grant; nothing on a fresh install."""
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    hold = env.ref("qs_lot_hold.group_lot_hold", raise_if_not_found=False)
    stock_user = env.ref("stock.group_stock_user", raise_if_not_found=False)
    if not hold or not stock_user or stock_user not in hold.implied_ids:
        return
    implied = {group.id: group.implied_ids.ids for group in env["res.groups"].search([])}
    skip = (hold.id, stock_user.id)
    users = env["res.users"].search([("all_group_ids", "in", hold.ids)])
    # Roles (OCA base_user_role, not a dependency): their groups replace a user's
    # at each sync, so an explicit group would vanish later. The role decides; a
    # role user who loses the right is named for the administrator to fix the role.
    # The sync replaces the groups of any user with role lines, from the enabled
    # lines only (dates): an expired or future line gives nothing, so a user whose
    # lines are all disabled loses the right and is named too.
    with_roles = env["res.users"]
    if "role_line_ids" in users._fields:
        with_roles = users.filtered("role_line_ids")
    for user in with_roles:
        roles = user.role_line_ids.filtered("is_enabled").role_id
        if stock_user.id not in _closure(roles.group_id.ids, implied, skip):
            _logger.warning(
                "User %s loses Inventory User, no longer implied by Hold: give it to one "
                "of their roles if needed (%s).",
                user.login,
                ", ".join(roles.mapped("name")) or "no enabled role",
            )
    granted = (users - with_roles).filtered(
        lambda user: stock_user.id not in _closure(user.group_ids.ids, implied, skip)
    )
    if granted:
        granted.write({"group_ids": [(4, stock_user.id)]})
        _logger.info(
            "Inventory User granted directly, no longer implied by Hold: %s",
            ", ".join(granted.mapped("login")),
        )
