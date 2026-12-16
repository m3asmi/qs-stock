# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

"""Audit Lot to complete / Expiry date to complete on Pallet reference data."""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain

_TRACEABILITY_AUDIT_TOKEN = object()
_ANNOUNCED_FIELDS = frozenset(
    {"announced_lot_id", "announced_expiry_date", "announced_carton_qty"}
)


class WmsPalletLot(models.Model):
    """Lots present on a pallet — the single source of truth for lot and expiry.

    The rules rank a multi-lot pallet as a "controlled exception", not as something
    forbidden, so the lot cannot live as a single Many2one on the pallet. Zero
    lines is a legitimate state (lot and expiry may be unknown at
    reception); the pallet is still received and flagged.
    """

    _name = "wms.pallet.lot"
    _description = "Pallet Lot Line"
    _order = "expiry_date, id"

    pallet_id = fields.Many2one(
        comodel_name="wms.pallet",
        required=True,
        ondelete="cascade",
        index=True,
    )
    lot_id = fields.Many2one(comodel_name="stock.lot", string="Lot / Serial")
    expiry_date = fields.Date(string="Expiry Date (DLC)")
    carton_qty = fields.Integer(string="Cartons", required=True, default=1)
    residual_carton_qty = fields.Integer(
        string="Cartons restants",
        default=0,
        copy=False,
        help="Cartons encore présents pour ce lot, après imputation FEFO des sorties.",
    )
    # L'annonce du listing, gardée telle quelle : le comptage réécrit lot,
    # DLC et cartons, et une remise à zéro rend à la ligne sa propre annonce.
    # Vide pour une ligne saisie à la main ou née hors listing.
    announced_lot_id = fields.Many2one(
        comodel_name="stock.lot", string="Announced Lot", readonly=True, copy=False
    )
    announced_expiry_date = fields.Date(
        string="Announced Expiry Date", readonly=True, copy=False
    )
    announced_carton_qty = fields.Integer(
        string="Announced Cartons", readonly=True, copy=False
    )

    _carton_qty_positive = models.Constraint(
        "CHECK(carton_qty > 0)",
        "A lot line must carry at least one carton.",
    )
    _residual_carton_qty_non_negative = models.Constraint(
        "CHECK(residual_carton_qty >= 0)",
        "Une ligne de lot ne peut pas porter un reste négatif.",
    )

    @api.depends("lot_id.name", "pallet_id.name")
    def _compute_display_name(self):
        """Un champ « Lot de palette » montre le lot, la palette à défaut de lot.

        sudo : la Finance lit les lignes sans droit sur stock.lot, comme le
        many2one lui-même montre son lot (Many2one.convert_to_read)."""
        for line in self:
            line.display_name = line.lot_id.sudo().name or line.pallet_id.name

    @api.model
    def _search_display_name(self, operator, value):
        """Chercher ce que l'affichage montre : le lot, ou la palette.

        any! : le lot se cherche sans droit sur stock.lot, comme il s'affiche ;
        les lignes trouvées restent filtrées par les droits sur wms.pallet.lot."""
        positive = Domain.NEGATIVE_OPERATORS.get(operator, operator)
        if positive.endswith("like") and not value and "=" not in positive:
            return Domain.FALSE if positive != operator else Domain.TRUE
        domain = Domain("lot_id", "any!", Domain("name", positive, value)) | Domain(
            "pallet_id.name", positive, value
        )
        return ~domain if positive != operator else domain

    @api.model_create_multi
    def create(self, vals_list):
        # Un défaut de contexte remplit le champ hors des valeurs : il compte.
        context_defaults = {
            key[len("default_"):]
            for key in self.env.context
            if key.startswith("default_")
        }
        self._check_announcement_write(set().union(context_defaults, *vals_list))
        for vals in vals_list:
            # Une ligne naît pleine, comme la palette qui la porte.
            if not vals.get("residual_carton_qty"):
                vals["residual_carton_qty"] = vals.get("carton_qty", 1)
        lines = super().create(vals_list)
        # Après création : un défaut de contexte peut aussi poser la palette.
        lines._wms_check_pallet_company(lines.pallet_id)
        lines.pallet_id._wms_schedule_lot_sum_check()
        lines._post_traceability_line_changes({})
        return lines

    def _check_announcement_write(self, field_names):
        """L'annonce ne s'écrit que par le serveur (confirmation du listing) :
        une remise à zéro au contrôle la rend telle quelle à la ligne."""
        if not self.env.su and _ANNOUNCED_FIELDS & set(field_names):
            raise AccessError(_("The announcement of a pallet lot is server-managed."))

    def _wms_check_pallet_company(self, pallets):
        """Une ligne ne passe que sur une palette d'une société où l'utilisateur
        travaille : la règle des sociétés ne filtre qu'avant l'écriture."""
        if self.env.su:
            return
        # sudo : la palette visée peut être hors de portée de l'utilisateur ;
        # seule sa société est lue.
        if pallets.sudo().company_id - self.env.companies:
            raise AccessError(
                _("This pallet belongs to a company you are not allowed to work in.")
            )

    def _traceability_line_values(self):
        return {
            line.id: (
                line.pallet_id,
                line.lot_id.display_name or False,
                line.expiry_date,
            )
            for line in self
        }

    @api.model
    def _traceability_change_events(self, before, after):
        """Yield per-pallet audit events, including moves between pallets."""
        empty = (self.env["wms.pallet"], False, False)
        for line_id in before.keys() | after.keys():
            old_pallet, old_lot, old_expiry = before.get(line_id, empty)
            new_pallet, new_lot, new_expiry = after.get(line_id, empty)
            if old_pallet == new_pallet:
                yield (
                    line_id,
                    new_pallet,
                    old_lot,
                    old_expiry,
                    new_lot,
                    new_expiry,
                )
            else:
                yield (line_id, old_pallet, old_lot, old_expiry, False, False)
                yield (line_id, new_pallet, False, False, new_lot, new_expiry)

    def _post_traceability_line_changes(self, before, after=None):
        """Post each line's lot/DLC before and after values to chatter."""
        after = self._traceability_line_values() if after is None else after
        for (
            line_id,
            pallet,
            from_lot,
            from_expiry,
            to_lot,
            to_expiry,
        ) in self._traceability_change_events(before, after):
            if not pallet or (from_lot, from_expiry) == (
                to_lot,
                to_expiry,
            ):
                continue
            pallet.with_context(
                wms_traceability_audit_token=_TRACEABILITY_AUDIT_TOKEN
            ).message_post(
                body=_(
                    "Traceability line %(line)s updated: lot "
                    "%(old_lot)s -> %(new_lot)s; expiry date "
                    "%(old_expiry)s -> %(new_expiry)s.",
                    line=line_id,
                    old_lot=from_lot or _("Empty"),
                    new_lot=to_lot or _("Empty"),
                    old_expiry=fields.Date.to_string(from_expiry)
                    or _("Empty"),
                    new_expiry=fields.Date.to_string(to_expiry)
                    or _("Empty"),
                ),
                subtype_xmlid="wms_pallet.mt_pallet_traceability_audit",
            )

    @api.constrains("residual_carton_qty", "carton_qty")
    def _check_residual_within_carton_qty(self):
        for line in self:
            if line.residual_carton_qty > line.carton_qty:
                raise ValidationError(
                    _(
                        "Le reste d'une ligne de lot ne peut pas dépasser sa "
                        "quantité initiale (%(residual)s > %(total)s).",
                        residual=line.residual_carton_qty,
                        total=line.carton_qty,
                    )
                )

    def write(self, vals):
        """Rendre la main à la palette pour le contrôle de somme.

        La contrainte vit sur la palette : posée sur la ligne, elle se
        déclencherait après **chaque** ligne d'une imputation multi-lignes et
        refuserait un état intermédiaire pourtant transitoire.

        La version précédente inhibait le contrôle pendant l'imputation, au
        moyen d'une clé de contexte `wms_imputation` — publique, sans ACL, donc
        posable par n'importe quel appelant pour laisser les lignes diverger du
        total en toute impunité. On ne l'inhibe plus : on la **diffère**. Le
        contrôle est enregistré dans `cr.precommit` et joué une fois, au flush,
        quand l'imputation est complète (cf. `wms.pallet._wms_schedule_lot_sum_check`).
        """
        self._check_announcement_write(vals.keys())
        if "pallet_id" in vals:
            self._wms_check_pallet_company(self.env["wms.pallet"].browse(vals["pallet_id"]))
        pallets = self.pallet_id
        traceability_changed = bool(
            {"lot_id", "expiry_date", "pallet_id"} & vals.keys()
        )
        before = (
            self._traceability_line_values() if traceability_changed else {}
        )
        result = super().write(vals)
        if "residual_carton_qty" in vals or "pallet_id" in vals:
            (pallets | self.pallet_id)._wms_schedule_lot_sum_check()
        if traceability_changed:
            self._post_traceability_line_changes(before)
        return result

    def unlink(self):
        """Supprimer une ligne non vide déséquilibre la somme, donc se refuse.

        Ni `write` ni le décorateur `@api.constrains` de la palette ne couvrent
        ce chemin : aucune écriture n'a lieu sur `wms.pallet`. La vérification
        différée, elle, le couvre — d'où la capture des palettes avant l'appel
        à `super()`, après quoi `self.pallet_id` n'existe plus.
        """
        pallets = self.pallet_id
        before = self._traceability_line_values()
        result = super().unlink()
        self._post_traceability_line_changes(before, after={})
        pallets._wms_schedule_lot_sum_check()
        return result
    product_id = fields.Many2one(related="pallet_id.product_id", store=True)
    owner_id = fields.Many2one(related="pallet_id.owner_id", store=True)

    @api.constrains("lot_id", "pallet_id")
    def _check_lot_matches_pallet_product(self):
        """A lot of another article would silently create a multi-article pallet.

        The rules forbid multi-client and multi-article pallets outright; only
        multi-lot is tolerated. Guarding here keeps the tolerance from becoming
        a loophole.
        """
        for line in self:
            if not line.lot_id or not line.pallet_id.product_id:
                continue
            if line.lot_id.product_id != line.pallet_id.product_id:
                raise ValidationError(
                    _(
                        "Lot %(lot)s belongs to article %(lot_product)s but pallet "
                        "%(pallet)s carries %(pallet_product)s. A pallet holds one "
                        "article only.",
                        lot=line.lot_id.name,
                        lot_product=line.lot_id.product_id.display_name,
                        pallet=line.pallet_id.name or _("(new)"),
                        pallet_product=line.pallet_id.product_id.display_name,
                    )
                )
