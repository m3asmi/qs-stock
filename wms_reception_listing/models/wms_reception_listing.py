# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import logging
import math

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, LockError, UserError
from odoo.tools import float_round
from psycopg2 import IntegrityError

from .limits import check_file_size
from .security import SERVER_GUARD, SERVER_GUARD_CONTEXT_KEY, has_server_guard

_logger = logging.getLogger(__name__)


class WmsReceptionListing(models.Model):
    """Import du Listing client.

    Une réception prévisionnelle se construit en deux temps : l'analyse
    qualifie chaque ligne du fichier sans rien créer ; la confirmation
    matérialise les palettes et la réception. L'import est **partiel par
    conception** (INV-051) : les lignes valides sont importées même si
    d'autres sont rejetées, et le rapport d'import compte les deux.
    """

    _name = "wms.reception.listing"
    _description = "Reception Listing"
    _order = "id desc"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _rec_name = "name"

    name = fields.Char(
        required=True,
        readonly=True,
        copy=False,
        index=True,
        default=lambda self: _("New"),
    )
    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client (Owner)",
        required=True,
        index=True,
        check_company=False,
    )
    filename = fields.Char(string="Filename")
    raw_file = fields.Binary(
        string="Original File",
        readonly=True,
        attachment=True,
        help="Fichier d'origine attaché pour traçabilité.",
    )
    import_datetime = fields.Datetime(
        string="Import Date/Time",
        default=fields.Datetime.now,
        required=True,
        readonly=True,
    )
    user_id = fields.Many2one(
        comodel_name="res.users",
        string="Imported By",
        default=lambda self: self.env.user,
        required=True,
        readonly=True,
    )
    state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("analyzed", "Analyzed"),
            ("confirmed", "Confirmed"),
            ("cancelled", "Cancelled"),
        ],
        default="draft",
        required=True,
        index=True,
        # Posé par le serveur seul : un formulaire neuf ne doit pas l'envoyer,
        # sans quoi la garde de ``create`` refuse « Nouveau ».
        readonly=True,
    )
    picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Reception Picking",
        readonly=True,
        copy=False,
        check_company=True,
    )
    wms_split_delivery = fields.Boolean(
        string="Split Delivery",
        help="Le client livre cette annonce en plusieurs camions : à la "
        "validation, ce qui n'est pas arrivé reste attendu dans un reliquat. "
        "Sinon, la réception se clôt sur ce qui a été compté et l'écart est "
        "consigné sur la fiche de contrôle.",
    )
    line_ids = fields.One2many(
        comodel_name="wms.reception.listing.line",
        inverse_name="listing_id",
        string="Lines",
    )
    # Les lignes à corriger, montrées d'abord : même relation, filtrée.
    rejected_line_ids = fields.One2many(
        comodel_name="wms.reception.listing.line",
        inverse_name="listing_id",
        string="Lines to Correct",
        domain=[("state", "=", "rejected")],
    )
    # Rapport d'import. Les compteurs sont dérivés des lignes : tout
    # champ saisissable dériverait en une seconde vérité à maintenir.
    imported_count = fields.Integer(
        string="Imported",
        compute="_compute_report_counters",
        store=True,
    )
    rejected_count = fields.Integer(
        string="Rejected",
        compute="_compute_report_counters",
        store=True,
    )
    valid_count = fields.Integer(
        string="Valid (awaiting confirm)",
        compute="_compute_report_counters",
        store=True,
    )
    missing_data_count = fields.Integer(
        string="Missing Data",
        compute="_compute_report_counters",
        store=True,
    )
    duplicate_count = fields.Integer(
        string="Duplicates",
        compute="_compute_report_counters",
        store=True,
    )
    unknown_product_count = fields.Integer(
        string="Unknown Product",
        compute="_compute_report_counters",
        store=True,
    )
    inconsistent_count = fields.Integer(
        string="Inconsistent",
        compute="_compute_report_counters",
        store=True,
    )
    missing_dlc_count = fields.Integer(
        string="Missing DLC",
        compute="_compute_report_counters",
        store=True,
    )
    missing_lot_count = fields.Integer(
        string="Missing Lot",
        compute="_compute_report_counters",
        store=True,
    )
    pallet_count = fields.Integer(
        string="Pallets Created",
        compute="_compute_pallet_count",
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        default=lambda self: self.env.company,
        required=True,
        index=True,
        check_company=True,
    )

    _name_uniq = models.Constraint(
        "unique(name)",
        "A reception listing reference must be unique.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if {"state", "picking_id"}.intersection(vals) and not has_server_guard(self):
                raise AccessError(_("Listing state and reception picking are server-managed."))
            company = self.env["res.company"].browse(
                vals.get("company_id") or self.env.company.id
            )
            if company not in self.env.companies:
                raise AccessError(_("You cannot create a listing for another company."))
            # INV-055 : un appel direct ORM/RPC ne doit pas contourner la borne
            # de taille que l'assistant applique. Rien de créé via l'ORM direct
            # ne peut persister une pièce jointe plus grosse que le plafond.
            if vals.get("raw_file") or vals.get("filename"):
                check_file_size(self.env, vals.get("raw_file") or b"")
            if not vals.get("name") or vals["name"] == _("New"):
                vals["name"] = (
                    self.env["ir.sequence"].next_by_code("wms.reception.listing")
                    or _("New")
                )
        return super().create(vals_list)

    def write(self, vals):
        if {"state", "picking_id"}.intersection(vals) and not has_server_guard(self):
            raise AccessError(_("Listing transitions are server-managed."))
        locked_fields = {"owner_id", "company_id", "raw_file", "filename"}.intersection(vals)
        if locked_fields and self.filtered(lambda listing: listing.state != "draft"):
            raise AccessError(_("An analyzed reception listing cannot be altered."))
        # Un brouillon saisi à la main porte des lignes déjà qualifiées pour
        # ce client et cette société (clé de doublon, doublons déjà importés
        # chez ce client) : les changer laisserait des verdicts calculés pour
        # d'autres. Et un listing saisi ne reçoit pas de fichier après coup.
        filled = self.filtered("line_ids") if locked_fields else self.browse()
        if filled:
            raise AccessError(
                _(
                    "Reception listing %s already has lines: its client, company "
                    "and file can no longer be changed.",
                    ", ".join(filled.mapped("name")),
                )
            )
        # INV-055 : même borne que l'assistant, côté serveur, pour tout
        # write direct ORM/RPC d'un ``raw_file`` arbitraire. Une pièce jointe
        # hors plafond est refusée avant persistance, en état draft comme
        # ailleurs — le garde-fou ne dépend pas de l'état du listing.
        if "raw_file" in vals:
            check_file_size(self.env, vals.get("raw_file") or b"")
        if "company_id" in vals and self.env["res.company"].browse(
            vals["company_id"]
        ) not in self.env.companies:
            raise AccessError(_("You cannot move a listing to another company."))
        return super().write(vals)

    def _mark_analyzed(self):
        self.ensure_one()
        if self.state != "draft" or not has_server_guard(self):
            raise AccessError(_("Listing analysis must be performed by the import wizard."))
        return super(WmsReceptionListing, self).write({"state": "analyzed"})

    def _wms_announced_pallets(self, picking):
        """Les palettes encore annoncées pour cette réception.

        ``picking_id`` de la palette vient de ``wms_reception_valuation``, dont
        ce module ne dépend pas. Avec lui, toute palette brouillon de la
        réception, même sans ligne de listing (ajoutée au contrôle) ; sans
        lui, toute palette annoncée du listing.
        """
        self.ensure_one()
        pallet_model = self.env["wms.pallet"]
        if "picking_id" in pallet_model._fields:
            return pallet_model.search(
                [("picking_id", "=", picking.id), ("state", "=", "draft")]
            )
        return self.line_ids.pallet_id.filtered(lambda p: p.state == "draft")

    def _wms_reception_cancelled(self, picking):
        """Réception annulée (décision du 11 octobre 2026).

        Ses palettes annoncées sont annulées. Si aucune palette du listing n'a
        été reçue, le listing et ses lignes importées le sont aussi : les
        lignes quittent la clé de doublon et le client peut réannoncer la
        marchandise. Un reliquat annulé laisse le listing confirmé.

        Idempotent : appelée par chaque chemin d'annulation (mouvements,
        bouton), elle ne refait rien ni ne renote quand tout est déjà annulé.
        """
        self.ensure_one()
        if self.state == "cancelled":
            return
        guarded = self.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD})
        pallets = self._wms_announced_pallets(picking)
        received = self.line_ids.pallet_id.filtered(
            lambda p: p.state not in ("draft", "cancelled")
        )
        if received and not pallets:
            return
        pallets._wms_cancel_announced()
        names = ", ".join(pallets.mapped("name")) or "-"
        if received:
            body = _(
                "Reception %(picking)s was cancelled: its announced pallets are "
                "cancelled (%(pallets)s). The pallets already received are kept.",
                picking=picking.name,
                pallets=names,
            )
        else:
            guarded.line_ids.filtered(lambda line: line.state == "imported").write(
                {"state": "cancelled"}
            )
            guarded.write({"state": "cancelled"})
            body = _(
                "Reception %(picking)s was cancelled: this listing, its lines and "
                "its pallets are cancelled (%(pallets)s). The client can announce "
                "these goods again.",
                picking=picking.name,
                pallets=names,
            )
        self.message_post(body=body)

    def _wms_reception_closed_without(self, picking, pallets):
        """Réception close sans reliquat : les palettes annoncées absentes de
        la fiche de contrôle ne viendront plus, elles sont annulées."""
        self.ensure_one()
        pallets = pallets.filtered(lambda p: p.state == "draft")
        if not pallets:
            return
        pallets._wms_cancel_announced()
        self.message_post(
            body=_(
                "Reception %(picking)s was closed without backorder: the announced "
                "pallets that did not arrive are cancelled (%(pallets)s).",
                picking=picking.name,
                pallets=", ".join(pallets.mapped("name")),
            )
        )

    @api.depends("line_ids.state", "line_ids.missing_dlc", "line_ids.missing_lot",
                 "line_ids.rejection_reason")
    def _compute_report_counters(self):
        for listing in self:
            lines = listing.line_ids
            listing.imported_count = len(lines.filtered(lambda row: row.state == "imported"))
            listing.rejected_count = len(lines.filtered(lambda row: row.state == "rejected"))
            listing.valid_count = len(lines.filtered(lambda row: row.state == "valid"))
            # Raison préfixée par la catégorie lors du rejet (cf. wizard et
            # ``_check_valid_pallet_groups`` ci-dessous). Le préfixe est
            # toujours posé en dehors de ``_()`` — y compris pour
            # ``inconsistent:`` — précisément pour rester lisible par ce
            # compteur quelle que soit la langue active : une fois passé
            # par la traduction, un préfixe ne serait plus reconnaissable
            # (ex. « incohérent : » côté catalogue fr.po).
            listing.missing_data_count = len(
                lines.filtered(
                    lambda row: row.state == "rejected"
                    and (row.rejection_reason or "").startswith("missing:")
                )
            )
            listing.duplicate_count = len(
                lines.filtered(
                    lambda row: row.state == "rejected"
                    and (row.rejection_reason or "").startswith("duplicate:")
                )
            )
            listing.unknown_product_count = len(
                lines.filtered(
                    lambda row: row.state == "rejected"
                    and (row.rejection_reason or "").startswith("unknown_product:")
                )
            )
            listing.inconsistent_count = len(
                lines.filtered(
                    lambda row: row.state == "rejected"
                    and (row.rejection_reason or "").startswith("inconsistent:")
                )
            )
            listing.missing_dlc_count = len(
                lines.filtered(lambda row: row.state in ("valid", "imported") and row.missing_dlc)
            )
            listing.missing_lot_count = len(
                lines.filtered(lambda row: row.state in ("valid", "imported") and row.missing_lot)
            )

    def _compute_pallet_count(self):
        for listing in self:
            listing.pallet_count = len(
                listing.line_ids.filtered("pallet_id").mapped("pallet_id")
            )

    def _wms_lock_for_edit(self):
        """Verrouiller le listing le temps d'une étape, ou dire pourquoi.

        Import, requalification et confirmation lisent et réécrivent les
        mêmes lignes : le second arrivé est refusé. ``lock_for_update`` le dit
        par « Cannot grab a lock on records », illisible pour l'opérateur.
        """
        try:
            self.lock_for_update()
        except LockError as error:
            raise LockError(
                _(
                    "Reception listing %s is being modified by another user. "
                    "Please try again in a moment.",
                    ", ".join(self.mapped("name")),
                )
            ) from error

    def action_confirm(self):
        """Étape 2 du pipeline : matérialiser les palettes et la réception.

        Trois invariants à respecter ici :

        * INV-051 — ne créer que pour les lignes valides ; les rejetées
          restent consultables (cf. wizard : ``state`` n'est pas touché).
        * INV-053 — re-vérifier les doublons contre la base au moment de
          confirmer ; un autre listing a pu être confirmé entre-temps.
        * INV-054 — aucun engagement destructeur : un échec partiel laisse
          l'état du listing à ``analyzed`` pour correction.

        N'imprime rien (décision du 17 novembre 2026, tâche client 69, qui
        remplace celle du 8 octobre) : l'annonce peut encore changer à
        l'arrivée du camion. Les étiquettes s'impriment plus tard, à la
        demande, depuis la fiche de contrôle une fois l'arrivée vérifiée ou
        depuis le listing (``action_print_pallet_labels``). Les palettes se
        lisent sur les lignes (``line_ids.pallet_id``).
        """
        self._wms_lock_for_edit()
        for listing in self:
            listing._check_can_confirm()
            listing._confirm_listing()
        return False

    def action_requalify_rejected_lines(self):
        """Requalify corrected quarantined lines without recreating a listing."""
        self.ensure_one()
        self._wms_lock_for_edit()
        if self.state != "analyzed":
            raise UserError(
                _("Listing %s can only requalify rejected lines while it is analyzed.", self.name)
            )
        rejected_lines = self.line_ids.filtered(lambda line: line.state == "rejected")
        if not rejected_lines:
            raise UserError(_("Listing %s has no rejected line to requalify.", self.name))
        rejected_lines.with_context(
            **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
        )._requalify()
        self.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD})._check_valid_pallet_groups()
        return True

    def action_open_import_wizard(self):
        """Importer le fichier du client dans ce brouillon, et non à côté."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Import Reception Listing"),
            "res_model": "wms.reception.listing.import",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_owner_id": self.owner_id.id,
                "default_target_listing_id": self.id,
            },
        }

    def action_open_line_add_wizard(self):
        """Sans fichier, saisir une ligne à la main, qualifiée comme à l'import."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Add a Line"),
            "res_model": "wms.reception.listing.line.add",
            "view_mode": "form",
            "target": "new",
            "context": {"default_listing_id": self.id},
        }

    def action_finish_manual_entry(self):
        """Terminer la saisie à la main, comme se termine la lecture d'un fichier.

        Les palettes partagées sont contrôlées sur l'ensemble des lignes
        (INV-064), puis le listing passe en analysé : les lignes rejetées
        suivent le chemin de correction et de requalification de l'import.
        """
        self.ensure_one()
        # Bouton public, donc appelable en RPC : seul qui peut modifier le
        # listing termine sa saisie, pas la finance qui le lit.
        self.check_access("write")
        self._wms_lock_for_edit()
        if self.state != "draft":
            raise UserError(
                _("Listing %s is not a draft: its entry is already finished.", self.name)
            )
        if not self.line_ids:
            raise UserError(
                _("Listing %s has no line: add a line before finishing the entry.", self.name)
            )
        guarded = self.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD})
        guarded._check_valid_pallet_groups()
        guarded._mark_analyzed()
        return True

    def action_open_reception(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "res_model": "stock.picking",
            "res_id": self.picking_id.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_open_pallets(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Pallets"),
            "res_model": "wms.pallet",
            "view_mode": "list,form",
            "domain": [("id", "in", self.line_ids.pallet_id.ids)],
        }

    def action_print_pallet_labels(self):
        """Imprimer les étiquettes des palettes du listing, la plus profonde
        d'abord. Bouton public : il ne demande que de lire le listing."""
        self.check_access("read")
        return self.line_ids.pallet_id._wms_action_print_labels()

    def action_open_rejected_lines(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Lines to Correct"),
            "res_model": "wms.reception.listing.line",
            "view_mode": "list,form",
            "domain": [("listing_id", "=", self.id), ("state", "=", "rejected")],
        }

    def action_download_import_sample(self):
        """Télécharger le classeur exemple de l'import, à côté du bouton d'import."""
        return {
            "type": "ir.actions.act_url",
            "url": "/wms_reception_listing/static/sample/exemple_listing_reception.xlsx",
            "target": "self",
        }

    def action_open_import_report(self):
        """Open report lines in a top-level list, where Odoo's native export is available."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Import Report"),
            "res_model": "wms.reception.listing.line",
            "view_mode": "list,form",
            "domain": [("listing_id", "=", self.id)],
            "context": {"default_listing_id": self.id},
        }

    def _check_can_confirm(self):
        self.ensure_one()
        if self.state != "analyzed":
            raise UserError(
                _(
                    "Listing %s cannot be confirmed: state is %s, expected 'analyzed'.",
                    self.name,
                    self.state,
                )
            )
        if not self.line_ids.filtered(lambda row: row.state == "valid"):
            raise UserError(_("Listing %s has no valid line to import.", self.name))

    def _wms_check_line_references(self, lines):
        """Décision (b) du 17/11 : une variante sans référence interne ne sert
        pas (CDC v3 §12.1). Une ligne qualifiée avant que son article ne la
        perde, ou avant la règle, ne matérialise rien : refus avant toute
        création, une fois pour le listing."""
        missing = lines.product_id._wms_missing_reference_for_use(self.company_id)
        if missing:
            raise UserError(
                _(
                    "Listing %(name)s uses articles without an internal reference: "
                    "%(products)s. Set their internal reference on the article first.",
                    name=self.name,
                    products=", ".join(missing.mapped("display_name")),
                )
            )

    def _confirm_listing(self):
        """Crée les palettes, la réception, attache le fichier d'origine.

        Tenu hors de ``action_confirm`` pour rester testable en isolation :
        les tests peuvent fabriquer un listing analysé puis appeler cette
        méthode directement, sans dépendre d'un appel ORM complet.
        """
        self.ensure_one()
        # Lines are immutable once valid, but repeat the group safety check at
        # the materialisation boundary to protect against trusted server flows.
        self._check_valid_pallet_groups()
        valid_lines = self.line_ids.filtered(lambda row: row.state == "valid")
        self._wms_check_line_references(valid_lines)
        valid_lines._lock_duplicate_keys()
        # Re-vérification des doublons (INV-053) — un autre listing a pu
        # être confirmé pendant que celui-ci attendait.
        conflicts = valid_lines._check_db_duplicates(self.owner_id)
        if conflicts:
            for line, rejection in conflicts:
                line.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
                    {"state": "rejected", **rejection}
                )
            valid_lines -= self.env["wms.reception.listing.line"].browse(
                [line.id for line, rejection in conflicts]
            )
        # Raising here would roll the quarantine back and lose the import report.
        if not valid_lines:
            return self.env["wms.pallet"]

        try:
            with self.env.cr.savepoint():
                return self._materialize_listing(valid_lines)
        except IntegrityError:
            conflicts = valid_lines._check_db_duplicates(self.owner_id)
            for line, rejection in conflicts:
                line.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
                    {"state": "rejected", **rejection}
                )
            if conflicts:
                remaining_lines = self.line_ids.filtered(
                    lambda line: line.state == "valid"
                )
                if remaining_lines:
                    return self._materialize_listing(remaining_lines)
                return self.env["wms.pallet"]
            raise UserError(_("A concurrent confirmation was detected. Please retry."))

    def _materialize_listing(self, valid_lines):
        """Create material records after duplicate locks and checks succeeded."""
        self.ensure_one()
        # Regroupement par (pallet_ref, product_id). Lignes sans pallet_ref
        # partagent une palette par ligne : la fusion multi-lots ne
        # s'applique qu'aux lignes qui se déclarent du même colis.
        groups = self._group_valid_lines_for_pallets(valid_lines)
        created_pallets = self._materialize_pallet_groups(groups)
        self._finalize_materialization()
        return created_pallets

    def _materialize_pallet_groups(self, groups):
        """Create the pallets and lot allocations for qualified line groups."""
        self.ensure_one()
        company = self.company_id
        pallet_model = self.env["wms.pallet"].with_company(company)
        lot_model = self.env["wms.pallet.lot"].with_company(company)
        dimension = self.env.ref(
            "wms_pallet.pallet_dimension_euro", raise_if_not_found=False
        )
        if not dimension:
            dimension = self.env["wms.pallet.dimension"].search([], limit=1)
        # Read before the first lot of the listing is created.
        existing_lots = self._wms_existing_lots(
            self.env["wms.reception.listing.line"].union(groups)
        )
        created_pallets = pallet_model.browse()
        for group_lines in groups:
            created_pallets |= self._materialize_pallet_group(
                group_lines, pallet_model, lot_model, dimension, existing_lots
            )
        return created_pallets

    def _materialize_pallet_group(
        self, group_lines, pallet_model, lot_model, dimension, existing_lots=None
    ):
        """Create one pallet and the lot quantities represented by its lines."""
        self.ensure_one()
        head = group_lines[0]
        pallet = pallet_model.create(self._get_pallet_vals(head, group_lines, dimension))
        self._materialize_pallet_lots(group_lines, pallet, lot_model, existing_lots)
        return pallet

    def _get_pallet_vals(self, head, group_lines, dimension):
        """Build materialization values from a group; totals cover all its lines."""
        self.ensure_one()
        # Chaque ligne déclare la valeur et le poids de son propre contenu :
        # la palette en reçoit la somme, comme ses cartons et comme le poids
        # attendu par la fiche de contrôle. Des valeurs finies peuvent
        # dépasser le plus grand flottant une fois additionnées, ou ne plus
        # s'arrondir, la valeur à la devise, le poids à sa précision, comme la
        # palette les enregistre (1e308).
        Line = self.env["wms.reception.listing.line"]
        declared_value = sum(group_lines.mapped("declared_value"))
        currency = self.company_id.currency_id or self.env.company.currency_id
        if not Line._wms_is_roundable(declared_value, currency=currency):
            raise UserError(
                _("Pallet %s: the declared values of its lines add up to an invalid amount.")
                % (head.pallet_ref or head.client_ref)
            )
        weight = sum(group_lines.mapped("weight"))
        weight_digits = self.env["wms.pallet"]._fields["weight"].get_digits(self.env)
        if not math.isfinite(weight) or not Line._wms_is_roundable(
            weight, digits=weight_digits[1] if weight_digits else None
        ):
            raise UserError(
                _("Pallet %s: the weights of its lines add up to an invalid weight.")
                % (head.pallet_ref or head.client_ref)
            )
        vals = {
            "owner_id": self.owner_id.id,
            "product_id": head.product_id.id,
            "sanitary_category_id": head.product_id.wms_zone_category_id.id
            if head.product_id.wms_zone_category_id
            else False,
            "client_ref": head.client_ref or head.pallet_ref,
            "client_product_code": head.product_ref,
            "carton_qty": sum(group_lines.mapped("quantity")),
            "dimension_id": dimension.id if dimension else False,
            "weight": weight,
            "declared_value": declared_value,
            "production_date": head.production_date,
            "company_id": self.company_id.id,
        }
        unit_price = self._wms_pallet_unit_price(group_lines)
        # Le prix au kilo de la palette vient de la facturation 3PL
        # (wms_3pl_billing), dont la réception ne dépend pas : il ne passe que
        # si la palette le porte. Avec lui, la palette est en mode « Poids »,
        # quel que soit le mode par défaut du contexte.
        pallet_fields = self.env["wms.pallet"]._fields
        if unit_price and "unit_price_kg" in pallet_fields:
            vals["unit_price_kg"] = unit_price
            vals["valuation_mode"] = "weight"
            # La valeur que le mode « Poids » de la palette calcule de son
            # poids enregistré (arrondi à sa précision) fois le prix, arrondie
            # une fois à la devise : un recalcul ne la change pas. Chaque
            # ligne garde la sienne, calculée de son poids à elle : leur somme
            # peut s'en écarter de quelques centimes.
            weight_digits = pallet_fields["weight"].get_digits(self.env)
            stored_weight = (
                float_round(weight, precision_digits=weight_digits[1])
                if weight_digits
                else weight
            )
            value = self.env["wms.reception.listing.line"]._wms_declared_value_from_price(
                stored_weight, unit_price, self.company_id.currency_id
            )
            vals["declared_value"] = value if value is not None else 0.0
        elif "valuation_mode" in pallet_fields:
            # Sans prix commun, la palette n'a que la somme de ses lignes pour
            # valeur : en mode « Poids », quel que soit le contexte, elle
            # vaudrait zéro au premier recalcul.
            vals["valuation_mode"] = "declared_value"
        return vals

    @api.model
    def _wms_pallet_unit_price(self, group_lines):
        """Le prix au kilo commun aux lignes d'une palette, ou 0.

        Seulement quand chaque ligne a son poids et ce même prix : la valeur
        déclarée de la palette, somme de celles des lignes, est alors son
        poids fois ce prix. Sinon la palette garde la somme seule."""
        if any(line.weight <= 0 for line in group_lines):
            return 0.0
        return self._wms_announced_unit_price(group_lines)

    @api.model
    def _wms_announced_unit_price(self, group_lines):
        """Le prix au kilo que les lignes d'une palette annoncent toutes, ou
        0, quel que soit leur poids : celui que la fiche de contrôle affiche."""
        prices = set(group_lines.mapped("unit_price_kg"))
        if len(prices) != 1:
            return 0.0
        price = prices.pop()
        return price if price > 0 else 0.0

    def _materialize_pallet_lots(self, group_lines, pallet, lot_model, existing_lots=None):
        """Create aggregated lot allocations and mark their lines as imported.

        ``existing_lots``: the lots that existed before the listing created
        any (read here when not given).
        """
        self.ensure_one()
        if existing_lots is None:
            existing_lots = self._wms_existing_lots(group_lines)
        lot_quantities = {}
        for line in group_lines:
            # INV-052 permits unknown lot and DLC, but every imported source
            # line must still account for its pallet cartons.
            lot = self._get_or_create_lot(line)
            expiry_date = line.expiry_date
            # Un lot qui existait garde sa DLC, et la palette la porte : la
            # sortie FEFO lit celle du lot (décision de Rachid du 22/10/2026).
            # L'avertissement de la ligne est relu ici, sur le lot tel qu'il
            # est à la confirmation : il a pu naître ou changer de DLC depuis
            # l'analyse.
            warning = False
            if expiry_date and lot in existing_lots:
                warning = self._wms_lot_expiry_warning(lot, expiry_date)
                expiry_date = self._wms_lot_expiry_day(lot) or expiry_date
            # A client reference identifies a source line, not a lot.
            # Multiple refs can legitimately name the same lot on one pallet.
            lot_key = lot.id if lot else (False, line.id)
            lot_vals = lot_quantities.setdefault(
                lot_key,
                {
                    "pallet_id": pallet.id,
                    "lot_id": lot.id if lot else False,
                    "expiry_date": expiry_date,
                    "carton_qty": 0,
                },
            )
            # Une ligne sans DLC ne prive pas le lot de la palette de celle
            # d'une ligne suivante (celle du lot quand il existait) : le
            # contrôle reprendrait sinon la DLC du listing.
            if not lot_vals["expiry_date"]:
                lot_vals["expiry_date"] = expiry_date
            lot_vals["carton_qty"] += line.quantity
            line.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
                {"state": "imported", "pallet_id": pallet.id, "wms_warning": warning}
            )
        vals_list = list(lot_quantities.values())
        allocations = lot_model.create(vals_list)
        # Chaque ligne de lot garde son annonce : une remise à zéro au
        # contrôle la lui rend, même après qu'un comptage l'a réécrite.
        # Réservée au serveur (wms.pallet.lot), d'où sudo.
        for allocation, vals in zip(allocations, vals_list):
            allocation.sudo().write(
                {
                    "announced_lot_id": vals["lot_id"],
                    "announced_expiry_date": vals["expiry_date"],
                    "announced_carton_qty": vals["carton_qty"],
                }
            )

    def _finalize_materialization(self):
        """Create the forecast receipt, copy the source file to it, and confirm."""
        self.ensure_one()
        # Réception prévisionnelle : brouillon entrant, sans mouvement de stock
        # (la création des palettes se suffit ; TASK-062 liera le contrôle
        # physique au moment de l'arrivée du camion).
        picking = self._create_incoming_picking()
        # Chaque palette connaît sa réception dès maintenant, et non plus
        # seulement à la validation du contrôle physique. Le champ appartient
        # à wms_reception_valuation, dont ce module ne dépend pas.
        pallets = self.line_ids.pallet_id
        if "picking_id" in pallets._fields:
            pallets._wms_link_reception(picking)
        self._create_expected_moves(picking, pallets)
        self._attach_raw_file_to_picking(picking)
        self.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
            {"state": "confirmed", "picking_id": picking.id}
        )

    def _attach_raw_file_to_picking(self, picking):
        """Attach a copy of the original file to the reception.

        Rule: « le document d'origine est attaché à la réception ». The
        listing keeps its own file (« Fichier d'origine »): a binary field is
        read on its own model only (``res_model``/``res_field``/``res_id``).
        The reception gets a plain attachment (no ``res_field``), listed with
        its attachments and readable by whoever reads the reception.
        """
        self.ensure_one()
        attachment = self.env["ir.attachment"].search(
            [
                ("res_model", "=", self._name),
                ("res_id", "=", self.id),
                ("res_field", "=", "raw_file"),
                ("type", "=", "binary"),
            ],
            limit=1,
        )
        if not attachment:
            return self.env["ir.attachment"]
        return attachment.copy(
            {
                "name": self.filename or attachment.name,
                "res_model": "stock.picking",
                "res_id": picking.id,
                "res_field": False,
            }
        )

    @api.model
    def _wms_restore_moved_raw_files(self):
        """Give listings back the original file an older confirmation moved.

        Before 20.0.2.3.0, confirming moved the ``raw_file`` attachment to the
        reception and kept its ``res_field``: the listing lost its file and
        the reception could not show it. ``stock.picking`` has no
        ``raw_file`` field, so such an attachment can only come from that
        move. It goes back to its listing, and the reception gets its copy.
        A reception that is not the picking of exactly one listing, or a
        listing that has a file again, is left as it is and logged.
        Rerunnable: a restored attachment no longer matches.
        """
        attachment_model = self.env["ir.attachment"]
        moved = attachment_model.search(
            [
                ("res_model", "=", "stock.picking"),
                ("res_field", "=", "raw_file"),
                ("type", "=", "binary"),
            ]
        )
        if not moved:
            return self.browse()
        listings = self.search([("picking_id", "in", moved.mapped("res_id"))])
        listings_by_picking = {}
        for listing in listings:
            listings_by_picking.setdefault(listing.picking_id.id, []).append(listing)
        with_file = set(
            attachment_model.search(
                [
                    ("res_model", "=", self._name),
                    ("res_field", "=", "raw_file"),
                    ("res_id", "in", listings.ids),
                ]
            ).mapped("res_id")
        )
        restored = self.browse()
        for attachment in moved:
            owners = listings_by_picking.get(attachment.res_id, [])
            if len(owners) != 1 or owners[0].id in with_file:
                _logger.warning(
                    "wms_reception_listing: attachment %s of reception %s left "
                    "in place (%s listing(s) for it, or the listing has a file)",
                    attachment.id, attachment.res_id, len(owners),
                )
                continue
            listing = owners[0]
            attachment.write({"res_model": self._name, "res_id": listing.id})
            listing._attach_raw_file_to_picking(listing.picking_id)
            with_file.add(listing.id)
            restored |= listing
        return restored

    def _create_expected_moves(self, picking, pallets):
        """La réception montre ce qu'elle attend dès la confirmation.

        Un mouvement par (article, lot) porte la demande — les cartons
        annoncés, selon la convention 1 unité = 1 carton — et chaque palette
        reçoit son colis, créé ici. La réception reste un brouillon :
        ``wms_reception_valuation`` n'en permet la confirmation qu'avec une
        valeur déclarée, qu'un listing peut ne pas porter. Les lignes
        détaillées, une par palette dans son colis, naissent à la validation,
        alignées sur la fiche de contrôle (``wms_reception_control``).
        """
        self.ensure_one()
        pallets._wms_ensure_package()
        demand = {}
        for pallet in pallets:
            for allocation in pallet.lot_line_ids:
                lot = allocation.lot_id if pallet.product_id.tracking else False
                key = (pallet.product_id, lot)
                demand[key] = demand.get(key, 0) + allocation.carton_qty
        move_model = self.env["stock.move"].with_company(self.company_id)
        for (product, lot), quantity in demand.items():
            move_model.create(
                {
                    "picking_id": picking.id,
                    "product_id": product.id,
                    "wms_announced_lot_id": lot.id if lot else False,
                    "product_uom_qty": quantity,
                    "uom_id": product.uom_id.id,
                    "location_id": picking.location_id.id,
                    "location_dest_id": picking.location_dest_id.id,
                }
            )

    def _group_valid_lines_for_pallets(self, valid_lines):
        """Regroupe les lignes valides par (pallet_ref, product_id).

        Le tri à l'intérieur d'un groupe importe peu côté ORM : la
        contrainte d'unicité de lot (``wms.pallet._check_unique_lot_per_pallet``)
        ne déclenche que si deux lignes portent **le même** ``lot_id`` ; or
        une fusion multi-lots se définit justement par des lots distincts.
        Si le fichier présente deux lignes pour le même lot (autre que
        doublon au sens de l'INV-053), le contrôle se déclenche — c'est le
        comportement attendu.
        """
        groups_dict = {}
        orphan = []
        for line in valid_lines:
            key = (line.pallet_ref or "", line.product_id.id)
            if not line.pallet_ref:
                orphan.append(line)
            else:
                groups_dict.setdefault(key, []).append(line)
        Line = self.env["wms.reception.listing.line"]
        groups = [Line.browse([row.id for row in g]) for g in groups_dict.values()]
        for line in orphan:
            groups.append(Line.browse(line.id))
        return groups

    def _check_valid_pallet_groups(self):
        """Quarantine invalid same-pallet groups before any pallet is created."""
        self.ensure_one()
        Line = self.env["wms.reception.listing.line"]
        valid_lines = Line.search(
            [("listing_id", "=", self.id), ("state", "=", "valid")]
        )
        groups = {}
        for line in valid_lines:
            if line.pallet_ref:
                groups.setdefault(line.pallet_ref, Line)
                groups[line.pallet_ref] |= line
        accept_multi_lot = self.company_id.wms_accept_multi_lot_pallet
        for pallet_ref, group in groups.items():
            product_ids = group.mapped("product_id")
            declared_quantities = set(
                quantity for quantity in group.mapped("cartons_per_pallet") if quantity
            )
            # Un lot absent compte comme un lot distinct d'un lot nommé : la
            # palette donnerait deux affectations (cf. _materialize_pallet_lots).
            lot_names = set(line.lot_name or "" for line in group)
            if len(product_ids) > 1:
                # La clé porte le préfixe ``inconsistent:`` hors traduction :
                # le compteur ``inconsistent_count`` reconnaît la ligne dans
                # toutes les langues.
                rejection = Line._rejection_vals("pallet_several_products", pallet_ref)
            elif len(declared_quantities) > 1:
                rejection = Line._rejection_vals("pallet_conflicting_totals", pallet_ref)
            elif declared_quantities and sum(group.mapped("quantity")) != next(
                iter(declared_quantities)
            ):
                rejection = Line._rejection_vals(
                    "pallet_total_mismatch",
                    ref=pallet_ref,
                    total=sum(group.mapped("quantity")),
                    declared=next(iter(declared_quantities)),
                )
            elif len(lot_names) > 1 and not accept_multi_lot:
                # Décision du 11 octobre 2026 : réglage de la société du
                # listing. Testé en dernier : un groupe déjà incohérent garde
                # le motif qu'il portait avant ce réglage.
                rejection = Line._rejection_vals("pallet_several_lots", pallet_ref)
            else:
                continue
            group.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
                {"state": "rejected", **rejection}
            )

    def _get_or_create_lot(self, line):
        """Cherche un stock.lot par (name, product). Le crée si absent.

        L'autorisation de création tient à une règle métier : un lot peut être inconnu
        à la réception (ligne taguée ``Lot à compléter``). Ici on ne crée
        que lorsque le fichier en porte un : la création à partir d'un nom
        vide n'aurait pas de sens.

        Un lot retrouvé n'est jamais modifié : il garde sa DLC, et la palette
        porte celle-ci plutôt que celle du listing
        (``_materialize_pallet_lots``).
        """
        self.ensure_one()
        if not line.lot_name:
            return self.env["stock.lot"]
        lot = self._wms_find_lot(line.lot_name, line.product_id)
        if lot:
            return lot
        vals = {"name": line.lot_name, "product_id": line.product_id.id}
        product = line.product_id
        # Sans DLC, product_expiry date le lot du jour plus la durée de
        # l'article, et son FEFO trie sur cette date (removal_date). La DLC
        # du listing la remplace ; Odoo en déduit les autres dates. Ce module
        # ne dépend pas de product_expiry : le champ n'est posé que s'il
        # existe, et pour un article qui suit sa DLC, comme le fait Odoo.
        if (
            line.expiry_date
            and "use_expiration_date" in product._fields
            and product.use_expiration_date
        ):
            vals["expiration_date"] = fields.Datetime.to_datetime(line.expiry_date)
        return self.env["stock.lot"].with_company(self.company_id).create(vals)

    def _wms_find_lot(self, lot_name, product):
        """The existing lot of this name for this article, empty without one."""
        self.ensure_one()
        return self.env["stock.lot"].with_company(self.company_id).search(
            [
                ("name", "=", lot_name),
                ("product_id", "=", product.id),
                # Odoo 19 stock lots may be global (no company) even when
                # created in a company context. Reuse either scope so a
                # repeated source lot never creates a second lot identity.
                ("company_id", "in", [False, self.company_id.id]),
            ],
            limit=1,
        )

    def _wms_existing_lots(self, lines):
        """The lots the lines name that already exist (a superset, in one search)."""
        self.ensure_one()
        named = lines.filtered("lot_name")
        if not named:
            return self.env["stock.lot"]
        return self.env["stock.lot"].with_company(self.company_id).search(
            [
                ("name", "in", named.mapped("lot_name")),
                ("product_id", "in", named.product_id.ids),
                ("company_id", "in", [False, self.company_id.id]),
            ]
        )

    @api.model
    def _wms_lot_expiry_day(self, lot):
        """The expiry day of a lot, False without one.

        An import writes a file date at midnight UTC
        (``fields.Datetime.to_datetime``): the day is the date part, so a lot
        dated by an import reads back the day of its file.
        """
        if not lot or "expiration_date" not in lot._fields or not lot.expiration_date:
            return False
        return lot.expiration_date.date()

    @api.model
    def _wms_lot_expiry_warning(self, lot, file_date):
        """The warning of a line dated otherwise than its existing lot, else False."""
        lot_date = self._wms_lot_expiry_day(lot)
        if not file_date or not lot_date or lot_date == file_date:
            return False
        return _(
            "Lot %(lot)s already exists with expiry date %(lot_date)s, which it "
            "keeps; the file's expiry date %(file_date)s is not applied.",
            lot=lot.name,
            lot_date=fields.Date.to_string(lot_date),
            file_date=fields.Date.to_string(file_date),
        )

    def _create_incoming_picking(self):
        """Crée un brouillon entrant du fournisseur vers le stock.

        Aucun move n'est généré ici : la réception reste prévisionnelle
        jusqu'au contrôle physique de TASK-062. La création d'un picking
        en ``draft`` suffit à matérialiser le prévisionnel dans la
        navigation et à porter la pièce jointe.
        """
        self.ensure_one()
        company = self.company_id
        warehouse = self.env["stock.warehouse"].with_company(company).search(
            [("company_id", "=", company.id)], limit=1
        )
        picking_type = warehouse.in_type_id if warehouse else False
        if not picking_type or picking_type.company_id != company:
            raise UserError(
                _(
                    "No incoming picking type found for company %s. Configure a warehouse "
                    "before confirming a reception listing.",
                    company.display_name,
                )
            )
        values = {
            "picking_type_id": picking_type.id,
            "partner_id": self.owner_id.id,
            "origin": self.name,
            "company_id": self.company_id.id,
        }
        # Le cœur d'Odoo n'écrit `owner_id` sur les lignes de mouvement — et
        # de là sur les quants — que si le transfert le porte
        # (`stock_picking.py:1269-1271`). `partner_id` ne suffit pas : sans
        # `owner_id`, le stock reçu n'est rattaché à aucun client, et la
        # ségrégation multi-client par propriétaire ne s'applique tout
        # simplement pas au parcours normal de réception.
        #
        # Le champ n'est posé que s'il existe : ce module ne dépend pas de
        # celui qui l'ajoute, et une installation réduite doit rester
        # installable.
        if "owner_id" in self.env["stock.picking"]._fields:
            values["owner_id"] = self.owner_id.id
        return self.env["stock.picking"].with_company(company).create(values)
