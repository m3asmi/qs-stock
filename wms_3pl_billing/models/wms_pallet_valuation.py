# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Mode de valorisation et couverture du risque, par palette.

Cette extension porte tout le calcul financier sur ``wms.pallet`` — mode de
valorisation, prix unitaire au kg, valeur déclarée, montant de couverture du
risque — pour que ``wms_pallet`` lui-même reste indépendant de la
facturation (module_map de TASK-055 : « via une extension déclarée dans
wms_3pl_billing pour ne pas faire dépendre wms_pallet de la facturation »).

INV-032 : rien ici ne touche la comptabilité. Aucun champ de ce
fichier n'écrit dans ``stock.valuation.layer`` (renommé ``product.value`` en
Odoo 19), ne modifie ``product.standard_price``, ni ne crée d'écriture
comptable — la seule trace comptable de la couverture du risque est la
ligne de facture explicite produite par ``contract.line._qty_insurance``
(voir contract_line.py), jamais un effet de bord de ce modèle.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from ._evidence_capability import (
    has_prior_risk_coverage_capability,
    has_risk_link_capability,
)

# Champs restreints en écriture après facturation de la couverture du risque
# (« Modification valeur — Autorisation restreinte + historique »).
_RESTRICTED_AFTER_INVOICE_FIELDS = {"declared_value", "unit_price_kg"}

# Geler `declared_value` sans geler ce qui la détermine ne gèle rien : c'est un
# champ calculé stocké et `_compute_declared_value` la reprend de
# `valuation_mode` et de `weight`, qu'un magasinier écrirait à sa place. Et
# `picking_id` porte la borne elle-même : un Many2one sans garde se délie, se
# modifie et se relie. Ces trois champs suivent donc la porte de la valeur
# qu'ils commandent.
_VALUATION_EVIDENCE_FIELDS = _RESTRICTED_AFTER_INVOICE_FIELDS | {
    "valuation_mode",
    "weight",
    "picking_id",
}

# Non-serializable: an RPC caller cannot forge it through the context. Held only
# by _wms_release_risk_coverage, the release of a never-posted draft.
_RISK_COVERAGE_RELEASE_TOKEN = object()
# Same, held only by _wms_release_credited_risk_coverage: the release of a fully
# credited coverage when the pallet's client changes.
_RISK_COVERAGE_CREDITED_RELEASE_TOKEN = object()


class WmsPallet(models.Model):
    _inherit = "wms.pallet"

    valuation_mode = fields.Selection(
        selection=[
            ("weight", "Poids × P.U./kg"),
            ("declared_value", "Valeur déclarée par palette"),
        ],
        string="Mode de valorisation",
        default="weight",
        required=True,
        tracking=True,
        help="Poids × P.U./kg par défaut, ou valeur déclarée par palette en "
        "option. La bascule reste possible à tout moment tant que la "
        "couverture du risque n'a pas été facturée.",
    )
    # Un prix unitaire, pas un montant : comme ``standard_price`` ou
    # ``price_unit`` chez Odoo, un Float à précision nommée. En Monetary, il
    # était arrondi au centime (0,125 → 0,13 : 1 000 kg valorisés 130 au lieu
    # de 125). Seuls les montants qui en découlent s'arrondissent au centime.
    # Précision propre : « Product Price » n'a que 2 décimales par défaut.
    unit_price_kg = fields.Float(
        string="P.U./kg",
        digits="WMS Price per kg",
        tracking=True,
        help="Prix unitaire au kilogramme, utilisé en mode « Poids ».",
    )
    # ``declared_value`` existe déjà sur wms.pallet (TASK-051) comme simple
    # saisie ; cette extension le rend calculé selon le mode, tout en
    # préservant la saisie manuelle en mode ``declared_value`` grâce à
    # l'inverse ci-dessous.
    declared_value = fields.Monetary(
        compute="_compute_declared_value",
        inverse="_inverse_declared_value",
        store=True,
        tracking=True,
        help="Valeur déclarée par la palette : calculée en mode « Poids » "
        "(poids × P.U./kg), saisie en mode « Valeur déclarée ». Base de "
        "la couverture du risque — jamais un coût de revient.",
    )
    risk_coverage_amount = fields.Monetary(
        string="Couverture du risque",
        compute="_compute_risk_coverage_amount",
        store=True,
        currency_field="currency_id",
        help="Declared_value × taux. Le taux est résolu contrat → société → "
        "0,17 % par défaut.",
    )
    risk_coverage_invoiced = fields.Boolean(
        string="Couverture facturée",
        default=False,
        copy=False,
        help="Drapeau de facturation unique (« Répétition mensuelle : Non »). "
        "Passe à True une seule fois, à la première entrée, et n'en "
        "revient que si sa facture, encore brouillon et jamais "
        "comptabilisée, est annulée, ou si le client de la palette change "
        "une fois cette facture entièrement créditée : la fin de mois la "
        "refacture alors.",
    )
    risk_coverage_invoice_line_id = fields.Many2one(
        comodel_name="account.move.line",
        string="Ligne de facture (couverture)",
        copy=False,
        readonly=True,
        help="Ligne de facture ayant réglé la couverture du risque de cette "
        "palette. Plusieurs palettes d'une même période partagent la même "
        "ligne agrégée.",
    )

    # ── Calcul ──────────────────────────────────────────────────────────

    @api.depends("valuation_mode", "weight", "unit_price_kg")
    def _compute_declared_value(self):
        for pallet in self:
            if pallet.valuation_mode == "weight":
                if pallet.weight and pallet.unit_price_kg:
                    pallet.declared_value = pallet.weight * pallet.unit_price_kg
                else:
                    # Pas de valorisation à zéro silencieuse : le montant
                    # reste à 0 ici (une palette sans valeur déclarée
                    # est acceptée, non bloquante), mais toute tentative de
                    # facturer sa couverture dans cet état lève une erreur
                    # explicite (_wms_check_ready_for_risk_coverage).
                    pallet.declared_value = 0.0
            else:
                # Mode « Valeur déclarée » : la valeur est saisie par
                # l'utilisateur (voir _inverse_declared_value). On ne la
                # recalcule jamais ici — se réassigner soi-même préserve la
                # dernière valeur connue tant que ce n'est pas le mode
                # « Poids » qui pilote le champ.
                pallet.declared_value = pallet.declared_value

    def _inverse_declared_value(self):
        """Autorise la saisie manuelle en mode « Valeur déclarée ».

        La valeur assignée est déjà persistée par le mécanisme standard
        d'écriture d'un champ stocké ; cet inverse n'a rien à recopier
        ailleurs — il existe uniquement pour lever le readonly implicite
        d'un champ calculé et permettre la saisie utilisateur.
        """
        return

    @api.constrains("unit_price_kg")
    def _check_unit_price_kg_non_negative(self):
        """En mode « Poids », la valeur déclarée est poids × P.U./kg : un prix
        négatif rendrait négative la valeur assurée, que ``wms_pallet`` refuse
        en saisie directe. Zéro reste permis (voir
        _wms_check_ready_for_risk_coverage)."""
        for pallet in self:
            if pallet.unit_price_kg < 0:
                raise ValidationError(
                    _("Pallet %s: the price per kilogram cannot be negative.", pallet.name)
                )

    @api.depends("declared_value", "owner_id", "company_id", "reception_datetime")
    def _compute_risk_coverage_amount(self):
        for pallet in self:
            if pallet.risk_coverage_invoice_line_id:
                # Facturée : la palette garde le montant que porte sa facture.
                # Une valeur, un client ou une date corrigés ensuite ne le
                # réécrivent pas ; seules les deux libérations d'INV-029 (un
                # brouillon jamais comptabilisé annulé, un changement de client
                # après un avoir entier), qui retirent le lien, le rendent au
                # calcul.
                pallet.risk_coverage_amount = pallet.risk_coverage_amount
                continue
            rate = pallet._wms_resolve_risk_coverage_rate()
            pallet.risk_coverage_amount = (pallet.declared_value or 0.0) * (
                rate / 100.0
            )

    def _wms_resolve_risk_coverage_rate(self):
        """Taux de couverture : contrat du client → société → repli (INV-031).

        Le taux facturé est le taux négocié du contrat
        (``wms_risk_coverage_rate``, dont la société donne le défaut), comme
        pour RISK-OVR — décision du 17 octobre 2026 : la grille tarifaire ne
        garde que l'historique daté, elle n'est plus la source du taux. Le
        contrat est celui dont une version « insurance » est en vigueur le
        jour de la première entrée, dont le mois est celui où la couverture se
        facture (``contract_line._qty_insurance``) ; avant réception, celle du
        jour. Seul compte le contrat qui couvre ce jour (ses bornes de
        facturation) : un contrat échu du client ne donne plus son taux.
        """
        self.ensure_one()
        if self.owner_id:
            on_date = (
                # Le jour métier : le mois de la réception est celui de la
                # période qui la facture.
                self.env["wms.billing.stock.basis"]._wms_business_date(
                    self.reception_datetime, self.company_id
                )
                if self.reception_datetime
                else fields.Date.context_today(self)
            )
            tariff = (
                self.env["wms.tariff.config"]
                ._wms_in_force(
                    [
                        ("contract_id.partner_id", "=", self.owner_id.id),
                        ("contract_id.company_id", "=", self.company_id.id),
                        ("tariff_model", "=", "insurance"),
                    ],
                    on_date,
                )
                .filtered(
                    lambda version: version.contract_id._wms_billing_window(
                        on_date, on_date
                    )
                )[:1]
            )
            if tariff:
                return tariff.contract_id.wms_risk_coverage_rate
        if self.company_id.wms_taux_assurance:
            return self.company_id.wms_taux_assurance
        return self._wms_default_risk_coverage_rate()

    def _wms_refresh_risk_coverage_amount(self):
        """Recompute the coverage of the pallets not yet invoiced, at billing.

        The stored amount only follows the pallet's own fields: a coverage
        tariff validated after the reception — the first version applies
        since always — or a contract rate renegotiated since would otherwise
        leave it at the rate resolved before.
        An invoiced pallet keeps the amount its invoice carries.
        """
        pending = self.filtered(lambda pallet: not pallet.risk_coverage_invoiced)
        field = self._fields["risk_coverage_amount"]
        self.env.add_to_compute(field, pending)
        pending._recompute_recordset([field.name])
        # A forced recomputation does not reach what depends on the amount,
        # the estimated insurance of the pallets' receptions.
        pending.modified([field.name])

    def _wms_default_risk_coverage_rate(self):
        """Taux de repli quand ni le contrat ni la société n'en fournissent un.

        Aucun au métier : la couche client pose le sien.
        """
        return 0.0

    def _wms_check_ready_for_risk_coverage(self):
        """Erreur explicite plutôt qu'une couverture à zéro silencieuse.

        Appelé au moment de facturer la couverture (contract_line.py), pas
        à chaque écriture : une palette en cours de saisie doit pouvoir
        rester incomplète sans bloquer sa sauvegarde.
        """
        self.ensure_one()
        # Une palette stockée avant le contrôle de wms_pallet peut porter une
        # valeur négative : sa couverture serait facturée en négatif.
        if self.declared_value < 0:
            raise UserError(
                _(
                    "Pallet %(name)s has a negative declared value: its risk "
                    "coverage cannot be billed. Correct the declared value.",
                    name=self.name,
                )
            )
        if self.valuation_mode == "declared_value" and not self.declared_value:
            raise UserError(
                _(
                    "Pallet %(name)s has a zero declared value: its risk coverage "
                    "would be billed at zero. Enter its declared value, or switch "
                    "it to the weight mode.",
                    name=self.name,
                )
            )
        if self.valuation_mode == "weight" and (
            not self.weight or not self.unit_price_kg
        ):
            raise UserError(
                _(
                    "La palette %(name)s est en mode « Poids » mais n'a ni "
                    "poids ni P.U./kg renseigné : la couverture du risque "
                    "ne peut pas être calculée. Complétez le poids et le "
                    "P.U./kg, ou basculez la palette en mode « Valeur "
                    "déclarée ».",
                    name=self.name,
                )
            )

    # ── Bascule de mode et restriction d'écriture post-facturation ───────

    def _wms_valuation_gate_open(self):
        """Existing tariff exception for invoiced evidence without a done reception."""
        return self.env.su or self.env.user.has_group(
            "wms_security.group_tariff_validate"
        )

    def _wms_post_validation_gate_open(self):
        """Right to correct a pallet tied to a validated reception."""
        return self.env.su or self.env.user.has_group(
            "wms_security.group_declared_value_after_validation"
        )

    def _wms_check_created_on_validated_reception(self, vals_list):
        """Ajouter une palette à une réception validée en change la valeur
        déclarée agrégée, exactement comme en modifier une déjà liée : la
        borne vaut donc aussi à la création, sans quoi il suffit de créer la
        palette directement sur la réception close.
        """
        if self._wms_post_validation_gate_open():
            return
        default_picking_id = self.default_get(["picking_id"]).get("picking_id")
        picking_ids = {
            vals.get("picking_id", default_picking_id)
            for vals in vals_list
            if vals.get("picking_id", default_picking_id)
        }
        if not picking_ids:
            return
        validated = (
            self.env["stock.picking"]
            .browse(sorted(picking_ids))
            .filtered(lambda picking: picking.state == "done")
        )
        if validated:
            raise UserError(
                _(
                    "La réception %(picking)s est déjà validée : une palette "
                    "ne peut plus y être ajoutée que par un profil habilité "
                    "(Valeur déclarée après validation).",
                    picking=", ".join(validated.mapped("name")),
                )
            )

    @api.model_create_multi
    def create(self, vals_list):
        server_fields = {
            "risk_coverage_invoiced",
            "risk_coverage_invoice_line_id",
        }
        prior_coverage = has_prior_risk_coverage_capability(self)
        if any(
            server_fields & vals.keys()
            # Seule exception : une palette du stock d'ouverture naît facturée,
            # sans ligne de facture Odoo (capacité de la reprise du stock).
            and not (
                prior_coverage
                and vals.keys() & server_fields == {"risk_coverage_invoiced"}
                and vals["risk_coverage_invoiced"] is True
            )
            for vals in vals_list
        ):
            raise UserError(
                _(
                    "Risk-coverage billing fields are server-managed and "
                    "cannot be supplied when creating a pallet."
                )
            )
        self._wms_check_created_on_validated_reception(vals_list)
        if "default_valuation_mode" not in self.env.context:
            for vals in vals_list:
                # Une palette qui arrive avec sa valeur déclarée (listing
                # client) et sans P.U./kg n'a que cette valeur pour base : en
                # mode « Poids », mode par défaut, sa couverture serait
                # incalculable et la facture de son contrat refusée.
                if (
                    "valuation_mode" not in vals
                    and vals.get("declared_value")
                    and not vals.get("unit_price_kg")
                ):
                    vals["valuation_mode"] = "declared_value"
        return super().create(vals_list)

    def _wms_check_risk_link_transition(self, vals):
        transition_fields = {
            "risk_coverage_invoiced",
            "risk_coverage_invoice_line_id",
        }
        transition_touched = transition_fields & vals.keys()
        release_token = self.env.context.get("_wms_risk_coverage_release")
        if transition_touched and release_token is _RISK_COVERAGE_RELEASE_TOKEN:
            self._wms_check_risk_coverage_release(vals)
        elif (
            transition_touched
            and release_token is _RISK_COVERAGE_CREDITED_RELEASE_TOKEN
        ):
            self._wms_check_credited_risk_coverage_release(vals)
        elif transition_touched:
            if not has_risk_link_capability(self):
                raise UserError(
                    _(
                        "Risk-coverage billing fields can only be set by the "
                        "internal invoice-linking transition."
                    )
                )
            if (
                vals.get("risk_coverage_invoiced") is not True
                or not vals.get("risk_coverage_invoice_line_id")
                or self.filtered(
                    lambda pallet: (
                        pallet.risk_coverage_invoiced
                        or pallet.risk_coverage_invoice_line_id
                    )
                )
            ):
                raise UserError(
                    _(
                        "Risk coverage can only transition once from unbilled "
                        "to billed with its definitive invoice line."
                    )
                )

    def _wms_check_risk_coverage_release(self, vals):
        """INV-029 : à sens unique, sauf deux libérations, chacune tenue par
        son propre jeton serveur. Celle-ci : un brouillon jamais comptabilisé,
        que l'on annule ; sa couverture revient à la fin de mois. L'autre :
        ``_wms_check_credited_risk_coverage_release``."""
        moves = self.sudo().risk_coverage_invoice_line_id.move_id
        if (
            vals != {"risk_coverage_invoiced": False, "risk_coverage_invoice_line_id": False}
            # Palette par palette : mapped() d'un many2one perd les vides.
            or not all(pallet.risk_coverage_invoice_line_id for pallet in self.sudo())
            or not all(move._wms_is_never_posted_draft() for move in moves)
        ):
            raise UserError(
                _(
                    "Risk coverage can only be released by the cancellation of "
                    "a draft invoice that was never posted."
                )
            )

    def _wms_check_credited_risk_coverage_release(self, vals):
        """INV-029, seconde libération : la couverture d'une palette dont le
        client change, réglée par une facture entièrement créditée
        (``_wms_is_fully_reversed``). Seul ``write`` la demande, après le
        changement de client (``_wms_release_credited_risk_coverage``)."""
        moves = self.sudo().risk_coverage_invoice_line_id.move_id
        if (
            vals != {"risk_coverage_invoiced": False, "risk_coverage_invoice_line_id": False}
            or not all(pallet.risk_coverage_invoice_line_id for pallet in self.sudo())
            or not all(move._wms_is_fully_reversed() for move in moves)
        ):
            raise UserError(
                _(
                    "Risk coverage can only be released by a change of client "
                    "once its invoice is fully credited."
                )
            )

    def _wms_release_credited_risk_coverage(self):
        """Rendre à la facturation la couverture de ces palettes, dont le
        client vient de changer et dont la facture de couverture est
        entièrement créditée : la fin de mois du nouveau client la facture, à
        l'arrivée ou en retard (``contract.line._wms_late_risk_coverage_pallets``).
        La facture créditée et ses avoirs restent tels quels.

        Le montant suit la règle de ``_compute_risk_coverage_amount`` : figé
        tant que la palette est liée à sa ligne de facture, rendu au calcul
        quand le lien tombe. Il est donc recalculé ici, au taux du contrat du
        nouveau client, comme la facturation le referait
        (``_wms_refresh_risk_coverage_amount``) : le montant figé appartient à
        la facture de l'ancien client, qui est créditée.

        sudo : qui corrige le client n'écrit pas ces champs serveur."""
        pallets = self.sudo().with_context(
            _wms_risk_coverage_release=_RISK_COVERAGE_CREDITED_RELEASE_TOKEN
        )
        pallets.write(
            {"risk_coverage_invoiced": False, "risk_coverage_invoice_line_id": False}
        )
        pallets._wms_refresh_risk_coverage_amount()

    @api.model
    def _wms_release_risk_coverage(self, invoice_lines):
        """Rendre à la facturation la couverture réglée par ces lignes, qui
        appartiennent à un brouillon jamais comptabilisé (vérifié à l'écriture).

        sudo : qui annule la facture n'écrit pas forcément les palettes."""
        pallets = self.sudo().with_context(active_test=False).search(
            [("risk_coverage_invoice_line_id", "in", invoice_lines.ids)]
        )
        pallets.with_context(
            _wms_risk_coverage_release=_RISK_COVERAGE_RELEASE_TOKEN
        ).write({"risk_coverage_invoiced": False, "risk_coverage_invoice_line_id": False})
        return pallets

    def _wms_check_valuation_mode_write(self, vals):
        if "valuation_mode" in vals:
            locked = self.filtered("risk_coverage_invoiced")
            if locked:
                raise UserError(
                    _(
                        "La couverture du risque de la palette %(pallet)s a "
                        "déjà été facturée : le mode de valorisation ne "
                        "peut plus être changé.",
                        pallet=", ".join(locked.mapped("name")),
                    )
                )

    def _wms_check_restricted_valuation_write(self, vals):
        touched = _VALUATION_EVIDENCE_FIELDS & vals.keys()
        if not touched:
            return
        # Écart 13 : le verrou précédent ne mordait qu'à la facturation, or
        # entre la validation de la réception d'origine et la facturation de
        # fin de mois il peut s'écouler jusqu'à un mois pendant lequel la
        # marchandise est déjà physiquement entrée et constatée. Message
        # distinct du précédent : un opérateur doit savoir laquelle des deux
        # bornes l'arrête. La borne se lit sur la réception d'avant l'écriture
        # ET sur celle d'après : délier une palette d'une réception validée
        # lèverait le gel — il suffirait de délier, modifier, relier — et l'y
        # rattacher change sa valeur déclarée agrégée tout autant que modifier
        # une palette déjà liée.
        target = (
            self.env["stock.picking"].browse(vals["picking_id"])
            if vals.get("picking_id")
            else self.env["stock.picking"]
        )
        validated = self.filtered(
            lambda pallet: (
                pallet.picking_id.state == "done" or target.state == "done"
            )
        )
        if validated and not self._wms_post_validation_gate_open():
            raise UserError(
                _(
                    "La réception de la palette %(pallet)s est déjà "
                    "validée : %(fields)s ne peut plus être modifié "
                    "que par un profil habilité (Valeur déclarée après validation).",
                    pallet=", ".join(validated.mapped("name")),
                    fields=", ".join(sorted(touched)),
                )
            )
        # La réception déjà validée porte son propre droit d'exception. Pour
        # une palette sans réception validée AVANT l'écriture, la borne de
        # facturation conserve le droit Tarifs, même si l'écriture la rattache
        # simultanément à une réception validée.
        invoiced = self.filtered(
            lambda pallet: pallet.risk_coverage_invoiced
            and pallet.picking_id.state != "done"
        )
        if invoiced and not self._wms_valuation_gate_open():
            raise UserError(
                _(
                    "La palette %(pallet)s a déjà été facturée au titre "
                    "de la couverture du risque : %(fields)s ne "
                    "peut plus être modifié que par un profil habilité "
                    "(Tarifs : validation).",
                    pallet=", ".join(invoiced.mapped("name")),
                    fields=", ".join(sorted(touched)),
                )
            )

    def _wms_check_owner_write_after_coverage(self, owner_id):
        """La couverture facturée au client A reste sur sa facture : changer
        le client de la palette ne la reporte pas sur B, que rien ne
        facturerait plus (le drapeau ``risk_coverage_invoiced`` est à sens
        unique). Comme chez Odoo, SAP ou D365, la correction passe par un avoir
        de la facture entière (``_wms_is_fully_reversed``, le critère qui
        libère aussi sa période), ou par l'annulation d'un brouillon jamais
        comptabilisé, qui retire le lien. Aucun groupe n'ouvre cette porte : ce
        n'est pas une autorisation, c'est la cohérence de la facture.

        Renvoie les palettes dont la facture est entièrement créditée : leur
        couverture est rendue à la facturation après l'écriture du nouveau
        client (``_wms_release_credited_risk_coverage``). Le superutilisateur
        n'est pas arrêté ; sans avoir entier, sa couverture reste sur A."""
        # Les droits d'abord : le refus ci-dessous nomme la palette, son
        # client et sa facture, qu'une palette d'une autre société ne doit pas
        # montrer (super().write ne contrôle qu'après cette garde).
        self.check_access("write")
        # sudo : la ligne, sa facture et ses avoirs se lisent même cachés à
        # l'utilisateur ; seule leur existence et leur état sont lus.
        moved = self.sudo().filtered(
            lambda pallet: pallet.risk_coverage_invoice_line_id
            and pallet.owner_id.id != owner_id
        )
        credited = moved.filtered(
            lambda pallet: (
                pallet.risk_coverage_invoice_line_id.move_id._wms_is_fully_reversed()
            )
        )
        locked = moved - credited
        if locked and not self.env.su:
            raise UserError(
                _(
                    "The risk coverage of pallet %(pallet)s is billed to "
                    "%(client)s on invoice %(invoice)s, which is not credited: "
                    "its client cannot change. Credit that invoice first (or "
                    "cancel it if it is a draft that was never posted), then "
                    "change the client.",
                    pallet=", ".join(locked.mapped("name")),
                    client=", ".join(locked.owner_id.mapped("display_name")),
                    invoice=", ".join(
                        locked.risk_coverage_invoice_line_id.move_id.mapped(
                            "display_name"
                        )
                    ),
                )
            )
        return self.browse(credited.ids)

    def write(self, vals):
        """Protect risk-link transitions and invoiced valuation evidence."""
        self._wms_check_risk_link_transition(vals)
        self._wms_check_valuation_mode_write(vals)
        self._wms_check_restricted_valuation_write(vals)
        released = self.browse()
        if "owner_id" in vals:
            released = self._wms_check_owner_write_after_coverage(vals["owner_id"])
        result = super().write(vals)
        if released:
            released._wms_release_credited_risk_coverage()
        return result

    def _wms_check_no_risk_evidence_unlink(self):
        # The evidence check must not depend on the caller's groups, company
        # rules, or sudo status. Escalation is limited to reading these two
        # server-managed fields on the exact pallets being deleted.
        locked = self.sudo().filtered(
            lambda pallet: (
                pallet.risk_coverage_invoiced or pallet.risk_coverage_invoice_line_id
            )
        )
        if locked:
            raise UserError(
                _(
                    "Pallets %(pallets)s cannot be deleted because their "
                    "risk coverage is immutable financial evidence.",
                    pallets=", ".join(locked.mapped("display_name")[:5]),
                )
            )

    def _wms_check_validated_reception_unlink(self):
        """Supprimer la palette efface la valeur constatée aussi sûrement que
        la réécrire : sans cette porte, le gel de l'écart 13 se contourne par
        la corbeille, et ``stock.group_stock_manager`` a le droit de
        suppression sur ``wms.pallet`` sans être habilité aux tarifs.

        À la différence de la garde post-facturation ci-dessus, qui ne dépend
        d'aucun groupe, celle-ci porte la même exception que les deux autres
        bornes de validation : la règle demande une autorisation restreinte, pas
        une immuabilité.
        """
        if self._wms_post_validation_gate_open():
            return
        validated = self.filtered(
            lambda pallet: pallet.picking_id.state == "done"
        )
        if validated:
            raise UserError(
                _(
                    "La réception de la palette %(pallet)s est déjà "
                    "validée : la palette ne peut plus être supprimée que "
                    "par un profil habilité (Valeur déclarée après validation).",
                    pallet=", ".join(validated.mapped("name")),
                )
            )

    def unlink(self):
        self._wms_check_no_risk_evidence_unlink()
        self._wms_check_validated_reception_unlink()
        return super().unlink()
