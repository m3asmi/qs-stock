# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

"""Lot to complete and Expiry date to complete follow-up for Pallet reference data."""

import logging
from collections import defaultdict

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import AccessError

_logger = logging.getLogger(__name__)


class WmsPalletTraceability(models.Model):
    """Keep the daily traceability workflow separate from the pallet core."""

    _inherit = "wms.pallet"

    @api.model
    def _traceability_missing_terms(self):
        """Use TASK-062 tags when its optional fields are available."""
        if {"wms_missing_lot", "wms_missing_dlc"} <= set(self._fields):
            return (
                [("wms_missing_lot", "=", True)],
                [("wms_missing_dlc", "=", True)],
            )
        return (
            [
                "|",
                ("lot_line_ids", "=", False),
                ("lot_line_ids.lot_id", "=", False),
            ],
            [
                "|",
                ("lot_line_ids", "=", False),
                ("lot_line_ids.expiry_date", "=", False),
            ],
        )

    @api.model
    def _missing_traceability_domain(self, owner_id=None, company_id=None):
        """Return internal pallets missing lot or expiry information."""
        missing_lot, missing_dlc = self._traceability_missing_terms()
        domain = [
            ("state", "not in", ["shipped", "depleted", "cancelled"]),
            ("location_id.usage", "=", "internal"),
            "|",
            *missing_lot,
            *missing_dlc,
        ]
        if owner_id:
            domain.insert(0, ("owner_id", "=", owner_id))
        if company_id:
            domain.insert(0, ("company_id", "=", company_id))
        return domain

    @api.model
    def action_open_missing_traceability(self, owner_id, company_id):
        """Open one exact company/client traceability follow-up group."""
        company = self.env["res.company"].browse(company_id).exists()
        if not company or company not in self.env.user.company_ids:
            raise AccessError(
                _("You cannot open traceability alerts for this company.")
            )
        owner = self.env["res.partner"].browse(owner_id).exists()
        if not owner or not owner.has_access("read"):
            raise AccessError(
                _("You cannot open traceability alerts for this client.")
            )
        return {
            "type": "ir.actions.act_window",
            "name": _(
                "Traceability to complete - %(owner)s",
                owner=owner.display_name,
            ),
            "res_model": "wms.pallet",
            "view_mode": "list,form",
            "domain": self._missing_traceability_domain(
                owner_id=owner.id,
                company_id=company_id,
            ),
            "context": {
                "allowed_company_ids": company.ids,
                "search_default_filter_client_follow_up": 1,
            },
        }

    @api.model
    def _traceability_manager(self, company):
        """Return the lowest-id eligible active internal Stock manager."""
        return self.env["res.users"].search(
            [
                ("active", "=", True),
                ("share", "=", False),
                ("id", "!=", SUPERUSER_ID),
                ("company_ids", "in", company.id),
                (
                    "all_group_ids",
                    "in",
                    self.env.ref("stock.group_stock_manager").id,
                ),
            ],
            order="id",
            limit=1,
        )

    @api.model
    def _has_both_traceability_gaps(self, pallet):
        """Return whether one pallet carries both missing-data semantics."""
        missing_lot, missing_dlc = self._traceability_missing_terms()
        return bool(
            pallet.filtered_domain(missing_lot)
            and pallet.filtered_domain(missing_dlc)
        )

    @api.model
    def _traceability_alert_types(self):
        """Return regular and reinforced activity types in stable order."""
        regular_type = self.env.ref(
            "wms_pallet.activity_type_traceability_follow_up"
        )
        critical_type = self.env.ref(
            "wms_pallet.activity_type_traceability_critical"
        )
        return regular_type, critical_type

    @api.model
    def _index_traceability_activities(self, alert_types):
        """Index existing alerts by the representative pallet's exact group."""
        activities = self.env["mail.activity"].search(
            [
                ("activity_type_id", "in", alert_types.ids),
                ("res_model", "=", "wms.pallet"),
                ("automated", "=", True),
            ]
        )
        existing_by_group = defaultdict(lambda: self.env["mail.activity"])
        for activity in activities:
            representative = self.browse(activity.res_id).exists()
            if representative:
                key = (representative.company_id.id, representative.owner_id.id)
                existing_by_group[key] |= activity
        return activities, existing_by_group

    @api.model
    def _traceability_activity_values(self, group_pallets, alert_types, manager):
        """Build one group's activity values and return its severity set."""
        regular_type, critical_type = alert_types
        representative = group_pallets.sorted("id")[:1]
        both_missing = group_pallets.filtered(self._has_both_traceability_gaps)
        activity_type = critical_type if both_missing else regular_type
        values = {
            "activity_type_id": activity_type.id,
            "summary": (
                _("Critical traceability: lot and expiry date missing")
                if both_missing
                else _("Client traceability information to follow up")
            ),
            "note": _(
                "%(count)s pallet(s) require client information. "
                "Open this activity to see the company/client filtered list.",
                count=len(group_pallets),
            ),
            "date_deadline": fields.Date.context_today(self),
            "user_id": manager.id,
            "res_id": representative.id,
        }
        return values, both_missing

    @api.model
    def _refresh_traceability_group(
        self, key, group_pallets, candidates, alert_types
    ):
        """Refresh a group, or return empty without an eligible manager."""
        company = self.env["res.company"].browse(key[0])
        manager = self._traceability_manager(company)
        if not manager:
            _logger.warning(
                "wms_pallet: no eligible Stock manager for traceability "
                "alert company=%s owner=%s",
                company.display_name,
                group_pallets.owner_id.display_name,
            )
            return self.env["mail.activity"]
        values, both_missing = self._traceability_activity_values(
            group_pallets, alert_types, manager
        )
        activity = candidates.sorted("id")[:1]
        if activity:
            activity.write(values)
        else:
            activity = self.env["mail.activity"].create(
                {
                    **values,
                    "res_model_id": self.env.ref(
                        "wms_pallet.model_wms_pallet"
                    ).id,
                    "automated": True,
                }
            )
        _logger.info(
            "wms_pallet: traceability alert company=%s owner=%s "
            "incomplete=%d both_missing=%d",
            company.display_name,
            group_pallets.owner_id.display_name,
            len(group_pallets),
            len(both_missing),
        )
        return activity

    @api.model
    def _cron_missing_traceability_alert(self):
        """Refresh one activity per affected company/client group each day."""
        grouped = defaultdict(self.browse)
        for pallet in self.search(self._missing_traceability_domain()):
            grouped[(pallet.company_id.id, pallet.owner_id.id)] |= pallet
        alert_types = self._traceability_alert_types()
        activities, existing_by_group = self._index_traceability_activities(
            alert_types[0] | alert_types[1]
        )
        kept = self.env["mail.activity"]
        for key, group_pallets in grouped.items():
            kept |= self._refresh_traceability_group(
                key, group_pallets, existing_by_group[key], alert_types
            )
        (activities - kept).unlink()
        return True
