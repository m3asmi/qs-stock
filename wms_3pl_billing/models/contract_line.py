# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import logging
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .wms_billing_stock_basis import WMS_PALLET_RECEIVED_STATES
from .wms_service_event import WMS_BILLABLE_SERVICE_STATE, WMS_UNBILLED_SERVICE_DOMAIN
from .wms_tariff_config import TARIFF_MODEL_QTY_TYPES

_logger = logging.getLogger(__name__)

WMS_QTY_TYPES = [
    ("wms_storage", "Storage (pallet/month)"),
    ("wms_handling", "Handling in/out (HAND)"),
    ("wms_insurance", "Insurance (RISK)"),
    ("wms_forfait", "Forfait (flat-rate)"),
    # TASK-075 posait le raccordement (code SERV) ; TASK-076 fournit le
    # calcul. Ce type ne passe PAS par wms.tariff.config : le catalogue tarife
    # prestation par prestation, donc le tarif est le price_unit de la ligne
    # et la quantité vient d'événements datés (wms.service.event, INV-112).
    ("wms_service", "Service Accessoire (SERV)"),
    # TASK-077 (code RISK-OVR) — couverture du risque portant sur le
    # SURPLUS d'un dépassement forfaitaire. Poste distinct de
    # « wms_insurance » (code RISK) : celui-là se facture une seule fois
    # par palette à sa première entrée, celui-ci suit l'épisode de
    # dépassement et peut donc revenir d'un mois à l'autre (INV-116).
    ("wms_overrun_insurance", "Couverture du risque sur dépassement (RISK-OVR)"),
]

# New qty_type values introduced by this module
WMS_QTY_TYPE_KEYS = {t[0] for t in WMS_QTY_TYPES}

# Postes comptés sur toutes les palettes du client : une ligne active au plus
# par contrat, sinon la fin de mois facture les mêmes palettes deux fois.
WMS_SINGLE_LINE_QTY_TYPES = ("wms_storage", "wms_handling", "wms_insurance")

# Postes dont la quantité est un montant, facturé contre un prix unitaire de 1 :
# tout autre prix facture un autre montant que celui calculé, et un prix nul
# marque pourtant les palettes couvertes comme facturées.
WMS_AMOUNT_QTY_TYPES = ("wms_insurance", "wms_overrun_insurance", "wms_forfait")
# Champs que la facturation avance elle-même sur une ligne (OCA contract,
# ``_update_last_date_invoiced``) : leur écriture ne revérifie pas le prix.
_WMS_BILLING_ENGINE_FIELDS = {"last_date_invoiced", "recurring_next_date"}

# Postes facturés au taux de couverture du risque du contrat.
WMS_RISK_COVERAGE_QTY_TYPES = ("wms_insurance", "wms_overrun_insurance")

# Stash transaction-local (cr.precommit.data) des palettes dont la couverture
# vient d'être calculée par _qty_insurance, en attente de la création réelle
# de la ligne de facture (TASK-055). Même patron que
# wms_pallet.py::_LOT_SUM_CHECK_KEY : une clé nommée d'après le module et la
# fonctionnalité, jamais un contournement public.
_RISK_COVERAGE_PENDING_KEY = "wms_3pl_billing.pending_risk_coverage_pallets"

# Même patron, pour les épisodes de dépassement forfaitaire dont le volume
# soutenu vient d'être inclus dans _wms_forfait_overflow_episodes
# (TASK-057), en attente de la création réelle de la ligne de facture. Voir la
# docstring de _wms_stash_pending_overrun_episodes.
_OVERRUN_PENDING_KEY = "wms_3pl_billing.pending_overrun_episodes"

# Découpage forfait / dépassement du dernier _qty_forfait, mémorisé pour que
# _generate_invoice_draft_atomic émette DEUX lignes de facture (INV-110)
# sans jamais recalculer le dépassement : _wms_forfait_overflow_episodes
# mémorise ses épisodes candidats au passage, et le rappeler rejouerait cette
# mémorisation. Le calcul reste donc unique, seule sa restitution est scindée.
_FORFAIT_SPLIT_PENDING_KEY = "wms_3pl_billing.pending_forfait_split"

# Même patron encore (TASK-077) : la base retenue par
# _qty_overrun_insurance — réelle ou estimée au prorata, le volume de
# dépassement, la valeur du surplus et le taux — mémorisée le temps que
# _generate_invoice_draft_atomic crée la ligne de facture qui la portera.
# Ces valeurs sont la PREUVE de ce qui a été facturé : les recalculer à la
# création de la ligne rouvrirait la porte qu'INV-115 ferme, puisqu'un tarif
# ou une valeur modifiés après coup réécriraient une facture déjà émise.
_OVERRUN_INSURANCE_PENDING_KEY = "wms_3pl_billing.pending_overrun_insurance"
# RISK-OVR due d'un mois ouvert régularisé : {(contrat, mois): montant}, lu à
# la clôture du mois par wms_forfait_overrun.
_DEFERRED_INSURANCE_DUE_KEY = "wms_3pl_billing.deferred_insurance_due"

# Même patron encore : l'assiette du Stock facturable retenue par
# _qty_storage — une ligne wms.billing.stock.basis par palette — mémorisée
# le temps que _generate_invoice_draft_atomic crée la ligne de facture
# qu'elle alimente. Le gel de l'assiette sur cette ligne se fait
# strictement après le succès réel de account.move.create().
_STORAGE_BASIS_PENDING_KEY = "wms_3pl_billing.pending_storage_basis"

# Même patron pour les prestations accessoires comptées, rattachées à leur
# ligne de facture après sa création : une prestation ne se facture qu'une fois.
_SERVICE_PENDING_KEY = "wms_3pl_billing.pending_service_events"


class ContractLine(models.Model):
    """Extend contract.line with 3PL tariff qty_type values.

    Adds four new selection items to ``qty_type`` and overrides
    ``_get_quantity_to_invoice`` to dispatch to the four tariff methods
    when one of the 3PL types is active.

    The DG validation gate is checked here: if the parent contract is not
    in ``validated`` or ``invoiced`` state, quantity computation raises
    UserError.
    """

    _inherit = "contract.line"

    _wms_unique_active_forfait_contract = models.Constraint(
        "UNIQUE(wms_active_forfait_contract_id)",
        "Only one active forfait billing line is allowed per contract.",
    )
    # Filet en base de _wms_check_single_active_pallet_line : deux transactions
    # concurrentes passent chacune le contrôle Python sans voir l'autre.
    _wms_unique_active_pallet_line = models.UniqueIndex(
        "(contract_id, qty_type) WHERE qty_type IN "
        "('wms_storage', 'wms_handling', 'wms_insurance') AND is_canceled IS NOT TRUE",
        "Only one active storage, handling or insurance billing line of each "
        "type is allowed per contract.",
    )

    # Extend the qty_type selection — selection_add preserves existing values.
    # ondelete="set default" is required by Odoo 19 for selection fields that
    # are required; falls back to the base model default value ("fixed").
    qty_type = fields.Selection(
        selection_add=WMS_QTY_TYPES,
        ondelete={key: "set default" for key in WMS_QTY_TYPE_KEYS},
    )
    wms_active_forfait_contract_id = fields.Many2one(
        "contract.contract",
        compute="_compute_wms_active_forfait_contract_id",
        store=True,
        index=True,
        copy=False,
    )
    wms_service_catalog_id = fields.Many2one(
        "wms.service.catalog",
        string="Accessory Service",
        ondelete="restrict",
        index=True,
        help="Prestation accessoire que cette ligne tarife. C'est ce lien qui "
        "garantit qu'une prestation absente du contrat n'a pas de ligne, "
        "donc ne peut jamais atterrir sur une facture — l'absence est "
        "structurelle et non le résultat d'un filtre sur un montant.",
    )

    @api.depends("contract_id", "qty_type", "is_canceled")
    def _compute_wms_active_forfait_contract_id(self):
        for line in self:
            line.wms_active_forfait_contract_id = (
                line.contract_id
                if line.qty_type == "wms_forfait" and not line.is_canceled
                else False
            )

    def unlink(self):
        self._wms_check_not_billed()
        return super().unlink()

    def _wms_check_not_billed(self):
        # Deleting a billed line would empty the contract line of its invoice
        # lines (ondelete set null), which then escape the draft billing lock.
        # sudo: the caller may not read every invoice; only their existence counts.
        if not self.env.su and self.env["account.move.line"].sudo().search_count(
            [("contract_line_id", "in", self.ids)], limit=1
        ):
            raise UserError(
                _(
                    "A contract line that has billed cannot be deleted: cancel "
                    "it instead."
                )
            )

    @api.constrains("qty_type", "wms_service_catalog_id", "is_canceled", "contract_id")
    def _check_wms_service_catalog(self):
        """Une ligne SERV nomme sa prestation, et une seule ligne par prestation.

        Sans prestation nommée, la ligne ne peut agréger aucun événement : elle
        facturerait zéro pour toujours, en silence — une prestation rendue et
        jamais facturée est une perte sèche. Avec deux lignes pour la même
        prestation, chacune agrégerait les *mêmes* événements et le client
        serait facturé deux fois. Les deux défauts sont barrés à la saisie.
        """
        for line in self:
            if line.qty_type != "wms_service" or line.is_canceled:
                continue
            if not line.wms_service_catalog_id:
                raise ValidationError(
                    _(
                        "La ligne « %(line)s » facture des services "
                        "accessoires sans dire laquelle des prestations "
                        "du catalogue elle tarife.",
                        line=line.name or line.id,
                    )
                )
            if self.search_count(
                [
                    ("id", "!=", line.id),
                    ("contract_id", "=", line.contract_id.id),
                    ("qty_type", "=", "wms_service"),
                    ("wms_service_catalog_id", "=", line.wms_service_catalog_id.id),
                    ("is_canceled", "=", False),
                ]
            ):
                raise ValidationError(
                    _(
                        "La prestation « %(service)s » est déjà tarifée par "
                        "une autre ligne de ce contrat : deux lignes "
                        "agrégeraient les mêmes prestations rendues et le "
                        "client serait facturé deux fois.",
                        service=line.wms_service_catalog_id.display_name,
                    )
                )

    @api.constrains("contract_id", "qty_type")
    def _check_wms_single_billing_contract(self):
        """Une ligne ``wms_*`` fait de son contrat un contrat de facturation."""
        self.filtered(
            lambda line: line.qty_type in WMS_QTY_TYPE_KEYS
        ).contract_id._check_wms_single_billing_contract()

    @api.constrains("contract_id", "qty_type")
    def _check_wms_billing_currency(self):
        """Une ligne ``wms_*`` fait de son contrat un contrat de facturation :
        il reste dans la devise de sa société.

        Pas ``automatic_price`` : calculé et stocké, il est validé pendant le
        calcul de la devise du contrat, qui le lit, et la trouverait vide. Un
        prix automatique qui changerait la devise est refusé à la facture
        (``contract.contract._wms_billing_currency``)."""
        self.contract_id._wms_check_billing_currency()

    @api.constrains("contract_id", "qty_type", "is_canceled")
    def _check_wms_coverage_contract_rate(self):
        """Une ligne de couverture du risque facture au taux de son contrat :
        il doit être positif (``contract.contract``)."""
        self.filtered(
            lambda line: line.qty_type in WMS_RISK_COVERAGE_QTY_TYPES
            and not line.is_canceled
        ).contract_id._check_wms_risk_coverage_rate_billable()

    def _wms_check_amount_line_price(self):
        """Une ligne de couverture ou de forfait se facture contre un prix de 1.

        Appelée après la création et l'écriture, et non par ``@api.constrains`` :
        le prix est un champ inverse, que la création n'écrit qu'après avoir
        vérifié les contraintes des champs stockés.
        """
        for line in self:
            if line.qty_type not in WMS_AMOUNT_QTY_TYPES or line.is_canceled:
                continue
            # Exactement 1 : le prix n'est pas arrondi, 1,004 multiplierait le
            # montant facturé.
            if line.automatic_price or line.price_unit != 1.0:
                raise ValidationError(
                    _(
                        "Line '%(line)s' bills an amount (risk coverage or "
                        "forfait): its unit price must be 1, entered on the "
                        "line and not taken from a pricelist.",
                        line=line.name or line.id,
                    )
                )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if (
                vals.get("qty_type") == "wms_forfait"
                and not vals.get("is_canceled")
                and vals.get("contract_id")
                and self.search_count(
                    [
                        ("contract_id", "=", vals["contract_id"]),
                        ("qty_type", "=", "wms_forfait"),
                        ("is_canceled", "=", False),
                    ]
                )
            ):
                raise ValidationError(
                    _("Only one active forfait billing line is allowed per contract.")
                )
        created = set()
        for vals in vals_list:
            key = (vals.get("contract_id"), vals.get("qty_type"))
            if key[1] not in WMS_SINGLE_LINE_QTY_TYPES or vals.get("is_canceled"):
                continue
            if key in created:
                self._wms_raise_duplicate_pallet_line(key[1])
            created.add(key)
            self._wms_check_single_active_pallet_line(*key)
        lines = super().create(vals_list)
        lines._wms_check_amount_line_price()
        return lines

    def write(self, vals):
        for line in self:
            contract_id = vals.get("contract_id", line.contract_id.id)
            qty_type = vals.get("qty_type", line.qty_type)
            is_canceled = vals.get("is_canceled", line.is_canceled)
            if (
                qty_type in WMS_SINGLE_LINE_QTY_TYPES
                and not is_canceled
                and {"contract_id", "qty_type", "is_canceled"} & vals.keys()
            ):
                line._wms_check_single_active_pallet_line(
                    contract_id, qty_type, exclude_id=line.id
                )
            if qty_type == "wms_forfait" and not is_canceled and self.search_count(
                [
                    ("id", "!=", line.id),
                    ("contract_id", "=", contract_id),
                    ("qty_type", "=", "wms_forfait"),
                    ("is_canceled", "=", False),
                ]
            ):
                raise ValidationError(
                    _("Only one active forfait billing line is allowed per contract.")
                )
        result = super().write(vals)
        # Toute écriture revérifie le prix, une ligne enregistrée avant la
        # règle comprise ; seules les dates que la facturation avance elle-même
        # n'attendent pas la correction d'une telle ligne.
        if not vals.keys() <= _WMS_BILLING_ENGINE_FIELDS:
            self._wms_check_amount_line_price()
        return result

    # ── Public override ────────────────────────────────────────────────────

    def _get_quantity_to_invoice(
        self, period_first_date, period_last_date, invoice_date
    ):
        """Override to handle 3PL tariff quantity computation.

        Falls through to super() for non-3PL qty_type values so existing
        ``fixed`` and ``variable`` types are unaffected.
        """
        self.ensure_one()
        line = self.with_company(self.contract_id.company_id)

        if line.qty_type not in WMS_QTY_TYPE_KEYS:
            return super(ContractLine, line)._get_quantity_to_invoice(
                period_first_date, period_last_date, invoice_date
            )

        # DG validation gate
        line._check_contract_validated()

        if not period_first_date or not period_last_date:
            return 0.0

        # Les événements se bornent aux jours que le contrat couvre ;
        # l'entreposage et le forfait se facturent au mois entier, par le
        # dernier contrat du client qui couvre la période.
        contract = line.contract_id
        window = contract._wms_billing_window(period_first_date, period_last_date)
        if not window:
            return 0.0
        window_first, window_last = window

        # SERV — court-circuite wms.tariff.config volontairement : les
        # douze prestations sont tarifées une par une sur la ligne de contrat
        # (price_unit), pas par un modèle tarifaire commun. Les faire passer
        # par le garde-fou « no tariff config → 0.0 » rendrait toute prestation
        # rendue non facturable, ce que la règle des services accessoires interdit.
        if line.qty_type == "wms_service":
            return line._qty_services(window_first, window_last)

        tariff = line._get_tariff_config(period_first_date)
        if not tariff and line.qty_type == "wms_forfait":
            # Le forfait est la prestation principale du contrat : facturé à
            # zéro faute de tarif, le mois partirait sans son montant. La fin
            # de mois compte ce contrat en erreur et facture les autres.
            raise UserError(
                _(
                    "Contract '%(contract)s' has a forfait line but no validated "
                    "forfait tariff for %(month)s: validate its forfait tariff "
                    "before billing.",
                    contract=line.contract_id.name or "",
                    month=period_first_date.strftime("%m/%Y"),
                )
            )
        if not tariff:
            _logger.warning(
                "wms_3pl_billing: no tariff config for line %s (contract %s, type %s) "
                "— returning 0",
                line.id,
                line.contract_id.name,
                line.qty_type,
            )
            return 0.0

        if line.qty_type == "wms_storage":
            if not contract._wms_bills_whole_month(
                period_first_date, period_last_date, "wms_storage"
            ):
                return 0.0
            qty = line._qty_storage(tariff, period_first_date, period_last_date)
        elif line.qty_type == "wms_forfait":
            qty = line._qty_forfait(
                tariff,
                window_first,
                window_last,
                bill_amount=contract._wms_bills_whole_month(
                    period_first_date, period_last_date, "wms_forfait"
                ),
            )
        else:
            dispatch = {
                "wms_handling": line._qty_handling,
                "wms_insurance": line._qty_insurance,
                "wms_overrun_insurance": line._qty_overrun_insurance,
            }
            qty = dispatch[line.qty_type](tariff, window_first, window_last)
        _logger.debug(
            "wms_3pl_billing: line %s qty_type=%s period=%s→%s qty=%s",
            line.id,
            line.qty_type,
            period_first_date,
            period_last_date,
            qty,
        )
        return qty

    def _prepare_invoice_line(self):
        """The contract's own invoicing (OCA button) prices storage like the
        month-end run: at the rate of the version in force for the period."""
        vals = super()._prepare_invoice_line()
        # Empty: nothing to invoice (contract_variable_quantity, skip_zero_qty).
        if vals and self.qty_type == "wms_storage":
            period_first_date = self._get_period_to_invoice(
                self.last_date_invoiced, self.recurring_next_date
            )[0]
            if period_first_date:
                vals["price_unit"] = self._get_tariff_config(period_first_date).rate_storage
        return vals

    # ── Private helpers ────────────────────────────────────────────────────

    def _wms_check_single_active_pallet_line(self, contract_id, qty_type, exclude_id=None):
        """Une seule ligne active d'entreposage, de manutention ou de couverture
        du risque par contrat, comme pour le forfait.

        Chacune compte les palettes du client pour le contrat entier : une
        seconde ligne du même poste facturerait les mêmes palettes deux fois à
        la fin du mois. Vérifié avant l'écriture, sinon l'index unique répond
        le premier sans dire quel poste est en double. Les lignes d'un contrat
        archivé comptent : sa réactivation ne repasse par aucun contrôle.
        """
        if not contract_id:
            return
        domain = [
            ("contract_id", "=", contract_id),
            ("qty_type", "=", qty_type),
            ("is_canceled", "=", False),
        ]
        if exclude_id:
            domain.append(("id", "!=", exclude_id))
        if self.with_context(active_test=False).search_count(domain, limit=1):
            self._wms_raise_duplicate_pallet_line(qty_type)

    def _wms_raise_duplicate_pallet_line(self, qty_type):
        labels = dict(self._fields["qty_type"]._description_selection(self.env))
        raise ValidationError(
            _(
                "Only one active \"%(type)s\" billing line is allowed per "
                "contract: a second one would bill the same pallets twice.",
                type=labels[qty_type],
            )
        )

    def _check_contract_validated(self):
        """Raise UserError if the contract is not validated or invoiced."""
        if self.contract_id.x_wms_validation_state not in ("validated", "invoiced"):
            raise UserError(self._wms_not_validated_message())

    def _wms_not_validated_message(self):
        """La cause d'un contrat non validé, dans la langue de l'environnement,
        son état lu comme à l'écran. La fin de mois la réécrit dans la langue
        de la société pour son courriel (_wms_month_end_failure)."""
        contract = self.contract_id
        state = contract.x_wms_validation_state
        labels = dict(
            contract._fields["x_wms_validation_state"]._description_selection(self.env)
        )
        return self.env._(
            "Contract '%s' must be validated by the DG before billing quantities "
            "can be computed. Current state: %s",
            contract.name,
            labels.get(state or "draft", state),
        )

    def _get_tariff_config(self, period_first_date):
        """Return the tariff version in force for this line's billing period.

        Maps qty_type → tariff_model key; the version is the one in force on
        the first day of the period. Returns an empty recordset when none is.
        """
        # La couverture du risque sur dépassement lit le MÊME modèle
        # tarifaire « forfait » que le dépassement lui-même. Ses deux entrées
        # — palettes contractuelles et valeur déclarée contractuelle — sont
        # le dénominateur et le numérateur d'une seule fraction ; les
        # répartir sur deux configurations les laisserait diverger.
        tariff_model = next(
            (
                model
                for model, qty_types in TARIFF_MODEL_QTY_TYPES.items()
                if self.qty_type in qty_types
            ),
            None,
        )
        return self.env["wms.tariff.config"]._wms_in_force(
            [
                ("contract_id", "=", self.contract_id.id),
                ("tariff_model", "=", tariff_model),
            ],
            period_first_date,
        )

    def _get_owner(self):
        """Return the owner partner from the contract.

        Reads ``partner_id`` on contract.contract, which is the client/owner
        in a 3PL context.
        """
        return self.contract_id.partner_id

    # ── Tariff methods ─────────────────────────────────────────────────────

    def _qty_storage(self, tariff, period_first_date, period_last_date):
        """Compute billed storage quantity applying the month-end rule.

        L'assiette et sa source
        =======================

            Stock facturable = Stock initial + Entrées du mois
            Entreposage      = Stock facturable × tarif contractuel palette

        La règle s'énonce en toutes lettres sur un exemple chiffré :
        « Stock au 1er du mois : 400 palettes. Entrées : 250 / Sorties
        clients : 180. SORTIES ne sont pas significatives et ne concernent
        pas la facturation. Stock facturable fin de période : 400 + 250 =
        **650** palettes » — jamais 400 + 250 - 180 = 470, le résultat
        « intuitif » qu'un développeur de bonne foi prendrait pour la
        correction d'un bug (FLOW-080). Cette méthode ne soustrait donc
        RIEN, et ne filtre jamais par emplacement : un transfert interne
        (Transfert C1→C2, Déplacement R2→R8, passage zone tampon→chambre)
        déplace une palette sans changer son identité, donc sans
        changer l'assiette (INV-118, FLOW-081).

        L'assiette vient de ``wms.billing.stock.basis``, une **mesure de
        facturation dédiée** : une ligne par palette et par période, motif
        ``initial`` ou ``receipt``, dédoublonnée par référence unique de
        palette (INV-119). Elle ne vient PLUS de ``wms.stock.snapshot``, et
        c'est le cœur du correctif : ce relevé calcule un stock physique
        **net** (entrées − sorties, cumulé, combinaisons à net ≤ 0 écartées,
        en unité produit). Le brancher sur la facturation facturait 470 au
        lieu de 650 sur l'exemple de référence, et faisait disparaître toute
        palette entrée puis sortie dans le même mois — exactement le cas que
        la règle exige de compter. ``wms.stock.snapshot`` garde son sens de
        relevé d'inventaire physique et n'est pas modifié ; voir
        ``docs/analysis/2026-09-07_base_stock_facturable_ecart_S5.md``
        (option D) et la docstring de ``wms.billing.stock.basis``.

        Le compte se fait par palette (INV-119), donc
        ``len(rows)`` — jamais une somme de quantités produit : une palette
        porte plusieurs cartons, et une palette entamée compte toujours pour
        une palette entière.

        La Règle fin de mois module le TARIF, pas l'assiette
        ====================================================

        Retourne le montant exprimé en unités au tarif standard, jamais
        arrondi :

            qty_equivalent = pallets_standard
                             + pallets_late × (rate_late / rate_standard)

        La facture de fin de mois ne porte jamais cette quantité : arrondie à
        deux décimales, elle perdait des centimes dès que le rapport des tarifs
        n'a pas d'écriture décimale finie. Elle facture une ligne par tarif,
        un nombre entier de palettes chacune — les palettes standard au
        ``rate_storage``, les tardives au ``rate_storage_late`` —, d'après les
        parts mémorisées ici (``_wms_stash_pending_storage_basis``).

        Aucune palette n'est retirée de l'assiette par la Règle fin de mois : seule sa
        pondération change.

        L'« Ajustement validé » (dernière ligne de la table des évènements) suit la même
        logique que le reste : un ajustement positif (palettes retrouvées)
        entre comme une entrée — une palette de plus dans le référentiel ;
        un ajustement négatif (manquant constaté) n'est jamais retranché, par
        symétrie avec une sortie client. Décision documentée dans TASK-078, à
        confirmer en recette comptable.
        """
        owner = self._get_owner()
        if not owner:
            return 0.0

        rows = self.env["wms.billing.stock.basis"]._wms_measure_period(
            self.contract_id, period_first_date, period_last_date
        )

        if not rows:
            # Bruyant, jamais silencieux : un zéro d'assiette est un mois non
            # facturé. Le cas légitime existe — un client neuf qui n'a encore
            # rien stocké — mais il doit rester lisible dans le journal, parce
            # qu'un zéro dû à des palettes non saisies lui ressemble trait
            # pour trait et ne se voit nulle part ailleurs.
            _logger.warning(
                "wms_3pl_billing: assiette du Stock facturable VIDE pour owner=%s "
                "contrat=%s période=%s→%s — aucune palette présente à "
                "l'ouverture ni reçue dans le mois. L'entreposage ne sera "
                "pas facturé pour cette période ; si le client détenait de "
                "la marchandise, ses palettes ne sont pas enregistrées.",
                owner.name,
                self.contract_id.name,
                period_first_date,
                period_last_date,
            )
            return 0.0

        # INV-117/INV-118/INV-119 : une palette, une unité. Aucune
        # soustraction, aucun filtre d'emplacement — voir la docstring.
        late_rows = rows.browse()
        if tariff.late_rule != "none" and tariff.rate_storage:
            # Month-end rule: pallets whose first entry falls in the
            # contractual end-of-month window are billed at the reduced rate.
            late_rows = self._wms_late_entry_rows(rows, tariff, period_first_date)
        standard_rows = rows - late_rows

        # L'assiette retenue est mémorisée le temps que la facture existe
        # réellement ; c'est ``contract.contract._wms_link_storage_basis_
        # invoice_lines`` qui la gèle sur la ligne créée, jamais ici. Même
        # patron transactionnel que la couverture du risque (INV-029) : si
        # aucune facture n'est créée, rien n'a été gelé et la mesure reste un
        # brouillon remesurable.
        self._wms_stash_pending_storage_basis(
            [
                {"rows": part_rows, "price_unit": rate, "late": late}
                for part_rows, rate, late in (
                    (standard_rows, tariff.rate_storage, False),
                    (late_rows, tariff.rate_storage_late, True),
                )
                if part_rows
            ]
        )
        if not late_rows:
            return float(len(rows))
        return len(standard_rows) + len(late_rows) * (
            tariff.rate_storage_late / tariff.rate_storage
        )

    def _wms_stash_pending_storage_basis(self, parts):
        """Mémoriser l'assiette retenue en attente de ses lignes de facture.

        ``parts`` : une part par tarif, dans l'ordre des lignes de facture
        qu'elles deviennent — ``{"rows", "price_unit", "late"}``, jamais une
        part vide.

        Même patron que :meth:`_wms_stash_pending_risk_coverage` et
        :meth:`_wms_stash_pending_overrun_episodes` : ``account.move.line``
        n'existe pas encore quand la quantité est calculée, et geler
        l'assiette avant que la facture existe la rendrait immuable pour une
        facture qui pourrait ne jamais être créée.
        """
        self.ensure_one()
        data = self.env.cr.precommit.data.setdefault(_STORAGE_BASIS_PENDING_KEY, {})
        data[self.id] = parts

    def _wms_pending_storage_parts(self):
        """Les parts de l'assiette en attente, sans les oublier."""
        self.ensure_one()
        return self.env.cr.precommit.data.get(_STORAGE_BASIS_PENDING_KEY, {}).get(
            self.id, []
        )

    def _wms_pop_pending_storage_basis(self):
        """Récupérer et oublier les parts de l'assiette en attente de rattachement."""
        self.ensure_one()
        data = self.env.cr.precommit.data.get(_STORAGE_BASIS_PENDING_KEY, {})
        return data.pop(self.id, [])

    def _wms_business_day_of(self, timestamp):
        """Jour métier auquel rattacher ``timestamp`` pour la Règle fin de mois.

        Le jour métier de la société du contrat
        (``wms.billing.stock.basis._wms_business_date``), celui des bornes du
        mois facturé : en jour UTC, une palette reçue à 00:30 le jour du
        seuil dans un fuseau en avance sur UTC restait au tarif standard.
        Point d'extension (INV-135, TASK-085) : ``wms_audit_config`` surcharge
        cette méthode pour router la coupure de jour par
        ``res.company.wms_business_day``, qui résout le même fuseau — sans
        modifier aucune formule de montant.
        """
        self.ensure_one()
        return self.env["wms.billing.stock.basis"]._wms_business_date(
            timestamp, self.contract_id.company_id
        )

    def _wms_late_entry_rows(self, basis_rows, tariff, period_first_date):
        """Les lignes de l'assiette entrées dans la fenêtre de la Règle fin de mois.

        « First entry » is anchored on ``wms.pallet.reception_datetime``
        (TASK-051) — the authoritative business date a pallet entered the
        warehouse — never on the earliest ``stock.move.line`` landing in the
        *current billing period* alone. That period-local heuristic conflated
        a genuine new arrival with a later internal reslotting move (zone
        change, relocation) of a pallet that had been in stock for months: if
        the reslotting fell in the end-of-month window it was misread as a
        fresh entry and billed at the reduced rate — a silent under-billing
        defect (TASK-058 fix-request F-1, INV-021).

        Depuis le passage à ``wms.billing.stock.basis``, cet ancrage
        n'est plus une heuristique à rapprocher d'une ligne de relevé : chaque
        ligne d'assiette EST une palette et porte sa ``reception_datetime``
        figée. Le repli par ``stock.move.line`` — et avec lui la possibilité
        même qu'un reslotting interne soit pris pour une entrée — a donc
        disparu : il n'y a plus de combinaison orpheline à rattraper.

        Le seuil est celui du contrat (``late_rule``), jamais un jour fixe :
        un 23 en dur est arithmétiquement faux les cinq mois qui ne comptent
        pas 30 jours (INV-020).
        """
        # Threshold day for this very month, derived from the contractual rule.
        threshold_date = tariff._wms_get_late_threshold_date(
            tariff.late_rule, period_first_date
        )
        if threshold_date is None:
            return basis_rows.browse()

        return basis_rows.filtered(
            lambda row: self._wms_business_day_of(row.reception_datetime)
            >= threshold_date
        )

    def _qty_handling(self, tariff, period_first_date, period_last_date):
        """Compute handling charges: (pallets received × rate_in) + (pallets shipped × rate_out).

        Counts the pallets (``wms.pallet`` linked to the line's package) of the
        owner's done incoming and outgoing stock.picking in the billing period,
        each pallet once per picking (decision of 11 October 2026: per pallet,
        never per unit or carton).  Returns total handling amount in DH.  Since
        the contract line price_unit is typically 1 for handling, the quantity
        IS the amount.
        """
        owner = self._get_owner()
        if not owner:
            return 0.0

        period_dt_start, period_dt_end = self.env[
            "wms.billing.stock.basis"
        ]._wms_period_bounds(
            period_first_date, period_last_date, self.contract_id.company_id
        )

        # Validated receipts and deliveries; each picking once, whichever
        # criterion found it.
        incoming = self.env["stock.picking"].search(
            self._get_handling_picking_domain(
                owner, "incoming", period_dt_start, period_dt_end
            )
        )
        outgoing = self.env["stock.picking"].search(
            self._get_handling_picking_domain(
                owner, "outgoing", period_dt_start, period_dt_end
            )
        )

        evidence = self._wms_handling_evidence(incoming | outgoing, owner)

        # A received pallet is the package the line puts the goods in; a shipped
        # pallet is the package the line takes them from.
        qty_in, unpalletised_in = self._wms_handling_pallet_count(
            incoming, evidence, "result_package_id", owner
        )
        qty_out, unpalletised_out = self._wms_handling_pallet_count(
            outgoing, evidence, "package_id", owner
        )
        unpalletised = unpalletised_in | unpalletised_out
        if unpalletised:
            raise UserError(
                _(
                    "Handling for contract '%(contract)s' cannot be billed: done "
                    "lines of %(pickings)s carry no pallet.",
                    contract=self.contract_id.display_name,
                    pickings=", ".join(unpalletised.mapped("name")),
                )
            )

        total = (qty_in * tariff.rate_handling_in) + (qty_out * tariff.rate_handling_out)
        _logger.debug(
            "wms_3pl_billing: handling owner=%s pallets_in=%d pallets_out=%d total=%.2f",
            owner.name,
            qty_in,
            qty_out,
            total,
        )
        return total

    def _get_handling_picking_domain(self, owner, picking_code, dt_start, dt_end):
        """Done pickings of the period holding the client's goods.

        The goods' owner decides, as for storage and risk coverage: a picking
        with a line owned by the client counts whatever partner it names (a
        contact of the client, a supplier, no listing). A picking naming the
        client or one of its contacts is read too, so that its missing or
        foreign owner evidence is reported, never silently skipped.
        """
        return [
            "|",
            ("partner_id.commercial_partner_id", "=", owner.commercial_partner_id.id),
            ("move_line_ids.owner_id", "=", owner.id),
            ("picking_type_code", "=", picking_code),
            ("state", "=", "done"),
            ("date_done", ">=", dt_start),
            ("date_done", "<=", dt_end),
            ("company_id", "=", self.contract_id.company_id.id),
        ]

    def _wms_handling_evidence(self, pickings, owner):
        """Done lines of ``pickings`` that hold the client's own goods.

        Billed on the exact owner, as storage and coverage are: a line of
        another partner of the client's commercial entity (a contact holding
        its own contract) is that partner's, and a line of an outside partner
        on a picking found by its lines (a supplier's reception for several
        clients) is that client's. A line without owner, or a line of an
        outside partner on a picking naming the client's entity, is missing
        or inconsistent evidence.
        """
        commercial = owner.commercial_partner_id
        done = pickings.move_line_ids.filtered(
            lambda move_line: move_line.state == "done" and move_line.quantity
        )
        for move_line in done:
            line_owner = move_line.owner_id
            if not line_owner or (
                line_owner.commercial_partner_id != commercial
                and move_line.picking_id.partner_id.commercial_partner_id == commercial
            ):
                raise self._wms_handling_owner_error()
        return done.filtered(lambda move_line: move_line.owner_id == owner)

    def _wms_handling_owner_error(self):
        return UserError(
            _(
                "Handling records for contract '%s' contain missing or "
                "inconsistent owner evidence.",
                self.contract_id.display_name,
            )
        )

    def _wms_handling_pallet_count(self, pickings, evidence, package_field, owner):
        """Count each pallet once per picking, whatever its lines, lots or cartons.

        Returns the count and the pickings holding a done line without a pallet:
        such a line is missing evidence, never counted as zero or as one.
        """
        count = 0
        unpalletised = self.env["stock.picking"]
        for picking in pickings:
            lines = evidence.filtered(lambda line, p=picking: line.picking_id == p)
            if lines.filtered(lambda line: not line[package_field].wms_pallet_id):
                unpalletised |= picking
            pallets = lines[package_field].wms_pallet_id
            if pallets.filtered(lambda pallet: pallet.owner_id != owner):
                raise self._wms_handling_owner_error()
            count += len(pallets)
        return count, unpalletised

    def _qty_insurance(self, tariff, period_first_date, period_last_date):
        """Couverture du risque, une fois par palette, à la première entrée.

        Remplace l'ancien calcul agrégé sur les réceptions
        (``sum(wms_valeur_declaree) × rate_insurance / 100``) : celui-ci
        refacturait la même marchandise à chaque période tant qu'elle
        restait en stock, en violation de UAT-04 (« Même si ces palettes
        restent trois mois, la contribution n'est pas recalculée chaque
        mois »). Le montant est désormais porté par la palette elle-même
        (``wms.pallet.risk_coverage_amount``, TASK-055), et
        ``risk_coverage_invoiced`` garantit qu'aucune palette n'est comptée
        deux fois — ni sur cette période, ni sur aucune période ultérieure
        (INV-029).

        ``tariff`` n'est plus utilisé ici : la résolution du taux se fait
        désormais par palette (taux négocié du contrat du client → société →
        repli — voir ``wms.pallet._wms_resolve_risk_coverage_rate``), le
        seul rôle de ``tariff`` étant de confirmer qu'un modèle
        « insurance » existe pour ce contrat (déjà vérifié par l'appelant).

        La première entrée est l'arrivée (décision du 9 octobre 2026) : une
        palette encore en brouillon — annoncée, jamais reçue — n'est pas
        couverte, quelle que soit sa date ; reçue, elle est datée de la
        validation de sa réception et couverte dans ce mois-là.
        """
        self.ensure_one()
        owner = self._get_owner()
        if not owner:
            return 0.0

        period_dt_start, period_dt_end = self.env[
            "wms.billing.stock.basis"
        ]._wms_period_bounds(
            period_first_date, period_last_date, self.contract_id.company_id
        )

        pallets = self.env["wms.pallet"].search(
            [
                ("owner_id", "=", owner.id),
                ("company_id", "=", self.contract_id.company_id.id),
                ("state", "in", WMS_PALLET_RECEIVED_STATES),
                ("risk_coverage_invoiced", "=", False),
                ("reception_datetime", ">=", period_dt_start),
                ("reception_datetime", "<=", period_dt_end),
            ]
        )
        if not pallets:
            return 0.0

        # Erreur explicite plutôt qu'une couverture à zéro silencieuse
        # (FLOW-019, edge case) : rien n'est marqué facturé tant qu'une
        # palette n'est pas prête.
        for pallet in pallets:
            pallet._wms_check_ready_for_risk_coverage()

        pallets._wms_refresh_risk_coverage_amount()
        total = sum(pallets.mapped("risk_coverage_amount"))
        # TASK-055 fix cycle 1 (F-1, INV-029) : NE PAS marquer
        # ``risk_coverage_invoiced`` ici. À ce stade, l'appelant
        # (``_generate_invoice_draft``) n'a pas encore appelé
        # ``account.move.create()`` — d'autres lignes du même contrat
        # peuvent encore lever une exception, et ``action_wms_billing_
        # month_end`` ne fait qu'un ``except Exception: continue`` par
        # contrat, sans savepoint. Marquer facturé ici rendrait ce drapeau
        # (à sens unique) définitif même si aucune facture n'est jamais
        # créée. On se contente donc de mémoriser les palettes candidates ;
        # c'est ``contract.contract._wms_link_risk_coverage_invoice_lines``
        # — qui ne s'exécute que strictement après le succès réel de
        # ``account.move.create()`` — qui écrit désormais
        # ``risk_coverage_invoiced=True``.
        self._wms_stash_pending_risk_coverage(pallets)
        _logger.debug(
            "wms_3pl_billing: risk coverage owner=%s pallets=%s total=%.2f",
            owner.name,
            pallets.mapped("name"),
            total,
        )
        return total

    def _wms_stash_pending_risk_coverage(self, pallets, origin_month=False):
        """Mémoriser les palettes candidates à la couverture de risque.

        ``account.move.line`` n'existe pas encore au moment où
        ``_qty_insurance`` calcule le montant : le rapprochement — et la
        pose définitive de ``risk_coverage_invoiced=True`` (TASK-055 fix
        cycle 1, F-1) — se fait après coup, une fois la facture réellement
        créée, dans
        ``contract.contract._wms_link_risk_coverage_invoice_lines``, via
        ``_wms_pop_pending_risk_coverage_pallets``. Si aucune facture n'est
        jamais créée pour ce contrat (exception ailleurs dans le contrat,
        ``account.move.create()`` en échec), ces palettes ne sont jamais
        mutées : l'entrée reste simplement non récupérée dans
        ``cr.precommit.data`` jusqu'à la fin de la transaction, sans effet
        sur la base.

        ``origin_month`` sépare les palettes d'un mois déjà facturé, qui ont
        leur propre ligne, de celles de la période.
        """
        self.ensure_one()
        data = self.env.cr.precommit.data.setdefault(_RISK_COVERAGE_PENDING_KEY, {})
        data[(self.id, origin_month)] = pallets

    def _wms_pop_pending_risk_coverage_pallets(self, origin_month=False):
        """Récupérer et oublier les palettes en attente de rapprochement."""
        self.ensure_one()
        data = self.env.cr.precommit.data.get(_RISK_COVERAGE_PENDING_KEY, {})
        return data.pop((self.id, origin_month), self.env["wms.pallet"])

    def _qty_forfait(self, tariff, period_first_date, period_last_date, bill_amount=True):
        """Compute flat-rate forfait + overflow.

        Returns forfait_amount + the dépassement forfaitaire charge
        (TASK-057). ``price_unit`` on the contract line should be
        1 DH so that quantity = total DH; the invoice line of the forfait
        itself reads 1 × that amount (``_wms_invoice_line_command``).
        ``bill_amount`` false: the monthly
        amount is billed by a later contract of the month, only the overflow
        of these days is.
        """
        forfait_amount = tariff.forfait_amount if bill_amount else 0.0
        owner = self._get_owner()
        if not owner:
            self._wms_stash_forfait_split(forfait_amount, 0.0)
            return forfait_amount

        overflow_amount = self._wms_forfait_overflow(
            tariff, period_first_date, period_last_date, owner
        )
        total = forfait_amount + overflow_amount
        self._wms_stash_forfait_split(forfait_amount, overflow_amount)
        _logger.debug(
            "wms_3pl_billing: forfait owner=%s forfait_amount=%.2f overflow=%.2f total=%.2f",
            owner.name,
            forfait_amount,
            overflow_amount,
            total,
        )
        return total

    def _wms_forfait_overflow(self, tariff, period_first_date, period_last_date, owner):
        """Montant du dépassement forfaitaire (TASK-057).

        Délègue à la machine à états 24 h/48 h de ``wms_forfait_overrun``
        (``wms.overrun.episode``) quand ce module est installé : facture le
        volume **soutenu** d'un épisode d'au moins 48 h, au tarif mensuel
        complet, sans prorata — jamais le pic instantané.

        Replie sur le calcul historique (:meth:`_wms_forfait_overflow_legacy`,
        l'instantané naïf de fin de période) quand ``wms_forfait_overrun``
        n'est pas installé : ``wms_3pl_billing`` ne dépend pas de
        ``wms_forfait_overrun`` — c'est l'inverse qui est vrai (TASK-056),
        et une dépendance dans les deux sens créerait un cycle de modules
        Odoo. Le test de présence du modèle (``"wms.overrun.episode" in
        self.env``) est le patron déjà utilisé dans ce dépôt pour une
        intégration inter-module optionnelle (voir
        ``wms_occupancy_record._contract_covers_datetime``, qui teste de
        la même façon la présence de ``contract_termination``).
        """
        self.ensure_one()
        if "wms.overrun.episode" in self.env:
            return self._wms_forfait_overflow_episodes(
                tariff, period_first_date, period_last_date, owner
            )
        return self._wms_forfait_overflow_legacy(
            tariff, period_first_date, period_last_date, owner
        )

    def _wms_forfait_overflow_legacy(self, tariff, period_first_date, period_last_date, owner):
        """Calcul historique : dépassement instantané du dernier relevé mensuel.

        Conservé pour que ``wms_3pl_billing`` reste utilisable seul, sans
        ``wms_forfait_overrun``. TASK-057 documente ce calcul comme le mode
        d'échec exact qu'il remplace dès que le suivi de l'Occupation est
        disponible : ni tolérance de 24 h, ni volume soutenu — il facture
        le pic instantané du dernier relevé mensuel de stock (sur-facturation
        possible), et n'a aucune notion de dépassement « maintenu ».
        """
        volume = self._wms_legacy_overrun_volume(
            tariff, period_first_date, period_last_date, owner
        )
        return volume * tariff.rate_overflow

    def _wms_legacy_snapshot_domain(self, owner, period_first_date, period_last_date):
        """Relevés MENSUELS du client sur la période — jamais les autres types.

        Le cron quotidien (``snapshot_type = daily``) et les éditions à la
        demande (``manual``) décrivent le même stock sous un autre angle :
        les compter reviendrait à facturer deux fois les mêmes palettes.
        """
        return [
            ("owner_id", "=", owner.id),
            ("company_id", "=", self.contract_id.company_id.id),
            ("snapshot_type", "=", "monthly"),
            ("date", ">=", period_first_date),
            ("date", "<=", period_last_date),
        ]

    def _wms_legacy_billing_snapshot_date(
        self, owner, period_first_date, period_last_date
    ):
        """Date du relevé mensuel le plus récent de la période, sinon ``False``.

        Filtrer sur ``monthly`` ne suffit pas : ``recurring_rule_type`` vient
        d'OCA ``contract`` et autorise le trimestre ou l'année. Sommer les
        relevés mensuels d'une telle période rejouerait, en plus petit,
        l'erreur de grandeur que ce correctif supprime — le seuil du forfait
        s'exprime en palettes, pas en palettes-mois.
        """
        latest = self.env["wms.stock.snapshot"].search(
            self._wms_legacy_snapshot_domain(
                owner, period_first_date, period_last_date
            ),
            order="date desc",
            limit=1,
        )
        return latest.date

    def _wms_legacy_overrun_volume(
        self, tariff, period_first_date, period_last_date, owner
    ):
        """Volume de dépassement du calcul historique, en palettes.

        L'assiette est le relevé mensuel le plus récent de la période, pris
        comme un tout : toutes ses lignes — un emplacement, un produit, un
        lot chacune — composent le stock d'un même instant et s'additionnent.
        """
        billing_date = self._wms_legacy_billing_snapshot_date(
            owner, period_first_date, period_last_date
        )
        if not billing_date:
            # Se rabattre sur les lignes quotidiennes présentes facturerait
            # une assiette partielle sans que personne ne le sache ; mieux
            # vaut ne rien facturer et le dire. Niveau warning comme
            # l'assiette du Stock facturable vide plus haut dans ce fichier : une assiette
            # absente se voit, elle ne se devine pas.
            _logger.warning(
                "wms_3pl_billing: forfait (legacy, wms_forfait_overrun absent) "
                "owner=%s période=%s→%s — aucun relevé mensuel "
                "(wms.stock.snapshot, snapshot_type=monthly) sur la période : "
                "dépassement forfaitaire non facturé (volume 0).",
                owner.name,
                period_first_date,
                period_last_date,
            )
            return 0.0
        snapshots = self.env["wms.stock.snapshot"].search(
            self._wms_legacy_snapshot_domain(
                owner, period_first_date, period_last_date
            )
            + [("date", "=", billing_date)]
        )
        actual_pallets = sum(snapshots.mapped("qty"))
        overflow = max(0.0, actual_pallets - tariff.forfait_threshold)
        _logger.debug(
            "wms_3pl_billing: forfait (legacy, wms_forfait_overrun absent) "
            "owner=%s relevé=%s pallets=%.2f threshold=%.2f overflow=%.2f",
            owner.name,
            billing_date,
            actual_pallets,
            tariff.forfait_threshold,
            overflow,
        )
        return overflow

    def _wms_forfait_overflow_episodes(self, tariff, period_first_date, period_last_date, owner):
        """Dépassement forfaitaire via la machine à états (TASK-057).

        Le volume facturé du mois est le maximum (jamais la somme,
        INV-039) des ``sustained_overrun`` des épisodes facturables non
        encore facturés touchant la période. Un trou dans la série
        d'Occupation rend un volume nul : ``wms_forfait_overrun`` reporte le
        dépassement du mois (décision du 11 octobre 2026).

        Les épisodes candidats sont seulement mémorisés ici
        (:meth:`_wms_stash_pending_overrun_episodes`) — jamais marqués
        facturés à ce stade : ``account.move.line`` n'existe pas encore.
        Voir l'avertissement de sécurité transactionnelle de TASK-057 et
        son pendant déjà en place pour la couverture du risque
        (``_qty_insurance`` ci-dessus, TASK-055 F-1, INV-029) : le
        rapprochement définitif — et la pose de
        ``wms.overrun.episode.billed = True`` — se fait dans
        ``contract.contract._wms_link_overrun_episode_invoice_lines``, qui
        ne s'exécute que strictement après le succès réel de
        ``account.move.create()``.
        """
        self.ensure_one()
        volume, episodes = self._wms_billable_overrun_episodes(
            owner, period_first_date, period_last_date
        )
        if not volume:
            return 0.0
        if not tariff.rate_overflow:
            return 0.0
        self._wms_stash_pending_overrun_episodes(episodes)
        _logger.debug(
            "wms_3pl_billing: overrun owner=%s volume=%s episodes=%s rate_overflow=%.2f",
            owner.name,
            volume,
            episodes.ids,
            tariff.rate_overflow,
        )
        return volume * tariff.rate_overflow

    def _wms_billable_overrun_episodes(self, owner, period_first_date, period_last_date):
        """(volume retenu, épisodes) du mois — l'unique lecture de TASK-057.

        Point d'entrée partagé par les deux postes que le dépassement
        alimente : le dépassement lui-même (``_wms_forfait_overflow_
        episodes``) et sa couverture du risque (``_qty_overrun_
        insurance``). Les deux doivent facturer le MÊME volume ; leur donner
        chacun son appel les laisserait diverger à la première évolution de
        la qualification, et la couverture assurerait alors un surplus que le
        dépassement ne facture pas — ou l'inverse (failure mode (d) de TASK-077).

        Le volume est le maximum (jamais la somme, INV-039) des
        ``sustained_overrun`` — volume soutenu d'un épisode d'au moins 48 h,
        jamais le pic instantané. Rien n'est recalculé ici : la
        qualification appartient à ``wms.overrun.episode``.
        """
        self.ensure_one()
        # Episodes are financial evidence: business roles are deliberately
        # read-only. This private server-side billing path is the sole writer.
        Episode = (
            self.env["wms.overrun.episode"]
            .sudo()
            .with_company(self.contract_id.company_id)
        )
        return Episode._get_monthly_billable_overrun(
            owner.id, self.contract_id.id, period_first_date, period_last_date
        )

    def _wms_stash_pending_overrun_episodes(self, episodes, origin_month=False):
        """Mémoriser les épisodes candidats à la facturation du dépassement.

        Même patron transactionnel que
        :meth:`_wms_stash_pending_risk_coverage` : si aucune facture n'est
        jamais créée pour ce contrat (exception ailleurs dans le contrat,
        ``account.move.create()`` en échec), ces épisodes ne sont jamais
        mutés — l'entrée reste simplement non récupérée dans
        ``cr.precommit.data`` jusqu'à la fin de la transaction, sans effet
        sur la base (TASK-057, avertissement de sécurité transactionnelle).
        """
        self.ensure_one()
        data = self.env.cr.precommit.data.setdefault(_OVERRUN_PENDING_KEY, {})
        data[(self.id, origin_month)] = episodes

    def _wms_pop_pending_overrun_episodes(self, origin_month=False):
        """Récupérer et oublier les épisodes en attente de rapprochement."""
        self.ensure_one()
        data = self.env.cr.precommit.data.get(_OVERRUN_PENDING_KEY, {})
        return data.pop((self.id, origin_month), self.env["wms.overrun.episode"])

    def _wms_stash_forfait_split(self, forfait_amount, overflow_amount):
        """Mémoriser le découpage forfait / dépassement du calcul en cours."""
        self.ensure_one()
        data = self.env.cr.precommit.data.setdefault(_FORFAIT_SPLIT_PENDING_KEY, {})
        data[self.id] = (forfait_amount, overflow_amount)

    def _wms_pop_forfait_split(self, total):
        """Restituer (forfait, dépassement) du dernier ``_qty_forfait``.

        ``total`` est la quantité que ``_get_quantity_to_invoice`` vient de
        rendre : elle sert de repli si aucun découpage n'a été mémorisé —
        cas d'un ``qty_type`` forfaitaire sans configuration tarifaire, où
        la ligne vaut zéro, et cas d'un appelant tiers qui aurait court-
        circuité ``_qty_forfait``. Le repli attribue tout au forfait plutôt
        que d'inventer un dépassement : sur-facturer la rubrique B serait
        le défaut que cette tâche corrige, à l'envers.
        """
        self.ensure_one()
        data = self.env.cr.precommit.data.get(_FORFAIT_SPLIT_PENDING_KEY, {})
        return data.pop(self.id, (total, 0.0))

    # ── Couverture du risque sur dépassement (TASK-077) ────────────────

    def _wms_retained_overrun_pallets(
        self, tariff, period_first_date, period_last_date, owner
    ):
        """(palettes en dépassement retenues, épisodes) — résultat de TASK-057.

        Même aiguillage que :meth:`_wms_forfait_overflow` : la machine à
        états d'``wms_forfait_overrun`` quand elle est installée, le calcul
        de repli sinon. ``wms_3pl_billing`` ne dépend pas de
        ``wms_forfait_overrun`` (dépendance inverse, TASK-056), donc la couverture
        doit rester calculable seule. Sans épisodes, aucune valeur réelle du
        surplus n'est connue : la couverture est alors toujours estimée au prorata.
        """
        self.ensure_one()
        if "wms.overrun.episode" in self.env:
            return self._wms_billable_overrun_episodes(
                owner, period_first_date, period_last_date
            )
        volume = self._wms_legacy_overrun_volume(
            tariff, period_first_date, period_last_date, owner
        )
        return volume, None

    def _wms_declared_surplus_value(self, overrun_pallets, episodes):
        """Valeur réelle du surplus communiquée, ou 0,0 si elle ne l'est pas.

        « Si cette valeur n'est pas communiquée, elle est estimée au prorata » :
        cette méthode répond à la première moitié de la phrase. La
        valeur communiquée est celle que l'épisode a figée à partir des
        relevés d'Occupation (``wms.overrun.episode.surplus_declared_value``,
        INV-071 = ``sustained_overrun × surplus_avg_declared_value``) —
        lue, jamais réécrite, et jamais recomposée depuis les palettes.

        Plusieurs épisodes facturables dans le même mois : le volume facturé
        est celui d'un seul d'entre eux (le maximum, INV-039), donc la valeur
        du surplus retenue est celle de ce même épisode — jamais la somme des
        épisodes, qui compterait deux fois un surplus dont une seule
        occurrence est facturée. Si plusieurs épisodes portent ce volume, le
        plus élevé l'emporte : sous-assurer un surplus attesté serait le
        défaut le plus coûteux des deux.
        """
        if not episodes:
            return 0.0
        deciding = episodes.filtered(
            lambda episode: episode.sustained_overrun == overrun_pallets
        )
        values = (deciding or episodes).mapped("surplus_declared_value")
        return max(values) if values else 0.0

    def _qty_overrun_insurance(self, tariff, period_first_date, period_last_date):
        """Couverture du risque sur le dépassement — poste RISK-OVR.

        Renvoie un montant en dirhams contre un ``price_unit`` de 1, comme
        ``_qty_forfait`` et ``_qty_insurance``.

        Formule de référence, dans son ordre de facteurs :

            Couverture du risque sur dépassement =
                (Nombre de palettes en dépassement / Nombre de palettes
                 contractuelles)
              × Valeur déclarée contractuelle
              × Taux de couverture du risque

        soit, sur l'exemple de référence : (500 / 1 000) × 1 000 000 DH × 0,17 %
        = 850,00 DH.

        INV-114 — la valeur réelle du surplus et son estimation au prorata
        sont EXCLUSIVES : dès que la valeur réelle est communiquée, elle
        remplace l'estimation, elle ne s'y ajoute pas. Les additionner
        facturerait deux fois le même risque.

        INV-116 — ce poste n'hérite pas de la règle « une seule fois pour la
        durée de vie » de RISK (``_qty_insurance``, TASK-055) : il n'y a ici
        aucun drapeau « déjà facturé » sur la palette, parce que la
        couverture suit l'épisode de dépassement et non la marchandise. Un
        dépassement qui revient le mois suivant est un nouvel épisode, donc
        un nouveau risque à couvrir.
        """
        self.ensure_one()
        owner = self._get_owner()
        if not owner:
            return 0.0

        overrun_pallets, episodes = self._wms_retained_overrun_pallets(
            tariff, period_first_date, period_last_date, owner
        )
        return self._wms_overrun_insurance_amount(
            tariff, overrun_pallets, episodes, period_first_date, period_last_date
        )

    def _wms_overrun_insurance_amount(
        self,
        tariff,
        overrun_pallets,
        episodes,
        period_first_date,
        period_last_date,
        origin_month=False,
        rate=None,
    ):
        """Montant RISK-OVR d'un volume retenu ; sa base est mémorisée pour
        la ligne de la période, ou celle du mois d'origine reporté. ``rate`` :
        le taux de ce mois-là, sinon celui du contrat."""
        self.ensure_one()
        if not overrun_pallets:
            # Dépassement nul : il n'y a pas de surplus, donc pas de risque
            # sur le surplus. Aucune ligne — pas une ligne à zéro : la
            # relaxation des services accessoires (INV-111) vaut pour une prestation rendue à
            # tarif nul, jamais pour une absence de fait générateur.
            return 0.0

        contract = self.contract_id
        currency = contract.currency_id or contract.company_id.currency_id
        if rate is None:
            rate = contract.wms_risk_coverage_rate
        contractual_pallets = tariff.forfait_threshold
        contractual_value = tariff.forfait_declared_value
        real_value = self._wms_declared_surplus_value(overrun_pallets, episodes)
        if real_value < 0:
            # Épisode figé avant le plancher des relevés : une valeur négative
            # n'est pas une valeur communiquée, la couverture l'estime.
            _logger.warning(
                "wms_3pl_billing: épisode de dépassement à valeur déclarée "
                "négative sur le contrat %s (période %s→%s) : couverture "
                "estimée au prorata contractuel.",
                contract.name,
                period_first_date,
                period_last_date,
            )

        if real_value > 0:
            basis = "real"
            surplus_value = real_value
        else:
            basis = "estimated"
            if not contractual_pallets or not contractual_value:
                # Division par zéro évitée — et le cas signalé plutôt que
                # silencieux : sans référentiel contractuel, la couverture n'a pas
                # de quoi estimer, et une couverture à zéro passée sous
                # silence laisserait l'entrepôt assurer un surplus gratuitement.
                _logger.warning(
                    "wms_3pl_billing: couverture du risque sur dépassement "
                    "non calculable pour le contrat %s (période %s→%s) : le "
                    "modèle tarifaire Forfait ne porte pas de palettes "
                    "contractuelles (%s) et/ou de valeur déclarée "
                    "contractuelle. Dépassement retenu : %s palettes, non "
                    "couvertes.",
                    contract.name,
                    period_first_date,
                    period_last_date,
                    contractual_pallets,
                    overrun_pallets,
                )
                return 0.0
            surplus_value = (overrun_pallets / contractual_pallets) * contractual_value

        amount = currency.round(surplus_value * (rate / 100.0))
        if not rate:
            _logger.warning(
                "wms_3pl_billing: taux de couverture du risque nul sur le "
                "contrat %s — la couverture du risque sur dépassement "
                "de la période %s→%s est facturée à zéro.",
                contract.name,
                period_first_date,
                period_last_date,
            )

        self._wms_stash_overrun_insurance_basis(
            {
                "wms_surplus_basis": basis,
                "wms_surplus_overrun_pallets": overrun_pallets,
                "wms_surplus_value": surplus_value,
                "wms_surplus_rate": rate,
            },
            origin_month,
        )
        # Observabilité (TASK-077) : la base retenue, le volume et le montant
        # au niveau info ; la valeur déclarée est une donnée sensible et ne
        # sort qu'en debug.
        _logger.info(
            "wms_3pl_billing: couverture du risque sur dépassement "
            "contrat=%s période=%s→%s base=%s épisodes=%s "
            "palettes_en_dépassement=%s montant=%.2f",
            contract.name,
            period_first_date,
            period_last_date,
            basis,
            episodes.ids if episodes else [],
            overrun_pallets,
            amount,
        )
        _logger.debug(
            "wms_3pl_billing: couverture du risque sur dépassement "
            "contrat=%s valeur_du_surplus=%.2f valeur_contractuelle=%.2f "
            "palettes_contractuelles=%s taux=%s%%",
            contract.name,
            surplus_value,
            contractual_value,
            contractual_pallets,
            rate,
        )
        return amount

    def _wms_stash_overrun_insurance_basis(self, basis_vals, origin_month=False):
        """Mémoriser la base retenue par le dernier ``_qty_overrun_insurance``.

        Même canal transactionnel que :meth:`_wms_stash_forfait_split` :
        ``account.move.line`` n'existe pas encore quand le montant est
        calculé, et ces valeurs doivent atterrir sur la ligne qui le
        facturera pour qu'une régularisation ultérieure sache sur quoi elle
        régularise (INV-115).
        """
        self.ensure_one()
        data = self.env.cr.precommit.data.setdefault(
            _OVERRUN_INSURANCE_PENDING_KEY, {}
        )
        data[(self.id, origin_month)] = basis_vals

    def _wms_pop_overrun_insurance_basis(self, origin_month=False):
        """Récupérer et oublier la base retenue, ou ``{}`` s'il n'y en a pas."""
        self.ensure_one()
        data = self.env.cr.precommit.data.get(_OVERRUN_INSURANCE_PENDING_KEY, {})
        return data.pop((self.id, origin_month), {})

    # ── Services accessoires (TASK-076) ───────────────────────────────

    def _wms_service_events(self, period_first_date, period_last_date):
        """Les prestations confirmées de la période pour cette ligne (INV-112).

        Le rapprochement se fait sur le *contrat*, jamais sur le seul client :
        un client qui a deux contrats verrait sinon chaque prestation facturée
        deux fois. Et seul l'état ``confirmed`` compte — une proposition
        automatique que personne n'a validée n'a été attestée par personne.
        """
        self.ensure_one()
        return self._wms_unbilled_service_events(
            [("date", ">=", period_first_date), ("date", "<=", period_last_date)]
        )

    def _wms_unbilled_service_events(self, date_domain):
        """Les prestations confirmées de la ligne qu'aucune facture ne porte."""
        self.ensure_one()
        if not self.wms_service_catalog_id:
            return self.env["wms.service.event"]
        return self.env["wms.service.event"].search(
            [
                ("contract_id", "=", self.contract_id.id),
                ("catalog_id", "=", self.wms_service_catalog_id.id),
                ("state", "=", WMS_BILLABLE_SERVICE_STATE),
                *date_domain,
                *WMS_UNBILLED_SERVICE_DOMAIN,
            ]
        )

    def _wms_stash_pending_service_events(self, events, origin_month=False):
        """Même patron que la couverture du risque : les prestations comptées
        ne sont rattachées à leur ligne qu'après la création de la facture."""
        self.ensure_one()
        data = self.env.cr.precommit.data.setdefault(_SERVICE_PENDING_KEY, {})
        data[(self.id, origin_month)] = events

    def _wms_pop_pending_service_events(self, origin_month=False):
        self.ensure_one()
        data = self.env.cr.precommit.data.get(_SERVICE_PENDING_KEY, {})
        return data.pop((self.id, origin_month), self.env["wms.service.event"])

    # ── Éléments arrivés après la facture de leur mois (11 octobre 2026) ──

    def _wms_late_months(self, period_first_date):
        """Ce qui reste à facturer d'avant la période, par mois d'origine.

        Une prestation confirmée ou une palette reçue datée d'un mois déjà
        facturé, mais saisie après sa facture, se facture sur la suivante.
        Seuls les éléments datés du début du contrat à la veille de la
        période comptent. Rend ``[(premier jour du mois, quantité)]`` et
        mémorise les éléments comptés, rattachés après la création de la
        facture. Une palette se facture au taux négocié du contrat, relu à la
        facturation, et seulement si un tarif de couverture était en vigueur
        le jour de sa réception (la première version vaut depuis toujours) ;
        le montant n'est figé qu'une fois facturé.
        """
        self.ensure_one()
        if self.qty_type in ("wms_forfait", "wms_overrun_insurance"):
            return self._wms_deferred_overrun_months(period_first_date)
        items = self._wms_late_items(period_first_date)
        if not items:
            return []
        line = self.with_company(self.contract_id.company_id)
        line._check_contract_validated()
        is_service = line.qty_type == "wms_service"
        Basis = self.env["wms.billing.stock.basis"]

        def month_of(item):
            # Le mois métier de la réception, celui dont la période l'aurait
            # facturée (``wms.billing.stock.basis._wms_period_bounds``).
            day = (
                item.date
                if is_service
                else Basis._wms_business_date(
                    item.reception_datetime, line.contract_id.company_id
                )
            )
            return day.replace(day=1)

        months = []
        for month in sorted({month_of(item) for item in items}):
            month_items = items.filtered(lambda item, month=month: month_of(item) == month)
            if is_service:
                line._wms_stash_pending_service_events(month_items, month)
                months.append((month, sum(month_items.mapped("quantity"))))
                continue
            if not line._get_tariff_config(month):
                continue
            for pallet in month_items:
                pallet._wms_check_ready_for_risk_coverage()
            month_items._wms_refresh_risk_coverage_amount()
            line._wms_stash_pending_risk_coverage(month_items, month)
            months.append((month, sum(month_items.mapped("risk_coverage_amount"))))
        return months

    def _wms_deferred_overrun_months(self, period_first_date):
        """La régularisation d'un mois ouvert pour un trou dans la série
        d'Occupation (décision du 11 octobre 2026) : ce que le mois aurait dû
        facturer sur la série complète, au tarif et au taux de son mois, moins
        ce que sa facture a porté. Jamais négatif."""
        self.ensure_one()
        if "wms.overrun.episode" not in self.env:
            return []
        line = self.with_company(self.contract_id.company_id)
        # Même accès que _wms_billable_overrun_episodes : preuve financière,
        # lue par ce seul chemin serveur de facturation.
        Episode = self.env["wms.overrun.episode"].sudo().with_company(
            self.contract_id.company_id
        )
        months = []
        owner = self._get_owner()
        if not owner:
            return months
        forfait_lines = self.contract_id.contract_line_ids.filtered(
            lambda other: other.qty_type == "wms_forfait" and not other.is_canceled
        )
        if self.qty_type == "wms_overrun_insurance" and not forfait_lines:
            # Sans ligne de forfait, le dépassement reporté ne part pas et son
            # report reste ouvert : sa couverture partirait à chaque facture.
            return months
        for (
            month,
            volume,
            episodes,
            rate,
            billed_overrun,
            billed_insurance,
            risk_billable,
        ) in Episode._get_regularised_overrun(
            owner.id, self.contract_id.id, period_first_date
        ):
            tariff = line._get_tariff_config(month)
            if not tariff:
                continue
            if line.qty_type == "wms_forfait":
                # Le volume du mois est un maximum, au tarif de dépassement du
                # mois ; ce que les factures non annulées portent déjà s'en déduit.
                due = volume * tariff.rate_overflow - billed_overrun
            elif not risk_billable:
                # Le mois ne facturait pas de RISK-OVR : rien n'est dû.
                continue
            else:
                amount = line._wms_overrun_insurance_amount(
                    tariff,
                    volume,
                    episodes,
                    month,
                    fields.Date.end_of(month, "month"),
                    origin_month=month,
                    rate=rate,
                )
                # Le mois ne se clôt que si sa couverture due est facturée.
                self.env.cr.precommit.data.setdefault(
                    _DEFERRED_INSURANCE_DUE_KEY, {}
                )[(self.contract_id.id, month)] = amount
                due = amount - billed_insurance
            if due < 0:
                _logger.warning(
                    "wms_3pl_billing: régularisation négative ignorée, contrat %s "
                    "mois %s poste %s : %.2f",
                    self.contract_id.name,
                    month,
                    line.qty_type,
                    due,
                )
            if due > 0:
                months.append((month, due))
        return months

    def _wms_late_items(self, period_first_date):
        """Les éléments non facturés datés du contrat avant la période.

        Lecture seule : ni mémorisation ni contrôle. Bornés par le début et
        la fin du contrat : un contrat terminé facture encore ses retards,
        jamais ce qui a suivi sa fin.
        """
        self.ensure_one()
        line = self.with_company(self.contract_id.company_id)
        if line.qty_type == "wms_service":
            empty = self.env["wms.service.event"]
        elif line.qty_type == "wms_insurance":
            empty = self.env["wms.pallet"]
        else:
            return None
        since, end = line.contract_id._wms_billing_bounds(line.contract_id)
        before = period_first_date
        if end:
            before = min(before, end + timedelta(days=1))
        if since and since >= before:
            return empty
        if line.qty_type == "wms_insurance":
            return line._wms_late_risk_coverage_pallets(since, before)
        date_domain = [("date", "<", before)]
        if since:
            date_domain.append(("date", ">=", since))
        return line._wms_unbilled_service_events(date_domain)

    def _wms_late_risk_coverage_pallets(self, since, before):
        """Palettes reçues avant la période dont la couverture reste à facturer."""
        owner = self._get_owner()
        if not owner:
            return self.env["wms.pallet"]
        company = self.contract_id.company_id
        Basis = self.env["wms.billing.stock.basis"]
        domain = [
            ("owner_id", "=", owner.id),
            ("company_id", "=", company.id),
            ("state", "in", WMS_PALLET_RECEIVED_STATES),
            ("risk_coverage_invoiced", "=", False),
            ("reception_datetime", "<", Basis._wms_day_start(before, company)),
        ]
        if since:
            domain.append(
                ("reception_datetime", ">=", Basis._wms_day_start(since, company))
            )
        return self.env["wms.pallet"].search(domain)

    def _qty_services(self, period_first_date, period_last_date):
        """Quantité SERV de la période : la somme des prestations rendues.

        Une quantité, pas un montant — contrairement à ``_qty_forfait`` et
        ``_qty_insurance`` qui renvoient des dirhams contre un ``price_unit``
        de 1. Le catalogue tarife à l'unité (« Palette », « Intervention / heure »,
        « Étiquette / palette ») et le CGI marocain (art. 145-III-5°) exige
        « les prix, quantité et nature » : une ligne « Filmage, 3, 40,00 DH »
        les énonce, une ligne « Filmage, 120, 1,00 DH » non.
        """
        self.ensure_one()
        events = self._wms_service_events(period_first_date, period_last_date)
        self._wms_stash_pending_service_events(events)
        qty = sum(events.mapped("quantity"))
        _logger.debug(
            "wms_3pl_billing: SERV line %s service=%s period=%s→%s events=%s qty=%s",
            self.id,
            self.wms_service_catalog_id.code,
            period_first_date,
            period_last_date,
            len(events),
            qty,
        )
        return qty

    def _wms_service_line_is_billable(self, period_first_date, period_last_date):
        """Une ligne SERV doit-elle figurer sur la facture (INV-111) ?

        La règle d'affichage — « Si la valeur 0 ; la ligne doit être affichée dans
        la fac / si libre non » — s'applique ici et nulle part ailleurs. Une
        prestation *rendue* reste visible même tarifée à zéro : c'est la preuve
        qu'elle a eu lieu, et sa gratuité est un geste commercial que le client
        doit voir. La supprimer « parce qu'elle est nulle » viole cette règle.

        La décision se prend donc sur l'existence d'un événement confirmé, et
        jamais sur un montant : c'est la même règle que pour la rubrique A/B
        (INV-110) — la classification appartient à la ligne, pas à sa valeur.

        Trois cas restent négatifs, et ce sont bien des absences :
        - aucune prestation rendue ce mois-ci — la règle vise une prestation
          rendue à tarif nul, pas une absence de prestation ;
        - prestation absente du contrat — il n'y a alors aucune ligne du tout,
          traité en amont (INV-111) ;
        - tarif nul sur une prestation dont le catalogue coche « ne pas
          afficher à zéro » — la seconde lecture du « si libre non »,
          paramétrable prestation par prestation.
        """
        self.ensure_one()
        if not self._wms_service_events(period_first_date, period_last_date):
            return False
        if self.price_unit:
            return True
        return self.wms_service_catalog_id.show_when_zero
