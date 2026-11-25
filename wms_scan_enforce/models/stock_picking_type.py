# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
import logging

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

_logger = logging.getLogger(__name__)

# Le prédicat unique : quels codes de type d'opération naissent armés. Les
# portes (create(), post_init_hook) l'appellent toutes ;
# aucune ne peut donc diverger des autres (TASK-104).
_WMS_SCAN_ARMED_CODES = ("outgoing",)

# Groupe d'options code-barres d'OCA par code de type d'opération : le menu de
# scan ne liste que les types qui en ont un. Posé à la création d'un type
# (create()) et sur les types existants à l'installation (post_init_hook).
_CODE_TO_OPTION_GROUP = {
    "incoming": "stock_barcodes.stock_barcodes_option_group_picking_in",
    "outgoing": "stock_barcodes.stock_barcodes_option_group_picking_out",
    "internal": "stock_barcodes.stock_barcodes_option_group_picking_internal",
}


class StockPickingType(models.Model):
    _inherit = "stock.picking.type"

    wms_alternative_approval = fields.Boolean(
        string="Alternative Pallet Approval",
        default=False,
        help="On a 3PL outgoing transfer, an alternative whole pallet needs a "
             "coordinator's approval before it can be counted.",
    )

    def write(self, vals):
        if (
            "wms_alternative_approval" in vals
            and not self.env.su
            and not self.env.user.has_group("stock.group_stock_manager")
        ):
            raise AccessError(_("Only a stock manager can change the alternative pallet policy."))
        for picking_type in self:
            if (
                vals.get("wms_alternative_approval", picking_type.wms_alternative_approval)
                and not vals.get("wms_scan_required", picking_type.wms_scan_required)
            ):
                raise UserError(_(
                    "Alternative pallet approval requires blocking scan on this operation type."
                ))
        if vals.get("wms_scan_required") is False:
            active = self.env["stock.move"].search([
                ("picking_type_id", "in", self.ids),
                ("state", "not in", ("done", "cancel")),
            ])
            if any(active.mapped("wms_alternative_plan_snapshot")):
                raise UserError(_(
                    "Blocking scan must stay enabled while planned pallets remain open."
                ))
        if vals.get("wms_alternative_approval"):
            enabling = self.filtered(
                lambda picking_type: not picking_type.wms_alternative_approval
                and picking_type.code == "outgoing"
                and picking_type.company_id.wms_3pl
            )
            if enabling:
                self.env["stock.move"].search([
                    ("picking_type_id", "in", enabling.ids),
                    ("picking_id.picking_type_code", "=", "outgoing"),
                    ("picking_id.company_id.wms_3pl", "=", True),
                    ("state", "not in", ("done", "cancel")),
                ])._wms_bind_alternative_plan()
        return super().write(vals)

    wms_scan_required = fields.Boolean(
        string="Scan bloquant",
        default=False,
        help=(
            "Sortie : si activé, la validation de ce type d'opération est "
            "impossible tant que toutes les lignes de mouvement n'ont pas été "
            "scannées (barcode_scan_state != pending). "
            "Rangement (type interne ou réception) : si activé, chaque ligne "
            "doit porter une palette, et la palette puis l'emplacement de "
            "destination doivent avoir été scannés sur l'écran de scan ; une "
            "ligne dont l'emplacement ou la palette a changé depuis le scan "
            "est refusée. À la réception, la palette est le colis de "
            "destination : le groupe d'options de l'écran doit lire le colis "
            "de destination et l'emplacement de destination. "
            "ARMÉ PAR DÉFAUT sur les types de sortie d'une société logistique "
            "3PL seulement : un nouveau type d'opération de sortie, "
            "l'installation du module et le passage de la société en 3PL "
            "arment automatiquement le blocage ; hors société 3PL, il est sans "
            "effet ; un type interne ou de "
            "réception s'arme à la main. Un responsable d'entrepôt peut décocher "
            "cette case à tout "
            "moment, depuis la fiche du type d'opération, pour rouvrir la "
            "validation sans scan."
        ),
    )

    wms_swap_approval_required = fields.Boolean(
        string="Approve pallet changes",
        help="Outgoing type under blocking scan, 3PL company: a pallet taken at scan instead of "
        "the reserved one waits for the approval of a holder of \"Loading discrepancy: "
        "accept\" before the exit is validated.",
    )

    wms_exit_control_required = fields.Boolean(
        string="Exit control",
        help="Outgoing type under blocking scan, 3PL company: once every line is scanned, the "
        "exit waits for \"Controlled\" by a holder of \"Loading discrepancy: accept\" who scanned "
        "none of its lines. Any change to its lines after the control voids it.",
    )

    wms_barcode_ready_list = fields.Boolean(
        string="Code-barres : liste des opérations prêtes",
        compute="_compute_wms_barcode_ready_list",
        help=(
            "Type interne ou de réception d'une société 3PL au groupe d'options "
            "guidé : l'icône code-barres de sa carte ouvre la liste de ses "
            "opérations prêtes, et son bouton « Nouveau » est caché."
        ),
    )

    wms_has_resumable_deliveries = fields.Boolean(
        string="Has deliveries to resume",
        compute="_compute_wms_has_resumable_deliveries",
    )

    def _wms_resumable_pickings(self):
        self.ensure_one()
        pickings = self.env["stock.picking"]
        if (
            self.code != "outgoing"
            or self.company_id not in self.env.companies
            or not self.env.user.has_group("stock.group_stock_user")
        ):
            return pickings
        assigned = pickings.search([
            ("picking_type_id", "=", self.id),
            ("user_id", "=", self.env.user.id),
            ("state", "in", ("confirmed", "assigned", "waiting")),
        ])
        return assigned.filtered(lambda picking: picking._wms_resume_actions())

    def _compute_wms_has_resumable_deliveries(self):
        for picking_type in self:
            picking_type.wms_has_resumable_deliveries = bool(
                picking_type._wms_resumable_pickings()
            )

    @api.depends("code", "company_id.wms_3pl", "barcode_option_group_id.barcode_guided_mode")
    def _compute_wms_barcode_ready_list(self):
        for picking_type in self:
            picking_type.wms_barcode_ready_list = bool(
                picking_type.code in ("internal", "incoming")
                and picking_type.company_id.wms_3pl
                and picking_type.barcode_option_group_id.barcode_guided_mode == "guided"
            )

    @api.model_create_multi
    def create(self, vals_list):
        """Un type de sortie naît armé, sauf volonté explicite du créateur.

        Le code lu est le code **résolu**, jamais celui supposé depuis
        ``vals`` : ``super()`` d'abord, puis armement sur les enregistrements
        créés. Lire ``vals["code"]`` avant ``super()`` manquerait
        ``with_context(default_code="outgoing").create({...})``, puisque
        ``default_get`` ne résout les clés ``default_*`` du contexte qu'à
        l'intérieur de ``create`` — le type naîtrait désarmé, en silence
        (TASK-104, D-résolu). INV-003 : une valeur explicite, y compris
        ``False``, l'emporte toujours.

        Un type de réception, de sortie ou interne créé sans groupe d'options
        code-barres reçoit celui d'OCA pour son code. Le groupe est posé dans
        les valeurs, avant ``super()``, jamais écrit après : un groupe donné par
        le créateur (valeurs, y compris ``False``, ou ``default_*`` du contexte),
        comme celui qu'une couche client met dans les valeurs de création des
        types d'un entrepôt, reste.
        """
        if not self.env.su and not self.env.user.has_group("stock.group_stock_manager"):
            for vals in vals_list:
                if vals.get("wms_alternative_approval"):
                    raise AccessError(
                        _("Only a stock manager can change the alternative pallet policy.")
                    )
                # Neither a context default nor ir.default can enable the policy.
                vals["wms_alternative_approval"] = False
        defaults = self.default_get([
            "wms_alternative_approval", "wms_scan_required",
        ])
        for vals in vals_list:
            if (
                vals.get("wms_alternative_approval", defaults.get("wms_alternative_approval"))
                and not vals.get("wms_scan_required", defaults.get("wms_scan_required"))
            ):
                raise UserError(_(
                    "Alternative pallet approval requires blocking scan on this operation type."
                ))
        self._wms_fill_default_option_group(vals_list)
        records = super().create(vals_list)
        # Une valeur posée par le contexte (`default_wms_scan_required`) n'apparaît
        # jamais dans `vals` : `default_get` la résout à l'intérieur de `create`.
        # Ne regarder que `vals` recouvrirait donc une volonté explicite — la
        # symétrie exacte du piège que ce `create()` évite pour `code`.
        context_default = "default_wms_scan_required" in self.env.context
        to_arm = records.browse()
        for record, vals in zip(records, vals_list):
            if context_default or "wms_scan_required" in vals:
                continue
            if record.code in _WMS_SCAN_ARMED_CODES and record.company_id.wms_3pl:
                to_arm |= record
        if to_arm:
            to_arm.write({"wms_scan_required": True})
        return records

    @api.model
    def _wms_fill_default_option_group(self, vals_list):
        """Pose dans ``vals_list`` le groupe d'OCA du code de chaque type qui
        n'en donne aucun. Le code absent des valeurs est celui que ``create``
        résoudra : ``default_code`` du contexte, sinon le défaut du champ."""
        if "default_barcode_option_group_id" in self.env.context:
            return
        default_code = None
        for vals in vals_list:
            if "barcode_option_group_id" in vals:
                continue
            if "code" in vals:
                code = vals["code"]
            else:
                if default_code is None:
                    default_code = self.default_get(["code"]).get("code")
                code = default_code
            xmlid = _CODE_TO_OPTION_GROUP.get(code)
            group = xmlid and self.env.ref(xmlid, raise_if_not_found=False)
            if group:
                vals["barcode_option_group_id"] = group.id

    def action_barcode_scan(self):
        """Icône code-barres de la carte du type, dans l'application Code-barres.

        OCA ouvre un écran de scan rattaché au type, sans bon : aucune ligne
        attendue, et les gardes du scan bloquant, qui lisent le bon de l'écran,
        n'y voient rien (recette MKZ du 29 octobre 2026). Sur un type armé, la
        carte ouvre donc la liste des opérations prêtes du type, celle d'OCA,
        dont chaque carte ouvre l'écran de scan de son bon. De même sur un type
        interne ou de réception au groupe d'options guidé, armé ou non : aucune
        palette ne se scanne sur l'écran d'un type sans bon.
        """
        self.ensure_one()
        if self._wms_scan_enforced() or self.wms_barcode_ready_list:
            return self._get_action(
                "stock_barcodes.stock_barcodes_action_picking_tree_ready"
            )
        return super().action_barcode_scan()

    def action_wms_resumable_deliveries(self):
        self.ensure_one()
        action = self._get_action(
            "stock_barcodes.stock_barcodes_action_picking_tree_ready"
        )
        view = self.env.ref("wms_scan_enforce.view_picking_kanban_wms_resume")
        title = self.env._("My deliveries to resume")
        action.update({
            "name": title,
            "display_name": title,
            "view_id": view.id,
            "views": [(view.id, "kanban")],
            "domain": [
                ("picking_type_id", "=", self.id),
                ("user_id", "=", self.env.user.id),
                ("wms_resume_available", "in", [True]),
            ],
            "context": {"contact_display": "partner_address", "create": False},
        })
        return action

    @api.model
    def _wms_arm_outgoing_scan(self, companies=None):
        """Armer idempotemment les types de sortie qui ne le sont pas.

        `@api.model` : la méthode cherche globalement et ignore le contenu de
        `self` — appelée sur un recordset non vide elle armerait quand même
        tous les types de sortie, ce que la décoration rend explicite.

        Seulement dans les sociétés logistiques 3PL (``res.company.wms_3pl``),
        ou parmi elles dans ``companies`` : les autres sociétés valident leurs
        sorties comme dans Odoo.

        Appelé par le ``post_init_hook`` (installation) et quand une société
        devient 3PL ; le parc déjà déployé l'a été par une migration retirée au
        renommage des modules, consultable dans l'historique.
        """
        domain = [
            ("code", "in", list(_WMS_SCAN_ARMED_CODES)),
            ("wms_scan_required", "=", False),
            ("company_id.wms_3pl", "=", True),
        ]
        if companies is not None:
            domain.append(("company_id", "in", companies.ids))
        # Archivés compris : réactivé, un type reviendrait désarmé.
        unarmed = self.with_context(active_test=False).search(domain)
        if unarmed:
            unarmed.write({"wms_scan_required": True})
            _logger.info(
                "wms_scan_enforce: armed 'Scan bloquant' on %d "
                "picking type(s): %s",
                len(unarmed),
                ", ".join(unarmed.mapped("display_name")),
            )
        return unarmed

    def _wms_scan_enforced(self):
        """Le scan bloquant vaut sur ce type : armé, dans une société 3PL, comme
        pour la garde de validation des bons."""
        self.ensure_one()
        return self.wms_scan_required and self.company_id.wms_3pl

    def _wms_swap_approval_enforced(self):
        """Policy on where the swap reason applies: outgoing, blocking scan, 3PL."""
        self.ensure_one()
        return self.wms_swap_approval_required and self.code == "outgoing" and (
            self._wms_scan_enforced()
        )

    def _wms_exit_control_enforced(self):
        """Where the exit control applies: outgoing, blocking scan, 3PL."""
        self.ensure_one()
        return self.wms_exit_control_required and self.code == "outgoing" and (
            self._wms_scan_enforced()
        )
