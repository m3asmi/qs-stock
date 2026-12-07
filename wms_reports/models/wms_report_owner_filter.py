# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Client filter shared by the client reports of ``wms_reports`` and
``wms_dashboard``: optional and multiple.

Empty means every client of the current companies; one or several clients mean
those clients only. The wizards send the ids in ``data["owner_ids"]``; a caller
that still sends one client in ``data["owner_id"]`` (the monthly mailer's
earlier form, existing tests) is read the same way.

Nothing here widens a read: the reports search under the user's rights, so the
record rules (companies, portal owner) keep applying to every client asked for.
"""
from odoo import Command, api, models


class WmsReportOwnerFilter(models.AbstractModel):
    """Read the client filter of a report and describe it."""

    _name = "wms.report.owner.filter"
    _description = "Client filter of the client reports"

    # Older callers name one client: owner_id in the create values or
    # default_owner_id in the context. Wizards inheriting this mixin read it
    # as owner_ids, without a stored column.
    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        owner_id = self.env.context.get("default_owner_id")
        if owner_id and "owner_ids" in fields_list and "owner_ids" not in values:
            values["owner_ids"] = [Command.set([owner_id])]
        return values

    @api.model_create_multi
    def create(self, vals_list):
        converted = []
        for vals in vals_list:
            vals = dict(vals)
            owner_id = vals.pop("owner_id", None)
            if owner_id and not vals.get("owner_ids"):
                vals["owner_ids"] = [Command.set([owner_id])]
            converted.append(vals)
        return super().create(converted)

    @api.model
    def _wms_owner_ids(self, value):
        """Normalise a client filter to a sorted list of ids.

        Accepts a falsy value (every client), one id, a list of ids or a
        recordset.
        """
        if not value:
            return []
        if isinstance(value, models.BaseModel):
            return sorted(set(value.ids))
        if isinstance(value, int):
            return [value]
        return sorted({int(item) for item in value if item})

    @api.model
    def _wms_data_owner_ids(self, data):
        data = data or {}
        if "owner_ids" in data:
            return self._wms_owner_ids(data["owner_ids"])
        return self._wms_owner_ids(data.get("owner_id"))

    @api.model
    def _wms_owner_domain_term(self, field_name, owner_ids):
        """Domain term selecting the clients asked for, or any client when none."""
        owner_ids = self._wms_owner_ids(owner_ids)
        if owner_ids:
            return (field_name, "in", owner_ids)
        return (field_name, "!=", False)

    @api.model
    def _wms_owner_values(self, data):
        """Values every client report passes to its template.

        ``owner_label`` is built from the ids, never from a name sent by the
        caller. A client the user cannot read raises the access error: the
        label never leaks a name.
        """
        owner_ids = self._wms_data_owner_ids(data)
        owners = self.env["res.partner"].browse(owner_ids).exists()
        # Tous les clients demandés, pas le premier : lire le nom d'un
        # ensemble mêlant un client permis et un autre ne refuse que ce
        # dernier, en silence.
        owners.check_access("read")
        return {
            # Les identifiants demandés, même supprimés : un client absent ne
            # correspond à rien, il n'élargit jamais le filtre à tous.
            "owner_ids": owner_ids,
            "owner": owners,
            **self._wms_owner_texts(owner_ids, owners),
        }

    @api.model
    def _wms_owner_texts(self, owner_ids, owners, lang=None):
        """Heading of the client criterion, in ``lang`` (the report language
        of a monthly report to a client who reads Arabic or English), else in
        the language of the user."""
        env = self.with_context(lang=lang).env if lang else self.env
        if not owner_ids:
            label = env._("Tous les clients")
        elif owners:
            label = ", ".join(owners.mapped("name"))
        else:
            # Des clients demandés, tous supprimés : l'édition ne rend rien,
            # jamais tous les clients.
            label = env._("(supprimé)")
        return {
            "owner_name": label,
            "owner_label": label,
            "owner_title": env._("Clients") if len(owner_ids) > 1 else env._("Client"),
        }

    @api.model
    def _wms_show_owner(self, owners):
        """True when the result holds more than one client: every line then
        names its own."""
        return len({owner.id for owner in owners}) > 1

    @api.model
    def _wms_xlsx_owner_cell(self, sheet, row, name):
        """Write a client name as plain text: never read as a formula, as the
        name can be edited by the client (portal account page)."""
        sheet.write_string(row, 0, name or "")

    @api.model
    def _wms_xlsx_header(self, sheet, bold, row, headers, widths, show_owner):
        """Write a table header row, with a leading "Client" column when
        ``show_owner``; return the column offset of the data cells."""
        if show_owner:
            headers = ["Client", *headers]
            widths = [25, *widths]
        for col, width in enumerate(widths):
            sheet.set_column(col, col, width)
        for col, header in enumerate(headers):
            sheet.write(row, col, header, bold)
        return 1 if show_owner else 0
