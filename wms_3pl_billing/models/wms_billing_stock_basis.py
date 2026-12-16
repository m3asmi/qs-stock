# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Assiette du « Stock facturable » — mesure de facturation dédiée.

Pourquoi ce modèle existe
=========================

La règle énonce, pour le modèle non forfaitaire :

    Stock facturable = Stock initial + Entrées du mois
    Entreposage      = Stock facturable × tarif contractuel palette

et l'illustre sur son propre exemple : « Stock au 1er du mois : 400 palettes.
Entrées : 250 / Sorties clients : 180. **SORTIES ne sont pas significatives et
ne concernent pas la facturation.** Stock facturable fin de période :
400 + 250 = 650 palettes. » Il ajoute que « l'identification du Stock
facturable doit se baser sur la référence unique de chaque palette ».

L'assiette était auparavant dérivée de ``wms.stock.snapshot``, dont l'unique
peupleur (``_compute_qty_at_date``) calcule un **stock physique net** : entrées
moins sorties, cumulées, combinaisons à net ≤ 0 écartées, en **unité produit**.
Sur l'exemple de référence cela facture 470 au lieu de 650 (−27,7 %), et une
palette entrée puis sortie dans le même mois disparaît entièrement — alors que
c'est exactement le cas que la règle exige de compter. L'erreur n'était pas
arithmétique : le relevé d'inventaire physique n'est pas une assiette
contractuelle. ``wms.stock.snapshot`` garde donc son sens et son comportement
(relevé d'inventaire, vue pivot, cron mensuel) et n'est pas modifié ; la
facturation possède désormais sa propre mesure.

C'est le patron standard du 3PL : Infoplus (tables d'« Activity » dédiées à la
facturation), SAP S/4HANA EWM (« Warehouse Billing Measurement »), Oracle WMS
Cloud (Inventory History de type 79) séparent tous la position d'inventaire de
l'assiette facturable. Extensiv facture le « Movable Unit Storage Upon Receipt »
à la palette et à la réception — l'ancrage du Stock facturable et de la Règle
fin de mois.

Ce que porte une ligne
======================

Une ligne par ``(company, owner, contract, période, palette)`` :

- ``reason`` — ``initial`` (présente à l'ouverture de la période) ou
  ``receipt`` (reçue pendant la période). L'assiette doit pouvoir s'expliquer
  ligne à ligne devant le client : un total sans motif n'est pas opposable.
- ``pallet_name`` / ``reception_datetime`` / ``exit_datetime`` — copies
  **figées** de la palette au moment de la mesure. Une palette renommée ou
  re-réceptionnée six mois plus tard ne doit pas réécrire une assiette déjà
  facturée.
- ``invoice_line_id`` — la ligne de facture que cette mesure a alimentée.

L'ensemble correct, et le piège à ne pas manquer
================================================

L'ensemble est **« présente à l'ouverture » ∪ « reçue pendant la période »**,
dédoublonné par référence de palette. Ce n'est **pas** « toutes les réceptions
≤ fin de période » : cette seconde formulation compterait une palette reçue
*puis sortie avant le début* de la période, qui n'a rien coûté au client ce
mois-là. Une sortie client *pendant* la période, elle, ne retire jamais la
palette de l'assiette (INV-117).

Ségrégation client
==================

``wms.pallet.owner_id``, jamais ``stock.quant.owner_id`` ni
``stock.move.line.owner_id`` : la palette est l'unité de premier rang et
porte le seul propriétaire opposable (« 1 palette = 1 client + 1 article »).
"""
import logging
from datetime import timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

_logger = logging.getLogger(__name__)

# États dans lesquels une palette a quitté le dépôt. ``depleted`` en fait
# partie : une palette dont il ne reste aucun carton n'occupe plus de position
# et ne doit pas entrer dans l'assiette des périodes suivantes.
WMS_PALLET_GONE_STATES = ("shipped", "depleted")

# États d'une palette reçue, seule facturable : ni annoncée (``draft``), ni
# annulée sans être jamais arrivée (``cancelled``, décision du 11 octobre 2026).
WMS_PALLET_RECEIVED_STATES = ("stored", "shipped", "depleted")

# Jeton process-local autorisant la seule transition d'écriture admise sur une
# ligne d'assiette : le rattachement à sa ligne de facture. Même patron que
# ``_evidence_capability`` et que le ``_MARK_BILLED_TOKEN`` des épisodes de
# ``wms_forfait_overrun`` —
# une capacité que seul le chemin serveur de facturation détient, jamais un
# groupe ni un ``sudo()``.
_FREEZE_CONTEXT_KEY = "_wms_basis_freeze_capability"
_FREEZE_CAPABILITY = object()

# Même patron pour l'horodatage de sortie posé par ce module sur wms.pallet :
# la capacité évite la récursion de la seconde écriture et l'ouvre seule à un
# opérateur. Un objet, qu'un contexte venu du RPC ne peut pas forger.
_EXIT_STAMP_CONTEXT_KEY = "_wms_pallet_exit_stamp"
_EXIT_STAMP_CAPABILITY = object()


def with_basis_freeze_capability(records):
    return records.with_context(**{_FREEZE_CONTEXT_KEY: _FREEZE_CAPABILITY})


def has_basis_freeze_capability(records):
    return records.env.context.get(_FREEZE_CONTEXT_KEY) is _FREEZE_CAPABILITY


class WmsBillingStockBasis(models.Model):
    """Une palette, une période, un motif — la preuve de l'assiette facturable."""

    _name = "wms.billing.stock.basis"
    _description = "Assiette du Stock facturable"
    _order = "period_start desc, owner_id, reason, pallet_name"
    _check_company_auto = True

    company_id = fields.Many2one(
        comodel_name="res.company",
        string="Société",
        required=True,
        index=True,
        readonly=True,
    )
    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client",
        required=True,
        index=True,
        readonly=True,
        help="Client propriétaire de la palette, lu sur "
        "``wms.pallet.owner_id`` — jamais sur le quant ni sur la ligne de "
        "mouvement.",
    )
    contract_id = fields.Many2one(
        comodel_name="contract.contract",
        check_company=True,
        string="Contrat",
        required=True,
        index=True,
        readonly=True,
        ondelete="cascade",
    )
    period_start = fields.Date(
        string="Début de période", required=True, index=True, readonly=True
    )
    period_end = fields.Date(
        string="Fin de période", required=True, index=True, readonly=True
    )
    pallet_id = fields.Many2one(
        comodel_name="wms.pallet",
        check_company=True,
        string="Palette",
        required=True,
        index=True,
        readonly=True,
        ondelete="restrict",
        help="l'assiette se compte par référence unique de palette. Deux "
        "palettes du même article comptent pour deux; une palette ne "
        "compte jamais deux fois.",
    )
    pallet_name = fields.Char(
        string="Référence palette",
        required=True,
        readonly=True,
        help="Référence figée au moment de la mesure : l'assiette reste "
        "lisible même si la palette est renommée plus tard.",
    )
    reason = fields.Selection(
        selection=[
            ("initial", "Stock initial (présente à l'ouverture)"),
            ("receipt", "Entrée du mois (reçue pendant la période)"),
        ],
        string="Motif",
        required=True,
        index=True,
        readonly=True,
        help="Stock facturable = Stock initial + Entrées du mois. Le motif "
        "rend l'assiette explicable ligne à ligne devant le client.",
    )
    reception_datetime = fields.Datetime(
        string="Date/heure de réception",
        required=True,
        readonly=True,
        help="Copie figée de ``wms.pallet.reception_datetime`` — l'ancrage de "
        "la Règle fin de mois, qui module le TARIF et jamais l'assiette.",
    )
    exit_datetime = fields.Datetime(
        string="Date/heure de sortie",
        readonly=True,
        help="Copie figée de la sortie définitive de la palette, si elle a "
        "déjà eu lieu. Renseignée pour une palette sortie PENDANT la "
        "période : elle reste dans l'assiette (les sorties ne sont pas "
        "significatives).",
    )
    invoice_line_id = fields.Many2one(
        comodel_name="account.move.line",
        check_company=True,
        string="Ligne de facture",
        readonly=True,
        copy=False,
        index=True,
        help="Ligne d'entreposage que cette mesure a alimentée. Tant "
        "qu'elle est vide, la mesure est un brouillon remesurable ; une "
        "fois posée, la ligne est gelée — une facture émise ne se réécrit "
        "pas.",
    )
    invoice_id = fields.Many2one(
        comodel_name="account.move",
        string="Facture",
        related="invoice_line_id.move_id",
        store=True,
        index=True,
        readonly=True,
    )

    _pallet_period_uniq = models.Constraint(
        "UNIQUE(contract_id, period_start, period_end, pallet_id)",
        "une palette ne peut figurer qu'une fois dans l'assiette d'une "
        "période pour un contrat donné.",
    )
    _period_ordered = models.Constraint(
        "CHECK(period_end >= period_start)",
        "La fin de période ne peut pas précéder son début.",
    )

    def _compute_display_name(self):
        for record in self:
            record.display_name = "%s — %s" % (
                record.pallet_name or "",
                record.period_start or "",
            )

    # ── Immuabilité ────────────────────────────────────────────────────────

    def _wms_final_rows(self):
        """Les lignes rattachées à une facture réellement ÉMISE.

        Une facture annulée n'est pas une facture émise : la règle ne protège
        pas l'assiette d'une pièce que la comptabilité a elle-même retirée,
        et le pipeline prévoit explicitement le remplacement d'une facture
        annulée pour la même période
        (``account.move.x_wms_active_contract_period_key``). Sans cette
        distinction, annuler une facture rendrait la période définitivement
        non facturable — un mois perdu, l'inverse de l'objectif.
        """
        return self.filtered(
            lambda row: row.invoice_line_id and row.invoice_id.state != "cancel"
        )

    def write(self, vals):
        """Une ligne d'assiette ne connaît qu'une seule écriture : son gel.

        Tout le reste est refusé, y compris en ``sudo()`` : l'assiette est la
        preuve de ce qui a été facturé. La remesure d'une période non encore
        facturée passe par ``_wms_measure_period``, qui supprime puis recrée —
        jamais par une modification en place, qui laisserait croire à une
        continuité que la donnée n'a pas.
        """
        touched = set(vals)
        if touched - {"invoice_line_id", "invoice_id"}:
            raise UserError(
                _(
                    "Une ligne d'assiette est une mesure figée : seul son "
                    "rattachement à la ligne de facture peut encore être "
                    "posé (champs refusés : %(fields)s).",
                    fields=", ".join(sorted(touched - {"invoice_line_id", "invoice_id"})),
                )
            )
        if not has_basis_freeze_capability(self):
            raise UserError(
                _(
                    "Le rattachement d'une assiette à sa facture ne peut "
                    "être posé que par le rapprochement interne de "
                    "facturation.")
            )
        already = self._wms_final_rows()
        if already:
            raise UserError(
                _(
                    "L'assiette de la période %(period)s est déjà rattachée à "
                    "une facture émise : elle ne se réécrit pas.",
                    period=already[0].period_start,
                )
            )
        return super().write(vals)

    def unlink(self):
        """Une assiette facturée ne se supprime pas."""
        frozen = self._wms_final_rows()
        if frozen:
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise UserError(
                _(
                    "L'assiette de %(count)s palette(s) a déjà alimenté une "
                    "facture : c'est une preuve comptable, elle ne se "
                    "supprime pas.",
                    count=len(frozen),
                )
            )
        return super().unlink()

    @api.constrains("owner_id", "contract_id", "company_id", "pallet_id")
    def _check_identity_matches_contract(self):
        for record in self:
            contract = record.contract_id
            if record.owner_id != contract.partner_id:
                raise ValidationError(
                    _(
                        "Le client de l'assiette doit être celui du contrat "
                        " : la palette %(pallet)s appartient à un autre "
                        "client.",
                        pallet=record.pallet_name,
                    )
                )
            if record.pallet_id.owner_id != record.owner_id:
                raise ValidationError(
                    _(
                        "La palette %(pallet)s n'appartient pas au client de "
                        "l'assiette.",
                        pallet=record.pallet_name,
                    )
                )

    # ── Mesure ─────────────────────────────────────────────────────────────

    @api.model
    def _wms_period_bounds(self, period_start, period_end, company=None):
        """Bornes datetime (UTC naïf) de la période, en jours métier.

        Le premier instant du ``period_start`` et le dernier du
        ``period_end`` dans le fuseau du relevé de fin de mois de la société
        (``wms.stock.snapshot._wms_snapshot_tz``) : le mois facturé est celui
        du relevé. En jours UTC, une palette reçue le 1er à 00:30 dans un
        fuseau en avance sur UTC était du mois d'avant.
        """
        return (
            self._wms_day_start(period_start, company),
            self._wms_snapshot_model(company)._wms_snapshot_cutoff(period_end),
        )

    @api.model
    def _wms_day_start(self, day, company=None):
        """Premier instant (UTC naïf) du jour métier ``day``."""
        cutoff = self._wms_snapshot_model(company)._wms_snapshot_cutoff(
            day - timedelta(days=1)
        )
        return cutoff + timedelta(seconds=1)

    @api.model
    def _wms_business_date(self, timestamp, company=None):
        """Jour métier de ``timestamp`` (UTC naïf, comme Odoo le stocke)."""
        tz = pytz.timezone(self._wms_snapshot_model(company)._wms_snapshot_tz())
        return pytz.utc.localize(timestamp).astimezone(tz).date()

    @api.model
    def _wms_snapshot_model(self, company=None):
        return self.env["wms.stock.snapshot"].with_company(company or self.env.company)

    @api.model
    def _wms_basis_pallets(self, contract, period_start, period_end):
        """Les palettes de l'assiette facturable pour cette période.

        « Présente à l'ouverture » ∪ « reçue pendant la période ». Le second
        terme du domaine — sortie absente **ou** postérieure au début de la
        période — est ce qui distingue cet ensemble de « toutes les réceptions
        ≤ fin de période » : sans lui, une palette reçue puis repartie AVANT le
        1er du mois serait facturée alors qu'elle n'a rien occupé.

        Le filtre porte sur ``wms.pallet.owner_id``, jamais sur
        ``stock.quant.owner_id`` ni ``stock.move.line.owner_id``.

        Une palette se facture depuis son arrivée (décision du 9 octobre
        2026) : encore en brouillon — annoncée par un listing, jamais reçue
        ou comptée à zéro —, elle n'entre dans aucune assiette, quelle que
        soit sa date. Reçue, elle est datée de la validation de sa réception
        (``wms_reception_control``).
        """
        company = contract.company_id or self.env.company
        period_dt_start, period_dt_end = self._wms_period_bounds(
            period_start, period_end, company
        )
        return (
            self.env["wms.pallet"]
            .sudo()
            .search(
                [
                    ("owner_id", "=", contract.partner_id.id),
                    ("company_id", "=", company.id),
                    ("state", "in", WMS_PALLET_RECEIVED_STATES),
                    ("reception_datetime", "<=", period_dt_end),
                    "|",
                    ("wms_exit_datetime", "=", False),
                    ("wms_exit_datetime", ">=", period_dt_start),
                ],
                order="reception_datetime, id",
            )
        )

    @api.model
    def _wms_measure_period(self, contract, period_start, period_end):
        """Assiette du Stock facturable de la période — mesurée à la génération de facture.

        Stratégie retenue (« generate-at-invoice-time », idempotente) :

        - des lignes **gelées** (rattachées à une ligne de facture) existent
          pour la période → elles sont rendues telles quelles, sans le moindre
          recalcul. Une facture émise ne se réécrit jamais, et l'assiette est
          la pièce que le client peut contester six mois plus tard ;
        - sinon, la mesure précédente (brouillon) est remplacée par une mesure
          fraîche. Un brouillon n'engage rien : le remesurer est le seul moyen
          de tenir compte d'une correction de données faite entre-temps.

        Aucune reprise rétroactive n'est faite sur les périodes antérieures :
        leurs factures existent déjà et le pipeline mensuel refuse de
        regénérer une période qui porte déjà une facture non annulée
        (``action_wms_billing_month_end``). Leur assiette reste donc celle qui
        a été facturée à l'époque, ce qui est exactement ce qu'on veut.
        """
        contract.ensure_one()
        Basis = self.sudo()
        domain = [
            ("contract_id", "=", contract.id),
            ("period_start", "=", period_start),
            ("period_end", "=", period_end),
        ]
        existing = Basis.search(domain)
        if existing._wms_final_rows():
            return existing
        if existing:
            existing.unlink()

        company = contract.company_id or self.env.company
        period_dt_start = self._wms_day_start(period_start, company)
        pallets = self._wms_basis_pallets(contract, period_start, period_end)
        vals_list = [
            {
                "company_id": company.id,
                "owner_id": contract.partner_id.id,
                "contract_id": contract.id,
                "period_start": period_start,
                "period_end": period_end,
                "pallet_id": pallet.id,
                "pallet_name": pallet.name,
                "reason": (
                    "receipt"
                    if pallet.reception_datetime >= period_dt_start
                    else "initial"
                ),
                "reception_datetime": pallet.reception_datetime,
                "exit_datetime": pallet.wms_exit_datetime or False,
            }
            for pallet in pallets
        ]
        return Basis.create(vals_list)

    @api.model
    def _wms_freeze_to_invoice_line(self, rows, invoice_line):
        """Geler la mesure sur la ligne de facture qu'elle vient d'alimenter."""
        if not rows:
            return
        with_basis_freeze_capability(rows.sudo()).write(
            {"invoice_line_id": invoice_line.id}
        )


class WmsPalletExitAnchor(models.Model):
    """Horodatage de la sortie définitive d'une palette, posé par la facturation.

    ``wms.pallet`` porte ``reception_datetime`` (TASK-051) mais aucun
    pendant en sortie : ``state`` dit *si* la palette est partie, jamais
    *quand*. Or l'assiette facturable doit distinguer une palette **présente à
    l'ouverture** d'une palette **déjà repartie avant** — sans date de sortie,
    cette distinction est impossible et le piège de conception du Stock facturable se
    referme (on facturerait une palette qui n'occupait plus rien).

    Le champ est déclaré ici, et non dans ``wms_pallet``, pour la même raison
    que ``wms_pallet_valuation`` : ``wms_pallet`` ne doit pas dépendre de la
    facturation (module_map de TASK-055). Il est posé automatiquement au
    passage en ``shipped``/``depleted`` et effacé si la palette revient en
    stock — une palette réintégrée est de nouveau présente.
    """

    _inherit = "wms.pallet"

    wms_exit_datetime = fields.Datetime(
        string="Sortie définitive",
        copy=False,
        index=True,
        help="Instant où la palette a quitté le dépôt (état « Expédiée » ou « "
        "Épuisée »). Sert d'ancrage négatif à l'assiette facturable : une "
        "palette sortie AVANT le début d'une période n'entre pas dans son "
        "assiette; une palette sortie PENDANT la période y reste (les "
        "sorties clients ne sont pas significatives).",
    )

    def write(self, vals):
        if self.env.context.get(_EXIT_STAMP_CONTEXT_KEY) is _EXIT_STAMP_CAPABILITY:
            return super().write(vals)
        if "wms_exit_datetime" in vals:
            self._wms_check_exit_datetime_write(vals["wms_exit_datetime"])
            result = super().write(vals)
            self._wms_check_gone_has_exit_datetime()
            return result
        if "state" not in vals:
            return super().write(vals)
        gone = vals["state"] in WMS_PALLET_GONE_STATES
        if gone:
            touched = self.filtered(lambda p: p.state not in WMS_PALLET_GONE_STATES)
            stamp = fields.Datetime.now()
        else:
            # Seul un vrai changement d'état efface la date (retour d'une
            # sortie, réception d'un brouillon) : réécrire l'état inchangé
            # d'une palette ne touche pas une date posée par un responsable.
            touched = self.filtered(
                lambda p: p.wms_exit_datetime and p.state != vals["state"]
            )
            stamp = False
        result = super().write(vals)
        if touched:
            touched.with_context(
                **{_EXIT_STAMP_CONTEXT_KEY: _EXIT_STAMP_CAPABILITY}
            ).write({"wms_exit_datetime": stamp})
        return result

    @api.model_create_multi
    def create(self, vals_list):
        # Une date de sortie donnée à la création survivrait à la réception :
        # seul un responsable la pose à la main, à la création comme ensuite.
        # Lue sur les palettes créées, valeurs par défaut du contexte comprises.
        pallets = super().create(vals_list)
        if pallets.filtered("wms_exit_datetime") and not (
            self.env.su or self.env.user.has_group("stock.group_stock_manager")
        ):
            raise AccessError(_("Only a stock manager can give a pallet an exit date."))
        # Créée sortie, une palette sans date de sortie resterait dans
        # l'assiette de tous les mois suivants : elle prend l'heure de sa
        # création, comme une sortie écrite ensuite.
        unstamped = pallets.filtered(
            lambda p: p.state in WMS_PALLET_GONE_STATES and not p.wms_exit_datetime
        )
        if unstamped:
            unstamped.with_context(
                **{_EXIT_STAMP_CONTEXT_KEY: _EXIT_STAMP_CAPABILITY}
            ).write({"wms_exit_datetime": fields.Datetime.now()})
        return pallets

    def _wms_check_gone_has_exit_datetime(self):
        """Une palette expédiée ou épuisée porte toujours sa date de sortie :
        sans elle, l'assiette la compterait encore tous les mois suivants."""
        undated = self.filtered(
            lambda p: p.state in WMS_PALLET_GONE_STATES and not p.wms_exit_datetime
        )
        if undated:
            raise ValidationError(
                _(
                    "Pallet %s has left the warehouse: its exit date cannot be "
                    "removed.",
                    ", ".join(undated.mapped("name")),
                )
            )

    def _wms_check_exit_datetime_write(self, value):
        """La date de sortie ne s'écrit à la main que par un responsable du
        stock : la réécrire sortirait la palette de l'assiette d'une période.
        Le serveur la pose seul, au changement d'état, avec sa capacité."""
        if self.env.su or self.env.user.has_group("stock.group_stock_manager"):
            return
        exit_at = fields.Datetime.to_datetime(value) or False
        changed = self.filtered(lambda p: p.wms_exit_datetime != exit_at)
        if changed:
            raise AccessError(
                _(
                    "Only a stock manager can change the exit date of pallet %s.",
                    ", ".join(changed.mapped("name")),
                )
            )
