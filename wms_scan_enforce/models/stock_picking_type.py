# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
import logging

from odoo import api, fields, models

_logger = logging.getLogger(__name__)

# Le prédicat unique : quels codes de type d'opération naissent armés. Les
# portes (create(), post_init_hook) l'appellent toutes ;
# aucune ne peut donc diverger des autres (TASK-104).
_WMS_SCAN_ARMED_CODES = ("outgoing",)
# Ce qui, écrit sur un type, peut le faire appliquer le scan bloquant.
_WMS_ARMING_KEYS = ("wms_scan_required", "company_id", "code")
# L'écriture englobante (société devenue 3PL) juge déjà l'armement. La valeur
# est un objet, comparé par ``is`` : un contexte venu du client (JSON) ne peut
# pas la porter (relecture 37).
WMS_ARMING_JUDGED = "wms_scan_arming_judged"
WMS_ARMING_JUDGED_TOKEN = object()


class StockPickingType(models.Model):
    _inherit = "stock.picking.type"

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

    wms_scan_point = fields.Selection(
        selection=[
            ("handler", "Manutentionnaire — une fois la palette identifiée"),
            ("receptionist", "Réceptionniste — à la sortie, avant chargement"),
            ("both", "Les deux points de contrôle"),
        ],
        string="Point de contrôle du scan",
        default="handler",
        required=True,
        help=(
            "Les deux stratégies de contrôle du scan. "
            "« Manutentionnaire » est le régime historique — les lignes "
            "doivent être scannées, sans confirmation supplémentaire. "
            "« Réceptionniste » exige en plus une confirmation explicite du "
            "point de sortie avant chargement. « Les deux » exige les deux "
            "confirmations, chacune horodatée et nominative. "
            "Sans effet tant que « Scan bloquant » est désactivé, et sur "
            "un type qui n'est pas de sortie."
        ),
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
        """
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

    def write(self, vals):
        """Un type de sortie qui devient appliqué (``_wms_scan_enforced``) passe
        par ``_wms_judge_arming``, comme dans l'écriture de la société
        (relectures 34 à 36, décision du lead du 04/11/2026)."""
        judged = self.env.context.get(WMS_ARMING_JUDGED) is WMS_ARMING_JUDGED_TOKEN
        if judged or not set(_WMS_ARMING_KEYS) & vals.keys():
            return super().write(vals)
        return self._wms_judge_arming(
            self, lambda: super(StockPickingType, self).write(vals)
        )

    @api.model
    def _wms_judge_arming(self, picking_types, write):
        """L'armement est le passage de « non appliqué » à « appliqué » : coché
        sur le type, société devenue 3PL, ou les deux. Les types de sortie qui
        le franchissent pendant ``write()`` passent par ``_wms_after_arming`` ;
        un refus annule l'écriture."""
        # Le code est lu des deux côtés : un type coché qui devient de sortie
        # s'arme aussi (relecture 38).
        def enforced_exit(picking_type):
            return picking_type.code == "outgoing" and picking_type._wms_scan_enforced()

        unenforced = picking_types.filtered(lambda picking_type: not enforced_exit(picking_type))
        if not unenforced:
            return write()
        with self.env.cr.savepoint():
            result = write()
            unenforced.filtered(enforced_exit)._wms_after_arming()
        return result

    def _wms_after_arming(self):
        """L'invariant ligne/mouvement tient dès l'armement du type, comme à
        celui d'un bon (relecture 35) ; puis les lignes « terminées » sans scan
        sont notées."""
        # Importé ici : ``stock_move_line`` dépend de ``stock_picking``.
        from .scan_mark_home import _check_on_its_move_transfer
        from .stock_move_line import line_note_values, post_forced_notes

        armed = self.filtered(
            lambda picking_type: picking_type.code == "outgoing"
            and picking_type._wms_scan_enforced()
        )
        if not armed:
            return
        pickings = self.env["stock.picking"].search(
            [("picking_type_id", "in", armed.ids), ("state", "not in", ("done", "cancel"))]
        )
        # Invariant de données, pas de droits : sous sudo aussi, car le passage
        # de la société en 3PL arme ses types sous sudo (décision du lead).
        _check_on_its_move_transfer(pickings.move_ids.move_line_ids)
        lines = pickings._wms_forced_unscanned_lines()
        post_forced_notes(
            self.env, [(line.picking_id, line_note_values(line)) for line in lines]
        )

    def action_barcode_scan(self):
        """Icône code-barres de la carte du type, dans l'application Code-barres.

        OCA ouvre un écran de scan rattaché au type, sans bon : aucune ligne
        attendue, et les gardes du scan bloquant, qui lisent le bon de l'écran,
        n'y voient rien (recette MKZ du 29 octobre 2026). Sur un type armé, la
        carte ouvre donc la liste des opérations prêtes du type, celle d'OCA,
        dont chaque carte ouvre l'écran de scan de son bon.
        """
        self.ensure_one()
        if self._wms_scan_enforced():
            return self._get_action(
                "stock_barcodes.stock_barcodes_action_picking_tree_ready"
            )
        return super().action_barcode_scan()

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
