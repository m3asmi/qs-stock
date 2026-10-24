# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, models
from odoo.exceptions import AccessError

# Les champs d'une ligne faite dont le changement fait réécrire les quants par
# le ``write`` du cœur (``triggers`` de ``stock.move.line.write``), ``quant_id``
# compris : il en recopie l'emplacement, le lot, le colis et le propriétaire.
# ``move_id`` et ``state`` aussi : l'état de la ligne est celui de son
# mouvement, stocké ; une ligne détachée ou remise en brouillon, qui n'est plus
# faite, se supprimerait. ``company_id`` enfin : passée dans une société qui
# n'est pas 3PL, la ligne sortirait de la garde, qui suit sa société.
_DONE_STOCK_FIELDS = frozenset(
    (
        "company_id",
        "move_id",
        "state",
        "location_id",
        "location_dest_id",
        "lot_id",
        "package_id",
        "result_package_id",
        "owner_id",
        "uom_id",
        "quant_id",
    )
)


class StockMoveLine(models.Model):
    """Une ligne de mouvement ne s'écrit que par un utilisateur du stock.

    Odoo donne à tout utilisateur interne la création, l'écriture et la
    suppression des lignes de mouvement. Un profil sans rôle de stock (ADV,
    qualité, comptabilité) changerait alors par appel direct la quantité d'une
    ligne faite (les quants suivent), un scan ou un lot (décision du 16 octobre
    2026). Les flux d'Odoo qui en créent pour d'autres utilisateurs tournent en
    sudo et ne sont pas touchés.

    Une ligne faite ne se corrige que par un responsable du stock (décision du
    18 octobre 2026). Odoo n'en ouvre la correction à l'écran qu'après
    « Déverrouiller », bouton du seul responsable, mais l'ORM ne vérifie ni le
    groupe ni le verrou : un opérateur y déplacerait du stock fait, sans scan
    ni contrôle de zone. La garde suit le cœur : le mouvement est fait, et le
    changement est l'un de ceux qui réécrivent les quants.

    Les deux règles ne valent que pour les lignes d'une société logistique 3PL
    (``res.company.wms_3pl``) : les autres sociétés de la base gardent les
    droits d'Odoo.
    """

    _inherit = "stock.move.line"

    def _wms_3pl_lines(self):
        """Les lignes qui touchent une société 3PL : la leur, ou celle d'un de
        leurs emplacements, dont le cœur réécrit les quants sans vérifier la
        cohérence des sociétés."""
        return self.filtered(
            lambda line: line.company_id.wms_3pl
            or line.location_id.company_id.wms_3pl
            or line.location_dest_id.company_id.wms_3pl
        )

    @api.model
    def _wms_companies_to_create(self, vals_list):
        """La société de chaque ``vals``, dans l'ordre où le cœur la fixe :
        celle de son mouvement, de son bon, la sienne, celle du contexte, ou
        la société courante."""
        env = self.sudo().env
        default = env["res.company"].browse(
            self.env.context.get("default_company_id")
        ) or self.env.company
        companies = env["res.company"]
        for vals in vals_list:
            company = env["stock.move"].browse(vals.get("move_id")).company_id
            if not company:
                company = env["stock.picking"].browse(vals.get("picking_id")).company_id
            if not company:
                company = env["res.company"].browse(vals.get("company_id"))
            companies |= company or default
        return companies | self._wms_location_companies(vals_list)

    @api.model
    def _wms_location_companies(self, vals_list):
        """Les sociétés des emplacements que désignent les valeurs : le cœur
        y réserve ou y réécrit les quants quelle que soit la société de la
        ligne."""
        locations = self.sudo().env["stock.location"].browse(
            [
                vals[key]
                for vals in vals_list
                for key in ("location_id", "location_dest_id")
                if vals.get(key)
            ]
        )
        return locations.company_id

    def _wms_check_stock_user(self, companies=None):
        if companies is None:
            lines = self.sudo()
            companies = (
                lines.company_id
                | lines.location_id.company_id
                | lines.location_dest_id.company_id
            )
        if (
            any(company.wms_3pl for company in companies)
            and not self.env.su
            and not self.env.user.has_group("stock.group_stock_user")
        ):
            raise AccessError(
                self.env._("Only a stock user can create, change or delete a move line.")
            )

    def _wms_may_correct_done(self):
        return self.env.su or self.env.user.has_group("stock.group_stock_manager")

    def _wms_done_correction_error(self):
        return AccessError(
            self.env._("Only a stock manager can correct the stock of a done move.")
        )

    def _wms_check_done_correction(self, vals):
        if self._wms_may_correct_done():
            return
        # Rattachée à un mouvement fait, une ligne entrerait dans l'historique
        # sans que le stock bouge : ``move_id`` ne réécrit pas les quants.
        if vals.get("move_id"):
            move = self.env["stock.move"].browse(vals["move_id"])
            if move.state == "done" and move.company_id.wms_3pl:
                raise self._wms_done_correction_error()
        done = self.filtered(lambda line: line.move_id.state == "done")
        # Une ligne faite d'une autre société qui touche un emplacement 3PL,
        # avant ou après l'écriture, réécrirait les quants de la société 3PL.
        # Un quant ou un colis désigné y mène aussi : le cœur en recopie
        # l'emplacement (``_copy_quant_info``).
        env = self.sudo().env
        locations = (
            env["stock.location"].browse(
                [vals[key] for key in ("location_id", "location_dest_id") if vals.get(key)]
            )
            | env["stock.quant"].browse(vals.get("quant_id")).location_id
            | env["stock.package"]
            .browse([vals[key] for key in ("package_id", "result_package_id") if vals.get(key)])
            .location_id
        )
        if not done or not (
            done._wms_3pl_lines()
            or any(company.wms_3pl for company in locations.company_id)
            or env["res.company"].browse(vals.get("company_id")).wms_3pl
        ):
            return
        if _DONE_STOCK_FIELDS.intersection(vals) or (
            "quantity" in vals
            and any(
                not line.uom_id.is_zero(line.quantity - vals["quantity"])
                for line in done
            )
        ):
            raise self._wms_done_correction_error()
        # Elle garde aussi son bon, comme son mouvement : déplacée, elle
        # quitterait l'historique du bon de son mouvement (décision du
        # 18 octobre 2026). Le cœur ne change le bon que de lignes pas encore
        # faites (reliquat, rattachement à un mouvement).
        if "picking_id" in vals and any(
            line.picking_id.id != (vals["picking_id"] or False) for line in done
        ):
            raise AccessError(
                self.env._(
                    "Only a stock manager can move a done move line to "
                    "another transfer."
                )
            )

    @api.model_create_multi
    def create(self, vals_list):
        # Avant le cœur, qui refuserait sinon avec son propre message : la
        # société que désignent les valeurs, à défaut la société courante.
        self._wms_check_stock_user(self._wms_companies_to_create(vals_list))
        lines = super().create(vals_list)
        # Jugé sur les lignes créées : leur société, et le mouvement fait qui
        # peut venir de ``vals``, d'un ``default_move_id`` du contexte, ou être
        # créé par le cœur pour une ligne posée sur un bon fait. L'erreur
        # annule la transaction, quants compris.
        lines._wms_check_stock_user()
        if not self._wms_may_correct_done() and lines._wms_3pl_lines().filtered(
            lambda line: line.move_id.state == "done"
        ):
            raise self._wms_done_correction_error()
        return lines

    def write(self, vals):
        # La société d'arrivée aussi : passée dans une société 3PL, la ligne
        # entrerait dans la garde sans l'avoir subie.
        lines = self.sudo()
        self._wms_check_stock_user(
            lines.company_id
            | lines.location_id.company_id
            | lines.location_dest_id.company_id
            | self.env["res.company"].browse(vals.get("company_id"))
            | self._wms_location_companies([vals])
        )
        self._wms_check_done_correction(vals)
        return super().write(vals)

    def unlink(self):
        self._wms_check_stock_user()
        return super().unlink()
