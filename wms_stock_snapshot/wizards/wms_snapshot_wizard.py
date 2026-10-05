# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo import _, api, fields, models
from odoo.exceptions import UserError


class WmsSnapshotWizard(models.TransientModel):
    _name = "wms.snapshot.wizard"
    _description = "Manual Stock Snapshot Wizard"

    date = fields.Date(
        string="Snapshot Date",
        required=True,
        default=fields.Date.today,
        help="Date at which to freeze stock quantities.",
    )

    def action_create_snapshot(self):
        """Trigger a manual snapshot for the chosen date."""
        self.ensure_one()
        snapshot_model = self.env["wms.stock.snapshot"]
        created = snapshot_model._create_snapshot(self.date, snapshot_type="manual")
        if created == 0:
            raise UserError(
                _(
                    "No new snapshot lines were created for %(date)s. "
                    "Either no stock found or all lines already exist.",
                    date=self.date,
                )
            )
        # Le filtre de type est posé ici aussi, et pas seulement sur l'action
        # déclarée : cet assistant construit la sienne, et elle ouvre la même
        # liste (sum="Total Qty") et le même pivot (mesure qty). Depuis
        # qu'un relevé mensuel coexiste avec le quotidien du même jour
        # (INV-149), une vue sans type additionnerait deux relevés du même
        # stock — trois avec la ligne manuelle que cet assistant vient de
        # créer. La facette reste levable : les trois types demeurent
        # consultables (INV-155).
        return {
            "type": "ir.actions.act_window",
            "name": _("Stock Snapshots"),
            "res_model": "wms.stock.snapshot",
            "view_mode": "list,pivot",
            "domain": [("date", "=", self.date)],
            "context": {
                "search_default_date": self.date,
                "search_default_manual": 1,
            },
        }
