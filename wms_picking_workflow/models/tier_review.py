# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, models


class TierReview(models.Model):
    _inherit = "tier.review"

    # Depuis le 2026-10-03, un palier N n'est plus coché à la main : il est
    # conféré par un niveau du privilège Exploitation (N1 au Chef d'équipe,
    # N2 au Coordinateur, N3 au Responsable logistique). Or
    # ``base_tier_validation`` ne retient comme approbateurs que les membres
    # directs du groupe du palier. Les porteurs du niveau qui confère
    # directement le palier sont donc ajoutés, et eux seuls : un niveau
    # supérieur n'entre pas dans les paliers du dessous par la chaîne des
    # niveaux, il les approuve « à la place », avec la trace décidée le
    # 2026-09-23 (stock_picking.py).

    @api.model
    def _get_reviewer_fields(self):
        return super()._get_reviewer_fields() + [
            "reviewer_group_id.implied_by_ids.user_ids"
        ]

    def _wms_level_groups_conferring(self, group):
        privilege = self.env.ref(
            "wms_security.privilege_exploitation", raise_if_not_found=False
        )
        return group.implied_by_ids.filtered(
            lambda level: privilege and level.privilege_id == privilege
        )

    def _get_reviewers(self):
        reviewers = super()._get_reviewers()
        if self.reviewer_group_id:
            reviewers |= self._wms_level_groups_conferring(
                self.reviewer_group_id
            ).user_ids
        return reviewers
