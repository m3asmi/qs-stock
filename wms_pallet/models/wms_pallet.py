# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

"""Pallet reference data used by Lot to complete and Expiry date to complete."""

from collections import defaultdict
from datetime import date

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

# Capacité serveur d'annuler une palette : un objet, qu'un contexte venu du
# RPC (JSON) ne peut pas forger. Seul ``_wms_cancel_announced`` la donne.
_CANCEL_CAPABILITY = object()
_CANCEL_CONTEXT_KEY = "_wms_pallet_cancel_capability"
# Même principe pour la quarantaine : posée et levée par le serveur seul.
_QUARANTINE_CAPABILITY = object()
_QUARANTINE_CONTEXT_KEY = "_wms_pallet_quarantine_capability"
# Et pour l'état d'une palette reçue : seuls les flux de stock du serveur la
# rangent (réception, stock initial : ``_wms_store_received``) et la font passer
# de « rangée » à « épuisée » et retour (décompte de ses cartons,
# ``_apply_open_state``).
_STOCK_STATE_CAPABILITY = object()
_STOCK_STATE_CONTEXT_KEY = "_wms_pallet_stock_state_capability"
# États d'une palette reçue.
_RECEIVED_STATES = ("stored", "shipped", "depleted")

# Clé d'agrégation du contrôle de somme différé (M-5). Nommée d'après le module
# et la fonctionnalité, comme le recommande `odoo.tools.misc.Callbacks`.
_LOT_SUM_CHECK_KEY = "wms_pallet.lot_residual_sum"


def _wms_reusable_package_message(env, pallet=None):
    """Message unique des trois gardes de type de colis (wms.pallet,
    stock.package, stock.package.type)."""
    return env._(
        "Le colis %(package)s porte un type « réutilisable » : Odoo détache la "
        "marchandise d'un tel colis dès qu'il est déplacé en bloc, ce qui "
        "viderait la palette %(pallet)s de ses cartons sans aucun signal. Une "
        "palette de stockage doit reposer sur un type de colis jetable.",
        package=pallet.package_id.display_name if pallet else "",
        pallet=pallet.name if pallet else "",
    )


class WmsPallet(models.Model):
    """The pallet as a first-class logistics entity.

    Deliberately not a ``stock.quant`` extension: a quant splits and merges as
    moves happen, which the "unique reference of each pallet" rule forbids.
    Nor a ``stock.package`` extension: native packaging carries neither an
    exclusive owner, nor a declared value, nor an open state. The pallet is
    *attached* to a package (1-1) and derives its location from it.
    """

    _name = "wms.pallet"
    _description = "Pallet"
    _inherit = [
        "mail.thread",
        "mail.activity.mixin",
    ]
    _order = "name desc"
    _rec_name = "name"
    _check_company_auto = True

    name = fields.Char(
        string="Pallet Reference",
        required=True,
        readonly=True,
        copy=False,
        index=True,
        default=lambda self: _("New"),
    )
    barcode = fields.Char(copy=False, index=True)
    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Owner (Client)",
        required=True,
        index=True,
        # Le chatter garde l'ancien et le nouveau client d'une correction.
        tracking=True,
        help="Client owning the goods. One pallet belongs to exactly one "
        "client — several clients on a pallet is forbidden.",
    )
    client_ref = fields.Char(string="Client Reference")
    product_id = fields.Many2one(
        comodel_name="product.product",
        string="Article",
        required=True,
        index=True,
    )
    product_name = fields.Char(
        related="product_id.name", string="Designation", store=True
    )
    sanitary_category_id = fields.Many2one(
        comodel_name="wms.zone.category",
        string="Sanitary Category",
        index=True,
        help="ONSSA category driving chamber compatibility. Not required at "
        "ORM level until the ONSSA reference data is loaded.",
    )
    carton_qty = fields.Integer(string="Cartons", required=True, default=1)
    lot_line_ids = fields.One2many(
        comodel_name="wms.pallet.lot",
        inverse_name="pallet_id",
        string="Lots",
    )
    # Porte la condition du bandeau « palette multi-lot » de la fiche :
    # l'évaluateur d'expressions du client web ne connaît pas len().
    is_multi_lot = fields.Boolean(
        string="Multi-lot",
        compute="_compute_is_multi_lot",
    )
    lot_id = fields.Many2one(
        comodel_name="stock.lot",
        string="Call Lot",
        compute="_compute_lot_and_expiry",
        store=True,
        index=True,
        help="Lot bearing the nearest expiry date — the FEFO call lot. "
        "Computed from the lot lines, never entered directly.",
    )
    expiry_date = fields.Date(
        string="Nearest Expiry (DLC)",
        compute="_compute_lot_and_expiry",
        store=True,
        index=True,
    )
    reception_datetime = fields.Datetime(
        string="Reception Date/Time",
        required=True,
        default=fields.Datetime.now,
    )
    declared_value = fields.Monetary(
        string="Declared Value",
        currency_field="currency_id",
        help="Valeur de la marchandise déclarée par le client. Sert uniquement "
        "de base au calcul de la couverture du risque, jamais de coût de "
        "revient.",
    )
    # Celle de la société, seule devise de la facturation (mono-devise) : un
    # champ libre laisserait facturer une valeur en euros comme des dirhams.
    # Non stocké, il n'a pas de valeur propre qu'une écriture directe garderait.
    currency_id = fields.Many2one(
        comodel_name="res.currency",
        related="company_id.currency_id",
        readonly=True,
    )
    package_id = fields.Many2one(
        comodel_name="stock.package",
        string="Package",
        ondelete="restrict",
        index=True,
        copy=False,
        check_company=True,
    )
    location_id = fields.Many2one(
        related="package_id.location_id",
        string="Location",
        store=True,
        index=True,
    )
    state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("stored", "Stored"),
            ("shipped", "Shipped"),
            ("depleted", "Depleted"),
            # Annoncée, jamais reçue : sa réception est annulée ou close sans
            # elle (décision du 11 octobre 2026). Posé par le serveur seul.
            ("cancelled", "Cancelled"),
        ],
        default="draft",
        required=True,
        index=True,
    )
    # Décision du 11 octobre 2026 : une palette non conforme à la réception
    # entre en zone de quarantaine. Elle reste rangée (facturée, elle occupe
    # une position) mais n'est servie à aucune sortie.
    wms_quarantined = fields.Boolean(
        string="Quarantined",
        readonly=True,
        copy=False,
        index=True,
        help="Received non-conforming: the pallet stays in the quarantine "
        "zone and is not available for any outgoing flow.",
    )
    # ── Palette entamée ──────────────────────────────────
    residual_carton_qty = fields.Integer(
        string="Cartons restants",
        default=0,
        copy=False,
        help="Quantité de cartons encore présents sur la palette.",
    )
    is_open = fields.Boolean(
        string="Palette entamée",
        index=True,
        copy=False,
        help="Vrai lorsqu'une sortie partielle a entamé la palette sans la vider.",
    )
    open_since = fields.Datetime(
        string="Entamée le",
        copy=False,
        readonly=True,
        help="Horodatage de la première entame. Jamais réécrit.",
    )
    opened_by_id = fields.Many2one(
        comodel_name="res.users",
        string="Entamée par",
        copy=False,
        readonly=True,
        help="Auteur de la première entame. Jamais réécrit.",
    )
    # Lecture double palette/carton : « 9 palettes pleines + 1 entamée
    # de 52 cartons ». Non stockés — ils dérivent de residual_carton_qty, et
    # les stocker créerait une seconde vérité à maintenir.
    full_pallet_equivalent = fields.Integer(
        string="Palettes pleines",
        compute="_compute_dual_reading",
        help="1 lorsque la palette est pleine, 0 dès qu'elle est entamée ou vidée.",
    )
    total_carton_qty = fields.Integer(
        string="Cartons présents",
        compute="_compute_dual_reading",
        help="Cartons réellement présents, pour l'agrégat « N palettes = M cartons ».",
    )
    dimension_id = fields.Many2one(
        comodel_name="wms.pallet.dimension",
        string="Dimensions",
        required=True,
    )
    weight = fields.Float(string="Weight (kg)", digits="Stock Weight")
    production_date = fields.Date()
    client_product_code = fields.Char(string="Client Article Code")
    company_id = fields.Many2one(
        comodel_name="res.company",
        default=lambda self: self.env.company,
        required=True,
        index=True,
    )

    # Odoo 19 replaced the _sql_constraints list with models.Constraint
    # attributes; the list form is silently ignored, which would leave the
    # uniqueness of a pallet reference unenforced at database level.
    _name_uniq = models.Constraint(
        "unique(name)",
        "A pallet reference must be unique across the whole database.",
    )
    _barcode_uniq = models.Constraint(
        "unique(barcode)",
        "A pallet barcode must be unique — it is the field scanning relies on.",
    )
    _package_uniq = models.Constraint(
        "unique(package_id)",
        "A package can carry only one pallet.",
    )
    # Le plancher est en base : une quantité résiduelle négative n'est pas une
    # erreur de saisie mais une corruption d'inventaire, et rien ne doit pouvoir
    # l'écrire — pas même une écriture SQL directe (INV-006).
    _residual_carton_qty_non_negative = models.Constraint(
        "CHECK(residual_carton_qty >= 0)",
        "Le nombre de cartons restants ne peut pas être négatif.",
    )
    _carton_qty_positive = models.Constraint(
        "CHECK(carton_qty > 0)",
        "A pallet must hold at least one carton.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get("name") or vals["name"] == _("New"):
                vals["name"] = self.env["ir.sequence"].next_by_code("wms.pallet") or _(
                    "New"
                )
            # Une palette naît pleine : la quantité résiduelle par défaut est
            # sa capacité, sans quoi toute palette neuve serait comptée comme
            # vidée et disparaîtrait de la lecture double.
            if not vals.get("residual_carton_qty"):
                vals["residual_carton_qty"] = vals.get("carton_qty", 1)
        pallets = super().create(vals_list)
        # Après création : la société peut venir d'un défaut du contexte.
        for pallet, vals in zip(pallets, vals_list):
            if "currency_id" in vals:
                self._wms_check_currency_vals(vals["currency_id"], pallet.company_id)
        # Lu après création : l'état vient des valeurs ou d'un ``default_state``
        # du contexte, que le RPC peut aussi envoyer.
        if pallets.filtered(lambda p: p.state == "cancelled"):
            pallets._check_cancel_capability()
        received = pallets.filtered(lambda p: p.state in _RECEIVED_STATES)
        if received and not self._wms_may_set_received_state():
            # Créée rangée et antidatée, une palette serait facturée sans être
            # jamais arrivée ; créée expédiée, sans date de sortie.
            raise AccessError(
                _(
                    "Pallet %s: only its reception or a stock manager can create a "
                    "pallet that is already received.",
                    ", ".join(received.mapped("name")),
                )
            )
        if pallets.filtered("wms_quarantined"):
            pallets._check_quarantine_capability()
        pallets.filtered(lambda p: not p.barcode)._generate_pallet_barcode()
        # Le code-barres est la référence (décision du 12/11/2026). Lu sur la
        # palette créée, pas sur les valeurs reçues : un ``default_barcode`` du
        # contexte s'ajoute dans ``BaseModel.create``, après elles. Refusé à la
        # création seulement : une contrainte reprendrait les palettes anciennes
        # dont le code diffère, et l'écriture est déjà figée.
        relabelled = pallets.filtered(lambda p: p.barcode != p.name)
        if relabelled:
            raise ValidationError(
                _(
                    "A pallet's barcode is its reference: pallet %(pallet)s "
                    "cannot be created with the barcode %(barcode)s.",
                    pallet=relabelled[0].name,
                    barcode=relabelled[0].barcode,
                )
            )
        return pallets

    @api.model
    def _wms_check_currency_vals(self, currency_id, company):
        """Le champ lié n'a pas d'inverse : une autre devise écrite resterait
        en cache le temps de la transaction. Seule celle de la société passe."""
        if currency_id != company.currency_id.id:
            raise ValidationError(_("A pallet is always valued in its company's currency."))

    def _generate_pallet_barcode(self):
        """Derive the barcode from the reference.

        The reference is already unique and sequential, so reusing it keeps the
        barcode stable for the lifetime of the pallet — a scan made at reception
        must still resolve at shipping.
        """
        for pallet in self:
            pallet.barcode = pallet.name

    def _wms_ensure_package(self):
        """Give each pallet without a package its own, named after the pallet.

        The label prints the package name and the pallet scans its barcode,
        both the pallet reference: one method keeps them equal on every path
        (reception listing, reception control, initial stock import). A pallet
        that already has a package keeps it. The package company is computed
        from its quants, so none is passed here. Returns the new packages.
        """
        unpacked = self.filtered(lambda pallet: not pallet.package_id)
        packages = self.env["stock.package"].create(
            [{"name": pallet.name} for pallet in unpacked]
        )
        for pallet, package in zip(unpacked, packages, strict=True):
            pallet.package_id = package
        return packages

    @api.depends("residual_carton_qty", "carton_qty")
    def _compute_dual_reading(self):
        """Lecture double : lire le même stock en palettes et en cartons.

        Une palette entamée ne compte pour aucune palette pleine — c'est tout
        l'objet de l'exemple (« 9 palettes pleines + 1 entamée de 52 »).
        """
        for pallet in self:
            pallet.total_carton_qty = pallet.residual_carton_qty
            pallet.full_pallet_equivalent = (
                1
                if pallet.carton_qty
                and pallet.residual_carton_qty == pallet.carton_qty
                else 0
            )

    @api.constrains("residual_carton_qty", "carton_qty")
    def _check_residual_carton_qty(self):
        """INV-006 : 0 <= residual <= carton_qty.

        Le plancher est doublé par un CHECK en base ; ce contrôle-ci porte le
        plafond, qui dépend d'un autre champ et ne peut donc pas être exprimé
        par une contrainte de colonne.
        """
        for pallet in self:
            if pallet.residual_carton_qty > pallet.carton_qty:
                raise ValidationError(
                    _(
                        "La palette %(name)s ne peut pas contenir %(residual)s cartons "
                        "restants pour une capacité de %(total)s.",
                        name=pallet.name,
                        residual=pallet.residual_carton_qty,
                        total=pallet.carton_qty,
                    )
                )

    @api.constrains("declared_value", "weight")
    def _check_non_negative_value_and_weight(self):
        """La valeur déclarée assure la palette (couverture du risque) et le
        poids la valorise : ni l'une ni l'autre ne peut être négative ; zéro
        reste permis. Contrôle Python plutôt qu'un CHECK en base, pour ne pas
        bloquer la mise à jour d'une base qui en porterait déjà."""
        for pallet in self:
            if pallet.declared_value < 0:
                raise ValidationError(
                    _("Pallet %s: the declared value cannot be negative.", pallet.name)
                )
            if pallet.weight < 0:
                raise ValidationError(
                    _("Pallet %s: the weight cannot be negative.", pallet.name)
                )

    # Pas de chemin pointé ici : Odoo 19 rejette `lot_line_ids.residual_carton_qty`
    # dans @api.constrains (odoo/orm/models.py) et le journalise en WARNING à
    # chaque chargement. La couverture des écritures **enfant** (create / write /
    # unlink sur wms.pallet.lot) passe par la vérification différée enregistrée
    # dans `cr.precommit` par `wms.pallet.lot`, jamais par ce décorateur.
    @api.constrains("residual_carton_qty")
    def _check_lot_line_residual_sum(self):
        """Prolonge INV-064 : la somme des restes de lot égale celui de la palette.

        Le contrôle vit sur la palette et non sur la ligne : une imputation FEFO
        écrit plusieurs lignes en une fois, et une contrainte portée par la ligne
        se déclencherait après chacune, sur un état encore incomplet.

        Sans ce contrôle, l'imputation pourrait diverger du total de la palette
        sans aucun signal — or c'est ce total qui pilote la lecture double
        et, en aval, la facturation.
        """
        for pallet in self:
            if not pallet.lot_line_ids:
                continue
            total = sum(pallet.lot_line_ids.mapped("residual_carton_qty"))
            if total != pallet.residual_carton_qty:
                raise ValidationError(
                    _(
                        "Les lignes de lot de la palette %(name)s totalisent "
                        "%(lines)s cartons restants, contre %(pallet)s sur la "
                        "palette.",
                        name=pallet.name,
                        lines=total,
                        pallet=pallet.residual_carton_qty,
                    )
                )

    def _wms_schedule_lot_sum_check(self):
        """Différer le contrôle de somme à la fin de la transaction (M-5).

        Une imputation FEFO écrit plusieurs lignes de lot et le total de la
        palette dans la même opération ; contrôler après chaque ligne
        refuserait un état intermédiaire pourtant transitoire. La réponse
        d'origine — une clé de contexte `wms_imputation` inhibant le contrôle —
        était un contournement public : n'importe quel appelant pouvait la
        poser et laisser les lignes diverger du total. Ici la vérification
        n'est jamais inhibée, seulement repoussée au `flush`, ce qui rend
        INV-067 vrai à chaque point d'observation de la base sans qu'aucun
        mot-clé ne puisse le rouvrir.
        """
        pallets = self.exists()
        if not pallets:
            return
        data = self.env.cr.precommit.data
        if _LOT_SUM_CHECK_KEY not in data:
            data[_LOT_SUM_CHECK_KEY] = set()
            self.env.cr.precommit.add(pallets._wms_run_lot_sum_check)
        data[_LOT_SUM_CHECK_KEY].update(pallets.ids)

    def _wms_run_lot_sum_check(self):
        """Rappel `precommit` : vérifier les palettes touchées, une seule fois."""
        # Retirer la clé **avant** de vérifier : une levée ne doit pas laisser
        # la charge en attente, sinon le prochain flush relèverait la même
        # erreur sur une transaction déjà annulée.
        pallet_ids = self.env.cr.precommit.data.pop(_LOT_SUM_CHECK_KEY, ())
        pallets = self.env["wms.pallet"].browse(sorted(pallet_ids)).exists()
        pallets._check_lot_line_residual_sum()

    def _apply_open_state(self, residual, lot_commands=None, strict=True):
        """Poser l'état d'entame à partir d'une quantité résiduelle.

        Point unique par lequel passent le hook de mouvement et le recalcul
        manuel : deux chemins qui écriraient l'état séparément finiraient par
        diverger.

        Deux régimes, et il faut les distinguer (INV-006) :

        * `strict=True` — la quantité vient d'un mouvement. Un résiduel négatif
          signifie que le mouvement prétend prélever plus de cartons que la
          palette n'en porte : c'est le chemin d'erreur de FLOW-004, et il se
          refuse. Écrêter à zéro comme le faisait la version précédente avalait
          l'anomalie avant que le CHECK en base puisse la voir.
        * `strict=False` — la quantité vient du stock physique (action de
          recalcul). Le monde réel prime : on borne, on ne lève pas, sans quoi
          le filet de sécurité deviendrait lui-même un blocage.

        `open_since` et `opened_by_id` ne sont écrits qu'à la première entame
        (INV-008) : ce sont des traces d'audit, et les réécrire à chaque
        sortie effacerait le moment où la palette a réellement été ouverte.
        """
        self.ensure_one()
        if residual < 0:
            if strict:
                raise ValidationError(
                    _(
                        "La palette %(name)s ne porte plus que "
                        "%(available)s cartons : en sortir %(requested)s "
                        "est refusé.",
                        name=self.name,
                        available=max(0, self.residual_carton_qty),
                        requested=self.residual_carton_qty - residual,
                    )
                )
            residual = 0
        vals = {"residual_carton_qty": residual}
        # Les lignes de lot voyagent dans la **même** écriture que le total de
        # la palette. Écrites séparément, le contrôle de somme différé verrait
        # un état intermédiaire — lignes déjà décrémentées, total pas encore.
        if lot_commands:
            vals["lot_line_ids"] = lot_commands
        if residual == 0:
            vals.update({"is_open": False, "state": "depleted"})
        else:
            entamee = residual < self.carton_qty
            vals["is_open"] = entamee
            if self.state == "depleted":
                vals["state"] = "stored"
            if entamee and not self.open_since:
                vals["open_since"] = fields.Datetime.now()
                vals["opened_by_id"] = self.env.user.id
        # L'état suit ici le stock réel : l'opérateur qui fait le mouvement
        # le peut, sans pouvoir écrire cet état à la main.
        self.with_context(
            **{_STOCK_STATE_CONTEXT_KEY: _STOCK_STATE_CAPABILITY}
        ).write(vals)

    def _wms_physical_residual(self):
        """Cartons réellement présents dans le colis de la palette.

        Source unique de vérité de l'imputation depuis le cycle correctif 1 :
        le hook de mouvement et le recalcul manuel lisent tous deux ce chiffre,
        au lieu de décrémenter chacun de son côté. Deux conséquences
        structurelles : le rejeu d'un mouvement ne peut plus décompter deux
        fois (on repose une valeur absolue, on ne soustrait pas), et le
        lire-modifier-écrire non verrouillé de l'ancien hook disparaît.

        Le plafond `carton_qty` est posé ici parce qu'un quant supérieur à la
        capacité déclarée est une erreur de déclaration, pas une palette qui
        déborde. Le plancher n'est **pas** posé ici : un total négatif est le
        signal d'une sortie excédentaire, et `_apply_open_state` doit pouvoir
        le voir pour la refuser (INV-006).

        Seuls les cartons de l'article de la palette comptent : un autre
        article égaré dans le colis n'en est pas un carton.
        """
        self.ensure_one()
        quants = self.env["stock.quant"].search(
            [
                ("package_id", "=", self.package_id.id),
                ("product_id", "=", self.product_id.id),
                ("location_id.usage", "=", "internal"),
            ]
        )
        return min(int(sum(quants.mapped("quantity"))), self.carton_qty)

    def _wms_sync_from_quants(self, lot_hints=None, strict=True):
        """Réaligner la palette sur ses quants, dans les deux sens.

        `lot_hints` — `{lot_id: cartons}` — ne sert qu'à *orienter* l'imputation
        sur les lignes de lot lorsque le magasinier a désigné un lot à la
        sortie. Le total, lui, ne vient jamais des lignes de mouvement : il
        vient des quants.
        """
        self.ensure_one()
        if not self.package_id:
            return
        residual = self._wms_physical_residual()
        commands = self._wms_lot_line_commands(
            self.residual_carton_qty - residual, lot_hints=lot_hints
        )
        self._apply_open_state(residual, lot_commands=commands, strict=strict)

    def _recompute_open_state(self):
        """Filet de sécurité : réaligner l'entame sur le stock réel.

        Les ajustements d'inventaire et les retours hors mouvement ne passent
        par aucun hook ; sans ce recalcul, la palette resterait indéfiniment sur
        une quantité résiduelle périmée. C'est aussi le chemin de remédiation
        d'une palette dont l'état aurait déjà été corrompu en base : il doit
        donc converger sans jamais lever, d'où `strict=False`.

        Une palette annulée n'a jamais été reçue : elle garde son colis sans
        stock, et son état ne change plus. Le recalcul la laisse telle quelle,
        sans quoi il l'écrirait « épuisée » et la sélection entière échouerait.
        De même pour une palette annoncée, jamais reçue, dont le colis est
        encore vide : elle attend sa réception, elle n'est pas épuisée. Une
        palette reçue qu'un responsable a ramenée en brouillon, elle, suit son
        stock (``_wms_with_received_history``).
        """
        received_drafts = self._wms_with_received_history()
        for pallet in self:
            if not pallet.package_id or pallet.state == "cancelled":
                continue
            if (
                pallet.state == "draft"
                and pallet not in received_drafts
                and not pallet._wms_physical_residual()
            ):
                continue
            pallet._wms_sync_from_quants(strict=False)

    def _wms_lot_line_commands(self, delta, lot_hints=None):
        """Répartir un écart de résiduel sur les lignes de lot.

        `delta > 0` : des cartons sont partis, on impute en FEFO.
        `delta < 0` : des cartons sont revenus (retour, correction d'inventaire
        à la hausse, réparation d'une palette faussement vidée), on repose.
        Sans ce second sens, le recalcul écrivait le nouveau total de la palette
        sans toucher aux lignes et violait sa propre contrainte de somme.
        """
        self.ensure_one()
        if delta > 0:
            return self._impute_lot_lines(delta, lot_hints=lot_hints)
        if delta < 0:
            return self._restore_lot_lines(-delta)
        return []

    def _restore_lot_lines(self, cartons_in):
        """Reposer des cartons sur les lignes de lot — symétrique du FEFO.

        Ordre de remplissage : l'inverse **exact** de l'ordre de sortie, donc
        les lignes sans DLC d'abord puis les DLC décroissantes. C'est une
        décision métier, pas un détail d'implémentation : une sortie vide la
        DLC la plus proche en premier et déborde sur les suivantes, donc les
        dernières lignes entamées sont celles à DLC lointaine, et ce sont
        elles que le retour reconstitue en premier. Le résultat : un
        aller-retour sans mouvement intermédiaire restitue exactement l'état
        de départ.

        Une ligne ne dépasse jamais son `carton_qty` d'origine
        (`wms.pallet.lot._check_residual_within_carton_qty`), et une remontée
        supérieure à la capacité totale des lignes est bornée sans lever : le
        filet de sécurité ne doit jamais bloquer.
        """
        self.ensure_one()
        if cartons_in <= 0:
            return []
        lines = self.lot_line_ids.filtered(
            lambda line: line.residual_carton_qty < line.carton_qty
        )
        if not lines:
            return []
        ordered = lines.sorted(
            key=lambda line: (line.expiry_date is False, line.expiry_date or date.max),
            reverse=True,
        )
        remaining = cartons_in
        commands = []
        for line in ordered:
            if remaining <= 0:
                break
            given = min(line.carton_qty - line.residual_carton_qty, remaining)
            commands.append(
                (1, line.id, {"residual_carton_qty": line.residual_carton_qty + given})
            )
            remaining -= given
        return commands

    def _impute_lot_lines(self, cartons_out, lot_hints=None):
        """Imputer une sortie sur les lignes de lot, DLC la plus proche d'abord.

        La règle désigne « la DLC la plus proche » comme base des appels : une
        entame doit donc consommer le lot qui périme le plus tôt, et déborder
        sur le suivant si celui-ci ne suffit pas. Une ligne n'est jamais rendue
        négative — le débordement est explicite plutôt que subi.

        Sans ligne de lot (DLC inconnue à la réception), il n'y a rien à
        imputer et la palette suit le même chemin sans cas particulier.
        """
        self.ensure_one()
        if cartons_out <= 0:
            return []
        lines = self.lot_line_ids.filtered(lambda line: line.residual_carton_qty > 0)
        if not lines:
            return []
        remaining = cartons_out
        taken = defaultdict(int)
        # 1. Lots explicitement désignés à la sortie : le magasinier a tranché,
        #    le FEFO n'a pas à contredire une décision explicite.
        for lot_id, hinted in (lot_hints or {}).items():
            if remaining <= 0:
                break
            line = lines.filtered(lambda candidate, lot=lot_id: candidate.lot_id.id == lot)[:1]
            if not line:
                continue
            served = min(line.residual_carton_qty, hinted, remaining)
            if served <= 0:
                continue
            taken[line.id] += served
            remaining -= served
        # 2. Solde imputé en FEFO. Les lignes sans DLC passent en dernier : la
        #    règle en fait un état légitime, pas une date nulle qu'on pourrait
        #    trier comme la plus proche. Une ligne déjà servie à l'étape 1 peut
        #    encore absorber le débordement, mais jamais au-delà de son reste —
        #    d'où la comptabilité par ligne plutôt qu'une exclusion.
        ordered = lines.sorted(
            key=lambda line: (line.expiry_date is False, line.expiry_date or date.max)
        )
        for line in ordered:
            if remaining <= 0:
                break
            served = min(line.residual_carton_qty - taken[line.id], remaining)
            if served <= 0:
                continue
            taken[line.id] += served
            remaining -= served
        return [
            (
                1,
                line.id,
                {"residual_carton_qty": line.residual_carton_qty - taken[line.id]},
            )
            for line in lines
            if taken[line.id]
        ]

    @api.depends("lot_line_ids")
    def _compute_is_multi_lot(self):
        for pallet in self:
            pallet.is_multi_lot = len(pallet.lot_line_ids) > 1

    @api.depends(
        "lot_line_ids.expiry_date",
        "lot_line_ids.lot_id",
        "lot_line_ids.residual_carton_qty",
    )
    def _compute_lot_and_expiry(self):
        """Nearest expiry drives both fields — never a tie-break.

        Lines without an expiry are ignored for the date rather than treated as
        zero or as infinity: the rules make a missing DLC a legitimate, flagged state,
        not a sortable value. With no dated line and more than one lot, the call
        lot stays empty rather than picking one arbitrarily.
        """
        for pallet in self:
            # Une ligne épuisée ne pilote plus la DLC affichée : les cartons
            # qu'elle représentait ont quitté la palette, et continuer à
            # annoncer leur date ferait rappeler une marchandise absente.
            live = pallet.lot_line_ids.filtered(
                lambda line: line.residual_carton_qty > 0
            ) or pallet.lot_line_ids
            dated = live.filtered("expiry_date")
            if dated:
                nearest = min(dated, key=lambda line: line.expiry_date)
                pallet.expiry_date = nearest.expiry_date
                pallet.lot_id = nearest.lot_id
            else:
                pallet.expiry_date = False
                pallet.lot_id = live.lot_id if len(live) == 1 else False

    def write(self, vals):
        """Trois valeurs se figent après création : le code-barres et, dès le
        rangement, le propriétaire et l'article.

        Le code-barres est figé dès qu'il existe (INV-003).

        Toute la conception de `_generate_pallet_barcode` repose sur sa
        stabilité : un scan fait en réception doit encore résoudre à
        l'expédition. Un code-barres réécrit après impression de l'étiquette
        rend la palette introuvable au quai, sans aucun signal avant ce
        moment-là.
        """
        if "company_id" in vals:
            self._wms_check_company_write(vals["company_id"])
        if "currency_id" in vals:
            companies = (
                self.env["res.company"].browse(vals["company_id"])
                if "company_id" in vals
                else self.company_id
            )
            for company in companies:
                self._wms_check_currency_vals(vals["currency_id"], company)
        if "state" in vals:
            self._check_cancel_transition(vals["state"])
            if vals["state"] == "draft":
                self._wms_check_back_to_draft()
            else:
                self._wms_check_received_state_change(vals["state"])
        if "reception_datetime" in vals:
            self._wms_check_reception_datetime_write(vals["reception_datetime"])
        if "package_id" in vals:
            self._wms_check_package_write(vals["package_id"])
        if "wms_quarantined" in vals or (
            "package_id" in vals
            and self.filtered(
                lambda p: p.wms_quarantined and p.package_id.id != vals["package_id"]
            )
        ):
            # Changer de colis libérerait l'ancien, que la réservation
            # reprendrait : une palette en quarantaine garde le sien.
            self._check_quarantine_capability()
        if "carton_qty" in vals and "residual_carton_qty" not in vals:
            # Une palette jamais entamée reste pleine : sa quantité résiduelle
            # suit sa capacité. Sans cette reprise, corriger la capacité d'une
            # palette intacte la ferait apparaître entamée, et la somme de ses
            # lignes de lot ne correspondrait plus à son total.
            intact = self.filtered(
                lambda p: not p.is_open
                and p.state != "depleted"
                and p.residual_carton_qty == p.carton_qty
            )
            if intact and len(intact) == len(self):
                vals = dict(vals, residual_carton_qty=vals["carton_qty"])
        if "owner_id" in vals:
            # Le propriétaire est figé dès que la palette est rangée.
            # La ségrégation par client est le premier pilier du WMS : un
            # changement en stock ferait basculer la marchandise d'un client
            # dans le compte d'un autre, avec effet sur la facturation par
            # propriétaire et sur la couverture du risque. Le contrôle vit ici
            # et non dans un `constrains` parce qu'il porte sur la valeur
            # **précédente**, qu'une contrainte ne voit plus une fois écrite.
            # Le retour en brouillon qui le rouvre est réservé à un
            # responsable (``_wms_check_back_to_draft``).
            self._wms_check_received_history_write(vals["owner_id"], "owner_id")
            moved = self.filtered(
                lambda p: p.state != "draft" and p.owner_id.id != vals["owner_id"]
            )
            if moved:
                raise ValidationError(
                    _(
                        "Pallet %(pallet)s is not in draft: its owner cannot "
                        "change. A pallet belongs to exactly one client. "
                        "Move it back to draft to correct a data-entry error.",
                        pallet=", ".join(moved.mapped("name")),
                    )
                )
        if "product_id" in vals:
            # L'article se fige au même moment et pour la même raison que le
            # propriétaire (règle « 1 palette = 1 client + 1 article » pour
            # tout son cycle de vie, pas seulement à la création). Sans ce
            # garde-fou, l'article d'une palette rangée pouvait être réécrit
            # silencieusement : la marchandise en stock se retrouverait
            # étiquetée sous un autre article sans qu'aucun mouvement ne
            # l'ait justifié, faussant INV-002, la facturation par article
            # et la couverture du risque déclarée sur l'article d'origine.
            relabelled = self.filtered(
                lambda p: p.state != "draft" and p.product_id.id != vals["product_id"]
            )
            if relabelled:
                raise ValidationError(
                    _(
                        "Pallet %(pallet)s is not in draft: its article cannot "
                        "change. A pallet belongs to exactly one article. "
                        "Move it back to draft to correct a data-entry error.",
                        pallet=", ".join(relabelled.mapped("name")),
                    )
                )
        if "barcode" in vals:
            frozen = self.filtered(lambda p: p.barcode and p.barcode != vals["barcode"])
            if frozen:
                raise ValidationError(
                    _(
                        "The barcode of pallet %s cannot be changed: "
                        "labels are already printed and scanning relies "
                        "on it.",
                        ", ".join(frozen.mapped("name")),
                    )
                )
        return super().write(vals)

    def _check_cancel_transition(self, state):
        """Seule une palette annoncée s'annule, et une palette annulée le reste.

        Une palette reçue a du stock, des dates et peut-être une facture :
        l'annuler l'effacerait de l'assiette sans mouvement. Une palette
        annulée n'a jamais été reçue : la ranger de nouveau la ferait facturer.
        """
        if state == "cancelled":
            self._check_cancel_capability()
            refused = self.filtered(lambda p: p.state not in ("draft", "cancelled"))
            message = _(
                "Pallet %s has been received: only an announced pallet can be cancelled."
            )
        else:
            refused = self.filtered(lambda p: p.state == "cancelled")
            message = _("Pallet %s is cancelled: it cannot change state again.")
        if refused:
            raise ValidationError(message % ", ".join(refused.mapped("name")))

    def _wms_check_company_write(self, company_id):
        """Une palette ne passe que dans une société où l'utilisateur travaille.

        La règle des sociétés ne filtre qu'avant l'écriture : sans ce contrôle,
        une palette de A écrite avec la société B quitterait l'assiette
        facturable de A. Aucun flux du serveur ne change la société d'une
        palette ; le superutilisateur garde la main.
        """
        if self.env.su:
            return
        if self.env["res.company"].browse(company_id) not in self.env.companies:
            raise AccessError(
                _("You cannot move a pallet to a company you are not allowed to work in.")
            )

    def _wms_is_stock_manager(self):
        return self.env.su or self.env.user.has_group("stock.group_stock_manager")

    def _wms_check_back_to_draft(self):
        """Une palette reçue ne repasse en brouillon que par un responsable.

        Le brouillon rouvre le client et l'article (``write``) : un opérateur
        qui y ramènerait une palette rangée la ferait passer dans le stock et
        sur la facture d'un autre client. Aucun flux du serveur n'y ramène une
        palette reçue.
        """
        if self._wms_is_stock_manager():
            return
        received = self.filtered(lambda p: p.state not in ("draft", "cancelled"))
        if received:
            raise AccessError(
                _(
                    "Pallet %s has been received: only a stock manager can move "
                    "it back to draft to correct its client or article.",
                    ", ".join(received.mapped("name")),
                )
            )

    def _wms_may_set_received_state(self):
        """Un responsable du stock, ou un flux de stock du serveur muni de sa
        capacité (``_wms_store_received``, ``_apply_open_state``)."""
        return self._wms_is_stock_manager() or (
            self.env.context.get(_STOCK_STATE_CONTEXT_KEY) is _STOCK_STATE_CAPABILITY
        )

    def _wms_store_received(self, reception_datetime=None, pickings=None):
        """Ranger des palettes reçues : réservé aux flux du serveur, la
        validation de leur réception et le stock initial, qui le font au nom de
        l'opérateur. La date de réception, quand elle est donnée, fixe le mois
        où la facturation commence. Une palette déjà reçue avant ``pickings``,
        les réceptions validées, qu'un responsable a ramenée en brouillon,
        garde la sienne : seul un responsable la change
        (``_wms_check_received_history_write``)."""
        capable = self.with_context(
            **{_STOCK_STATE_CONTEXT_KEY: _STOCK_STATE_CAPABILITY}
        )
        vals = {"state": "stored"}
        if not reception_datetime:
            return capable.write(vals)
        history = capable._wms_with_received_history(exclude_pickings=pickings)
        (capable - history).write(dict(vals, reception_datetime=reception_datetime))
        return history.write(vals)

    def _wms_with_received_history(self, exclude_pickings=None):
        """Les palettes en brouillon déjà reçues une fois, qu'un responsable y a
        ramenées (``_wms_check_back_to_draft``) : un mouvement fait a posé ou
        pris de la marchandise dans leur colis. Une palette annoncée n'en a
        aucun avant la validation de sa réception ; les mouvements de
        ``exclude_pickings``, la réception en cours de validation, ne comptent
        pas."""
        drafts = self.filtered(lambda p: p.state == "draft" and p.package_id)
        if not drafts:
            return drafts
        package_ids = drafts.package_id.ids
        domain = [
            ("state", "=", "done"),
            "|",
            ("package_id", "in", package_ids),
            ("result_package_id", "in", package_ids),
        ]
        if exclude_pickings:
            domain += [
                "|",
                ("picking_id", "=", False),
                ("picking_id", "not in", exclude_pickings.ids),
            ]
        lines = self.env["stock.move.line"].sudo().search(domain)
        moved = set((lines.package_id | lines.result_package_id).ids)
        return drafts.filtered(lambda p: p.package_id.id in moved)

    def _wms_check_received_state_change(self, state):
        """L'état reçu d'une palette suit son stock, pas une saisie.

        Seuls les flux de stock du serveur la rangent (réception, stock
        initial) et la font passer de rangée à épuisée et retour (décompte de
        ses cartons). Un opérateur qui la créerait ou l'écrirait rangée
        (antidatée), expédiée ou épuisée la ferait facturer sans arrivée, ou
        la sortirait de la facture des mois suivants, sa marchandise toujours
        en place. Un responsable du stock garde la main.
        """
        if state not in _RECEIVED_STATES or self._wms_may_set_received_state():
            return
        changed = self.filtered(lambda p: p.state != state)
        if changed:
            raise AccessError(
                _(
                    "Pallet %s: only its stock moves or a stock manager can change "
                    "its state to received, shipped or depleted.",
                    ", ".join(changed.mapped("name")),
                )
            )

    def _wms_check_received_history_write(self, value, field_name):
        """Une palette reçue ramenée en brouillon garde son client et sa date
        de réception, sauf par un responsable : l'opérateur qui les réécrirait
        avant qu'elle soit rangée de nouveau la ferait passer sur la facture
        d'un autre client, ou au tarif d'un autre mois."""
        if self._wms_is_stock_manager():
            return
        if field_name == "reception_datetime":
            value = fields.Datetime.to_datetime(value)
            changed = self.filtered(lambda p: p.reception_datetime != value)
        else:
            changed = self.filtered(lambda p: p[field_name].id != value)
        reset = changed._wms_with_received_history()
        if reset:
            raise AccessError(
                _(
                    "Pallet %s has already been received: only a stock manager can "
                    "change its client or its reception date.",
                    ", ".join(reset.mapped("name")),
                )
            )

    def _wms_check_package_write(self, package_id):
        """Une palette reçue garde son colis, sauf par un responsable.

        Son état suit les quants de ce colis (``_recompute_open_state``) : la
        rattacher à un colis vide la ferait lire épuisée, sortie de la facture
        des mois suivants, sa marchandise restée dans l'ancien. Les flux du
        serveur ne posent le colis que sur une palette encore en brouillon
        (confirmation du listing, réception, stock initial). Une palette reçue
        ramenée en brouillon garde aussi son colis : détaché, il la ferait
        passer pour annoncée, client et date de réception rouverts à
        l'opérateur (``_wms_with_received_history``).
        """
        if self._wms_is_stock_manager():
            return
        package_id = package_id or False
        relinked = self.filtered(
            lambda p: p.state != "draft" and p.package_id.id != package_id
        )
        if not self._wms_may_set_received_state():
            relinked |= self._wms_with_received_history().filtered(
                lambda p: p.package_id.id != package_id
            )
        if relinked:
            raise AccessError(
                _(
                    "Pallet %s has been received: only a stock manager can change "
                    "its package.",
                    ", ".join(relinked.mapped("name")),
                )
            )

    def _wms_check_reception_datetime_write(self, value):
        """La date de réception d'une palette reçue ne change que par un
        responsable : elle fixe le mois où la facturation commence.

        Le flux de réception la pose au passage de « brouillon » à « rangée »
        (``wms_reception_control``) : la palette est encore en brouillon au
        moment de l'écriture, et le rangement (``_wms_store_received``) la
        pose au nom de l'opérateur qui valide la réception.
        """
        if self._wms_may_set_received_state():
            return
        self._wms_check_received_history_write(value, "reception_datetime")
        received_at = fields.Datetime.to_datetime(value)
        redated = self.filtered(
            lambda p: p.state != "draft" and p.reception_datetime != received_at
        )
        if redated:
            raise AccessError(
                _(
                    "Pallet %s has been received: only a stock manager can "
                    "change its reception date.",
                    ", ".join(redated.mapped("name")),
                )
            )

    def _check_cancel_capability(self):
        if self.env.context.get(_CANCEL_CONTEXT_KEY) is not _CANCEL_CAPABILITY:
            raise AccessError(
                _("A pallet is cancelled only by cancelling or closing its reception.")
            )

    def _wms_cancel_announced(self):
        """Annuler des palettes annoncées : réservé au serveur, suite d'une
        réception annulée ou close sans elles (décision du 11 octobre 2026)."""
        return self.with_context(**{_CANCEL_CONTEXT_KEY: _CANCEL_CAPABILITY}).write(
            {"state": "cancelled"}
        )

    def _check_quarantine_capability(self):
        if self.env.context.get(_QUARANTINE_CONTEXT_KEY) is not _QUARANTINE_CAPABILITY:
            raise AccessError(
                _(
                    "A pallet enters or leaves quarantine only through its reception, "
                    "its release or its validated return to its client."
                )
            )

    def _wms_set_quarantined(self, quarantined=True):
        """Mettre en quarantaine (ou l'en sortir) : réservé au serveur."""
        return self.with_context(
            **{_QUARANTINE_CONTEXT_KEY: _QUARANTINE_CAPABILITY}
        ).write({"wms_quarantined": quarantined})

    @api.constrains("package_id")
    def _check_package_is_not_reusable(self):
        """Une palette ne peut pas reposer sur un colis « réutilisable ».

        `stock.picking._check_entire_pack` ne repackage pas un colis dont le
        type porte `package_use = 'reusable'` : lorsqu'un tel colis est déplacé
        en bloc, Odoo synchronise les quants **sans colis** et la marchandise
        arrive à destination détachée. Les quants de la palette tombent alors
        réellement à zéro — aucune lecture, si fidèle soit-elle, ne peut
        reconstituer un lien que le modèle de données vient d'effacer. La seule
        correction possible est donc de refuser la configuration, au lieu de
        laisser un rangement ordinaire vider une palette sans le moindre
        signal.
        """
        for pallet in self:
            if pallet.package_id.package_type_id.package_use == "reusable":
                raise ValidationError(_wms_reusable_package_message(self.env, pallet))

    @api.constrains("state", "location_id")
    def _check_stored_has_location(self):
        for pallet in self:
            if pallet.state == "stored" and not pallet.location_id:
                raise ValidationError(
                    _(
                        "Pallet %s cannot be stored without a location. Attach it "
                        "to a package first.",
                        pallet.name,
                    )
                )

    @api.constrains("carton_qty", "lot_line_ids")
    def _check_lot_carton_total(self):
        """Line cartons must total the pallet cartons.

        A divergence would silently corrupt the open-pallet count of TASK-052
        and the billable stock, with no visible symptom.
        """
        for pallet in self:
            if not pallet.lot_line_ids:
                continue
            total = sum(pallet.lot_line_ids.mapped("carton_qty"))
            if total != pallet.carton_qty:
                raise ValidationError(
                    _(
                        "Pallet %(pallet)s declares %(pallet_qty)s cartons but its "
                        "lot lines total %(line_qty)s.",
                        pallet=pallet.name,
                        pallet_qty=pallet.carton_qty,
                        line_qty=total,
                    )
                )

    @api.constrains("lot_line_ids")
    def _check_unique_lot_per_pallet(self):
        for pallet in self:
            lots = pallet.lot_line_ids.filtered("lot_id").mapped("lot_id")
            if len(lots) != len(pallet.lot_line_ids.filtered("lot_id")):
                raise ValidationError(
                    _(
                        "Pallet %s declares the same lot twice. Merge the lines "
                        "instead.",
                        pallet.name,
                    )
                )

    def action_view_history(self):
        """Historique de la palette (CDC §3.3) : les mouvements de son colis.

        Un scan de rangement ou de sortie valide une ligne de mouvement du
        colis : il figure dans cette liste. Les événements et pièces jointes
        restent dans le fil de discussion de la palette.
        """
        self.ensure_one()
        package = self.package_id
        return {
            "type": "ir.actions.act_window",
            "name": _("History of %s", self.name),
            "res_model": "stock.move.line",
            "view_mode": "list,form",
            "views": [
                (self.env.ref("wms_pallet.wms_pallet_history_move_line_list").id, "list"),
                (False, "form"),
            ],
            # Sans colis, aucune ligne : « = False » lirait les lignes sans colis.
            "domain": [
                "|",
                ("package_id", "=", package.id),
                ("result_package_id", "=", package.id),
            ]
            if package
            else [("id", "in", [])],
            "context": {"search_default_done": 1, "create": 0},
        }
