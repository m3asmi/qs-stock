# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""
Tests for wms_3pl_billing module.

Coverage:
- TariffConfig model constraints (unique per contract, negative rates)
- ContractLine._qty_storage with and without rule-of-23 (assiette du Stock facturable
  mesurée sur wms.pallet via wms.billing.stock.basis, plus sur
  wms.stock.snapshot)
- ContractLine._qty_forfait with and without overflow
- ContractLine._qty_insurance basic calculation
- DG validation gate (UserError when contract not validated)
- account.move DG gate on action_post
"""

import datetime

from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, common, tagged

from odoo.addons.wms_3pl_billing.models.contract_line import WMS_AMOUNT_QTY_TYPES
from odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot import (
    with_snapshot_creation_capability,
)

from .common_received_pallets import create_received_pallets

try:
    from odoo.addons.account.tests.common import AccountTestCommon
except ImportError:
    AccountTestCommon = common.TransactionCase


def _wms_category_vals(env):
    """Catégorie ONSSA, uniquement là où le champ existe.

    Le champ vient de wms_zone_constraint et devient obligatoire avec wms_onssa_ma ;
    aucun des deux n'est une dépendance de ce module, d'où la double garde.
    """
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref("wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


def _tier_reviewer(env, login, group_name, manager=False):
    """Utilisateur habilité à approuver un palier, quand le groupe existe."""
    existing = env["res.users"].search([("login", "=", login)], limit=1)
    if existing:
        return existing
    tier_group = env.ref(
        "wms_picking_workflow.%s" % group_name, raise_if_not_found=False
    )
    if not tier_group:
        return env["res.users"].browse()
    stock_group = env.ref(
        "stock.group_stock_manager" if manager else "stock.group_stock_user"
    )
    return env["res.users"].create(
        {
            "name": "Tier Billing %s" % group_name,
            "login": login,
            "group_ids": [(6, 0, (stock_group | tier_group).ids)],
        }
    )


def _approve_picking_tiers(picking):
    """Traverse le circuit d'approbation posé sur le transfert, quand il existe.

    `wms_picking_workflow` pose des `tier.definition` sur les réceptions et les
    livraisons, et `wms_reception_control` refuse toute réception qui
    n'aurait pas de workflow hiérarchique applicable *et approuvé* (INV-057).
    Supprimer les définitions ne dispense donc pas de l'approbation : cela la
    rend impossible et fait échouer la validation. Ces tests-ci ne mesurent pas
    l'approbation — ils la traversent, pour constituer le stock dont ils
    mesurent ensuite la quantité facturable.

    Ni `wms_picking_workflow` ni `wms_reception_control` ne sont des dépendances
    de ce module : en installation isolée le modèle et les groupes n'existent
    pas, d'où les gardes.
    """
    env = picking.env
    if "tier.definition" not in env or "need_validation" not in picking._fields:
        return
    reviewers = env["res.users"].browse()
    # Les livraisons ont leur propre groupe de validation (2026-10-08 et
    # 2026-10-15 : une approbation par flux).
    for login, group_name, manager in (
        ("wms_billing_tier_n2", "group_n2_chef_entrepot", False),
        ("wms_billing_tier_n3", "group_n3_resp_logistique", True),
        ("wms_billing_tier_out_n2", "group_shipping_second_check", False),
    ):
        reviewers |= _tier_reviewer(env, login, group_name, manager)
    if not reviewers:
        return
    picking.invalidate_recordset(["need_validation", "review_ids"])
    if not picking.review_ids:
        if not picking.need_validation:
            return
        picking.with_user(reviewers[0]).request_validation()
    for reviewer in reviewers:
        picking.with_user(reviewer).validate_tier()
    picking.invalidate_recordset(
        ["need_validation", "review_ids", "validation_status", "validated"]
    )


def _add_reception_control(picking, product, quantity, owner, pallet=None):
    """Compose billing fixtures with reception control when it is installed."""
    env = picking.env
    if "wms.reception.control" not in env:
        _approve_picking_tiers(picking)
        return
    dimension = env["wms.pallet.dimension"].search(
        [("name", "=", "Billing test pallet")], limit=1
    ) or env["wms.pallet.dimension"].create(
        {
            "name": "Billing test pallet",
            "length_mm": 1200,
            "width_mm": 800,
            "height_mm": 150,
        }
    )
    pallet_count = 1
    if not pallet and quantity > 0 and float(quantity).is_integer():
        pallet_count = int(quantity)
    pallets = pallet or env["wms.pallet"].create(
        [
            {
                "owner_id": owner.id,
                "product_id": product.id,
                "sanitary_category_id": (
                    product.product_tmpl_id.wms_zone_category_id.id
                ),
                "dimension_id": dimension.id,
                "carton_qty": 1,
                "declared_value": picking.wms_valeur_declaree / pallet_count,
                "company_id": env.company.id,
            }
            for _index in range(pallet_count)
        ]
    )
    if pallet:
        pallet.filtered(lambda item: not item.declared_value).declared_value = (
            picking.wms_valeur_declaree / len(pallet)
        )
    control = env["wms.reception.control"].create(
        {
            "picking_id": picking.id,
            "owner_id": owner.id,
            "company_id": env.company.id,
        }
    )
    line_quantity = quantity / len(pallets)
    env["wms.reception.control.line"].create(
        [
            {
                "control_id": control.id,
                "pallet_id": item.id,
                "product_id": product.id,
                "quantity": line_quantity,
                "uom_id": product.uom_id.id,
                "carton_qty": 1,
                "validated_location_id": picking.location_dest_id.id,
            }
            for item in pallets
        ]
    )
    if "owner_id" in picking.move_line_ids._fields:
        picking.move_line_ids.owner_id = owner
    _approve_picking_tiers(picking)


@tagged("post_install", "-at_install")
class TestWmsTariffConfig(common.TransactionCase):
    """Test wms.tariff.config model."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create(
            {"name": "Test Client 3PL"}
        )
        # Minimal product for contract
        cls.product = cls.env["product.product"].create(
            {
                "name": "Storage Service",
                "type": "service",
                "uom_id": cls.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(cls.env),
            }
        )
        # Minimal contract
        cls.contract = cls.env["contract.contract"].create(
            {
                "name": "Test 3PL Contract",
                "partner_id": cls.partner.id,
            }
        )

    def _make_tariff(self, model="storage", **kwargs):
        vals = {
            "contract_id": self.contract.id,
            "tariff_model": model,
        }
        vals.update(kwargs)
        return self.env["wms.tariff.config"].create(vals)

    def test_unique_model_per_contract(self):
        """Two configs with the same tariff_model on the same contract → ValidationError."""
        self._make_tariff("storage")
        with self.assertRaises(ValidationError):
            self._make_tariff("storage")

    def test_negative_rate_rejected(self):
        """Negative rates must be rejected."""
        with self.assertRaises(ValidationError):
            self._make_tariff("storage", rate_storage=-1.0)

    def test_insurance_rate_out_of_range(self):
        """Insurance rate > 100% must be rejected."""
        with self.assertRaises(ValidationError):
            self._make_tariff("insurance", rate_insurance=101.0)

    def test_create_all_models(self):
        """Can create one config per tariff model."""
        for model in ("storage", "handling", "insurance", "forfait"):
            cfg = self._make_tariff(model)
            self.assertEqual(cfg.tariff_model, model)


@tagged("post_install", "-at_install")
class TestWmsBillingQuantity(common.TransactionCase):
    """Test _get_quantity_to_invoice for 3PL qty_type values."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_resp_admin")
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_dg")
        cls.partner = cls.env["res.partner"].create(
            {"name": "Owner Client"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Storage Service",
                "type": "service",
                "uom_id": cls.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(cls.env),
            }
        )
        cls.contract = cls.env["contract.contract"].create(
            {
                "name": "3PL Contract",
                "partner_id": cls.partner.id,
                # Un contrat qui facture la couverture a un taux positif.
                "wms_risk_coverage_rate": 1.0,
            }
        )
        cls.contract.action_wms_validate()
        cls.period_start = datetime.date(2026, 5, 1)
        cls.period_end = datetime.date(2026, 5, 31)
        # Une base 3PL tient plusieurs sociétés (la recette MKZ en a deux) : un
        # emplacement interne d'une autre société, trié avant ceux de la
        # société courante, ne doit pas servir aux relevés de celle-ci.
        other_company = cls.env["res.company"].create({"name": "Other 3PL company"})
        cls.env["stock.location"].create(
            {
                "name": "AAA other company stock",
                "usage": "internal",
                "company_id": other_company.id,
            }
        )

    def _make_line(self, qty_type):
        return self.env["contract.line"].create(
            {
                "contract_id": self.contract.id,
                "product_id": self.product.id,
                "name": f"Test line {qty_type}",
                "qty_type": qty_type,
                "quantity": 1.0,
                # Une ligne dont la quantité est un montant se facture à 1.
                "price_unit": 1.0 if qty_type in WMS_AMOUNT_QTY_TYPES else 260.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )

    def _make_tariff(self, model, **kwargs):
        vals = {"contract_id": self.contract.id, "tariff_model": model}
        vals.update(kwargs)
        tariff = self.env["wms.tariff.config"].create(vals)
        if vals.get("validation_state") != "draft":
            tariff.action_validate()
        return tariff

    def _make_pallets(self, count, received_on=None, product=None, carton_qty=1):
        """``count`` palettes réelles du client — l'assiette du Stock facturable.

        Depuis le correctif de l'assiette (option D de
        ``docs/analysis/2026-09-07_base_stock_facturable_ecart_S5.md``),
        l'entreposage se facture depuis ``wms.billing.stock.basis``, mesurée
        sur les palettes du client, et plus depuis ``wms.stock.snapshot``. La
        règle les compte par référence unique (INV-119) : ``count`` palettes
        valent ``count``, quel que soit leur nombre de cartons.

        Date de réception par défaut au 1er de la période, donc hors de la
        fenêtre de la Règle fin de mois : le tarif réduit ne s'applique pas et
        les montants attendus restent ceux d'avant le correctif. Palettes
        reçues (rangées) : une palette en brouillon ne se facture pas.
        """
        if not count:
            return self.env["wms.pallet"]
        return create_received_pallets(
            self.env["wms.pallet"],
            [
                {
                    "owner_id": self.partner.id,
                    "product_id": (product or self.product).id,
                    "carton_qty": carton_qty,
                    "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                    "reception_datetime": received_on
                    or datetime.datetime.combine(
                        self.period_start, datetime.time(9, 0, 0)
                    ),
                    "company_id": self.env.company.id,
                }
                for _ in range(int(count))
            ]
        )

    def _make_snapshot(self, qty, date=None, product=None, location=None):
        """Create a wms.stock.snapshot for the owner.

        Relevé d'inventaire physique, inchangé par le correctif du Stock facturable. Il
        n'alimente PLUS la facturation de l'entreposage ; il alimente encore
        le repli forfaitaire historique (``_wms_legacy_overrun_volume``),
        seul usage qui subsiste dans ce fichier.
        """
        if date is None:
            date = self.period_end
        if product is None:
            product = self.product
        if location is None:
            location = self.env["stock.location"].search(
                [("usage", "=", "internal"), ("company_id", "=", self.env.company.id)],
                limit=1,
            )
        return with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
            {
                "date": date,
                "owner_id": self.partner.id,
                "location_id": location.id,
                "product_id": product.id,
                "qty": qty,
                "snapshot_type": "monthly",
            }
        )

    # ── DG validation gate ─────────────────────────────────────────────────

    def test_dg_gate_blocks_when_draft(self):
        """qty computation raises UserError when contract is in draft state."""
        self.contract.action_wms_reset_draft()
        line = self._make_line("wms_storage")
        with self.assertRaises(UserError):
            line._get_quantity_to_invoice(
                self.period_start, self.period_end, self.period_end
            )
        # Reset
        self.contract.action_wms_validate()

    def test_no_tariff_config_returns_zero(self):
        """When no tariff config exists, qty returns 0 gracefully."""
        line = self._make_line("wms_storage")
        qty = line._get_quantity_to_invoice(
            self.period_start, self.period_end, self.period_end
        )
        self.assertEqual(qty, 0.0)

    def test_forfait_without_tariff_is_refused(self):
        """A forfait billed at zero would lose the contract's main amount."""
        line = self._make_line("wms_forfait")
        with self.assertRaises(UserError):
            line._get_quantity_to_invoice(
                self.period_start, self.period_end, self.period_end
            )

    def test_draft_tariff_is_ignored_until_validated(self):
        tariff = self._make_tariff(
            "storage",
            rate_storage=260.0,
            late_rule="none",
            validation_state="draft",
        )
        line = self._make_line("wms_storage")
        self.assertFalse(line._get_tariff_config(self.period_start))
        tariff.action_validate()
        self.assertEqual(line._get_tariff_config(self.period_start), tariff)

    # ── Storage (rule-of-23) ───────────────────────────────────────────────

    def test_storage_no_pallets_returns_zero(self):
        """Aucune palette pour la période → qty = 0, et l'assiette est vide.

        Requalification de ``test_storage_no_snapshots_returns_zero`` :
        la source de l'assiette n'est plus ``wms.stock.snapshot`` mais
        ``wms.billing.stock.basis``. Le cas légitime — un client neuf qui n'a
        rien stocké — doit rester à zéro, sinon toute facture porterait une
        ligne d'entreposage vide. Le zéro est en revanche journalisé en
        WARNING par ``_qty_storage`` (verrouillé dans
        ``test_storage_billable_stock.py``), parce qu'un zéro d'assiette est
        aussi la signature d'un mois non facturé.
        """
        self._make_tariff("storage", rate_storage=260.0, late_rule="none")
        line = self._make_line("wms_storage")
        qty = line._get_quantity_to_invoice(
            self.period_start, self.period_end, self.period_end
        )
        self.assertEqual(qty, 0.0)
        self.assertFalse(
            self.env["wms.billing.stock.basis"].search(
                [("contract_id", "=", self.contract.id)]
            )
        )

    def test_storage_without_rule23(self):
        """Sans Règle fin de mois : l'assiette vaut le nombre de palettes.

        REQUALIFIÉ. Ce test figeait l'ancien contrat — « ``_qty_storage``
        somme les lignes de ``wms.stock.snapshot`` » — et c'est précisément
        ce contrat qui était faux : le relevé calcule un stock physique NET en
        unité produit, ce qui facturait 470 au lieu de 650 sur l'exemple de
        référence et faisait disparaître toute palette entrée puis sortie dans le
        même mois (voir
        ``docs/analysis/2026-09-07_base_stock_facturable_ecart_S5.md``).

        Le nouveau contrat, plus fort que l'ancien sur deux points : la
        quantité vient des PALETTES du client (100 palettes → 100), et une
        ligne de relevé n'y contribue plus rien du tout — la seconde moitié
        du test le prouve en laissant le relevé seul, sans palette : l'ancien
        code aurait facturé 100, le nouveau facture 0.
        """
        self._make_tariff("storage", rate_storage=260.0, late_rule="none")
        # Le relevé d'inventaire existe (il reste un artefact légitime) mais
        # ne pilote plus rien : ce sont les 100 palettes qui font l'assiette.
        self._make_snapshot(qty=100.0)
        self._make_pallets(100)
        line = self._make_line("wms_storage")
        qty = line._get_quantity_to_invoice(
            self.period_start, self.period_end, self.period_end
        )
        self.assertAlmostEqual(qty, 100.0, places=2)
        self.assertEqual(
            len(
                self.env["wms.billing.stock.basis"].search(
                    [("contract_id", "=", self.contract.id)]
                )
            ),
            100,
            "une ligne d'assiette par palette (INV-119)",
        )

    def test_storage_ignores_snapshot_rows_without_pallets(self):
        """Le revers de la requalification ci-dessus : un relevé sans palette
        ne facture RIEN.

        C'est le mode de défaillance exact que l'ancien contrat rendait
        invisible : le relevé pouvait dire n'importe quoi — un stock net, une
        quantité produit, une combinaison écartée — et la facture le
        recopiait. Un client dont le référentiel Palette est vide n'a plus
        d'assiette du Stock facturable, et cela se voit.
        """
        self._make_tariff("storage", rate_storage=260.0, late_rule="none")
        self._make_snapshot(qty=100.0)
        line = self._make_line("wms_storage")

        qty = line._get_quantity_to_invoice(
            self.period_start, self.period_end, self.period_end
        )

        self.assertEqual(
            qty,
            0.0,
            "l'entreposage ne lit plus wms.stock.snapshot : sans palette, "
            "pas d'assiette",
        )
        self.assertNotEqual(
            qty, 100.0, "100 = la somme du relevé, l'ancien contrat (faux)"
        )

    def test_forfait_no_overflow(self):
        """Repli historique (TASK-057) : sous le seuil, aucun dépassement.

        TASK-057 remplace le calcul de dépassement forfaitaire dispatché
        par ``_get_quantity_to_invoice`` par la machine à états 24h/48h de
        ``wms_forfait_overrun`` (``wms.overrun.episode``) *quand ce module
        est installé* — ce qui est le cas dans l'exécution combinée exigée
        par cette tâche (voir la commande de test de TASK-057), et exige
        alors une série d'Occupation réelle, pas un simple instantané
        ``wms.stock.snapshot`` : voir désormais
        ``wms_3pl_billing/tests/test_overrun_billing.py`` pour le
        comportement complet avec occupation.

        Ce test-ci cible spécifiquement le repli
        ``_wms_forfait_overflow_legacy``, conservé pour que
        ``wms_3pl_billing`` reste utilisable seul (sans
        ``wms_forfait_overrun``) — c'est ce chemin, et lui seul, que
        l'ancien ``test_forfait_no_overflow`` vérifiait réellement.
        """
        tariff = self._make_tariff(
            "forfait",
            forfait_amount=5000.0,
            forfait_threshold=900.0,
            rate_overflow=220.0,
        )
        self._make_snapshot(qty=800.0)  # below threshold
        line = self._make_line("wms_forfait")
        overflow = line._wms_forfait_overflow_legacy(
            tariff, self.period_start, self.period_end, self.partner
        )
        self.assertAlmostEqual(overflow, 0.0, places=2)

    def test_forfait_with_overflow(self):
        """Repli historique (TASK-057) : 950 palettes, seuil 900 → 50 × 220 = 11000.

        Voir la docstring de ``test_forfait_no_overflow`` ci-dessus : ce
        test cible désormais explicitement
        ``_wms_forfait_overflow_legacy``, le calcul historique préservé
        pour l'installation autonome de ``wms_3pl_billing``. Le scénario
        épisode-based équivalent (dépassement soutenu ≥ 48h, sans prorata)
        est dans ``test_overrun_billing.py``.
        """
        tariff = self._make_tariff(
            "forfait",
            forfait_amount=5000.0,
            forfait_threshold=900.0,
            rate_overflow=220.0,
        )
        self._make_snapshot(qty=950.0)  # 50 over threshold
        line = self._make_line("wms_forfait")
        overflow = line._wms_forfait_overflow_legacy(
            tariff, self.period_start, self.period_end, self.partner
        )
        self.assertAlmostEqual(overflow, 11000.0, places=2)

    # ── Insurance ─────────────────────────────────────────────────────────

    def test_insurance_no_pickings_returns_zero(self):
        """No incoming pickings → insurance = 0."""
        self._make_tariff("insurance", rate_insurance=0.17)
        line = self._make_line("wms_insurance")
        qty = line._get_quantity_to_invoice(
            self.period_start, self.period_end, self.period_end
        )
        self.assertEqual(qty, 0.0)

    # ── Handling (picking-based) ───────────────────────────────────────────

    def _make_validated_picking(
        self, picking_type_code, qty, date_done=None, pallet_count=1
    ):
        """Create a validated stock.picking, one move line per pallet.

        Returns the picking in state='done' with move_line_ids.quantity set.
        picking.partner_id = self.partner so _qty_handling() domain matches.
        Handling counts pallets (decision of 11 October 2026): ``qty`` is
        spread over ``pallet_count`` pallets, each in its own package.
        """
        if date_done is None:
            date_done = datetime.datetime(2026, 5, 15, 12, 0, 0)

        # Get or create a storable product for stock moves
        storable_product = self.env["product.product"].create(
            {
                "name": "Storable Pallet Product",
                "type": "consu",
                "uom_id": self.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(self.env),
            }
        )

        # Resolve locations based on picking type
        WH = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )
        if not WH:
            self.fail("No warehouse found — cannot create pickings in test.")

        if picking_type_code == "incoming":
            picking_type = self.env["stock.picking.type"].search(
                [("code", "=", "incoming"), ("warehouse_id", "=", WH.id)], limit=1
            )
            location_id = self.env.ref("stock.stock_location_suppliers")
            location_dest_id = WH.lot_stock_id
        else:
            picking_type = self.env["stock.picking.type"].search(
                [("code", "=", "outgoing"), ("warehouse_id", "=", WH.id)], limit=1
            )
            location_id = WH.lot_stock_id
            location_dest_id = self.env.ref("stock.stock_location_customers")

        picking = self.env["stock.picking"].create(
            {
                # wms_reception_valuation refuse une réception sans valeur
                # déclarée ; elle est la base de la couverture du risque.
                "wms_valeur_declaree": 1000.0,
                "partner_id": self.partner.id,
                "picking_type_id": picking_type.id,
                "location_id": location_id.id,
                "location_dest_id": location_dest_id.id,
            }
        )

        # Create the stock move
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": storable_product.id,
                "uom_id": storable_product.uom_id.id,
                "product_uom_qty": qty,
                "location_id": location_id.id,
                "location_dest_id": location_dest_id.id,
            }
        )

        # Confirm and validate
        picking.action_confirm()
        picking.action_assign()

        packages = self.env["stock.package"].create(
            [{} for _index in range(pallet_count)]
        )
        pallets = self.env["wms.pallet"].create(
            [
                {
                    "owner_id": self.partner.id,
                    "product_id": storable_product.id,
                    "carton_qty": 1,
                    "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                    "package_id": package.id,
                }
                for package in packages
            ]
        )
        package_field = (
            "result_package_id" if picking_type_code == "incoming" else "package_id"
        )
        move = picking.move_ids
        move.move_line_ids.unlink()
        self.env["stock.move.line"].create(
            [
                {
                    "move_id": move.id,
                    "picking_id": picking.id,
                    "product_id": storable_product.id,
                    "uom_id": storable_product.uom_id.id,
                    "location_id": location_id.id,
                    "location_dest_id": location_dest_id.id,
                    package_field: pallet.package_id.id,
                }
                for pallet in pallets
            ]
        )

        # Set quantity on move lines
        scan_field_exists = "barcode_scanned" in self.env["stock.move.line"]._fields
        for ml in picking.move_line_ids:
            ml.write({"quantity": qty / pallet_count, "owner_id": self.partner.id})
            if picking_type_code != "incoming" and scan_field_exists:
                # TASK-104 : si `wms_scan_enforce` est installé (avec sa
                # dépendance `stock_barcodes`), le type de sortie est armé
                # par défaut — un scan réel, pas cher, plutôt qu'un
                # désarmement du type dans ce funnel partagé. Ce module ne
                # dépend pas de `wms_scan_enforce` : le champ peut être
                # absent en installation isolée.
                ml.barcode_scanned = True

        if picking_type_code == "incoming":
            _add_reception_control(
                picking, storable_product, qty, self.partner, pallet=pallets
            )
        else:
            # Les livraisons portent elles aussi leur approbation.
            _approve_picking_tiers(picking)

        # Validate
        picking.button_validate()

        # Force date_done inside billing period
        picking.write({"date_done": date_done})
        for ml in picking.move_line_ids:
            ml.write({"date": date_done, "owner_id": self.partner.id})

        return picking

    def test_handling_in_and_out(self):
        """Handling: 10 pallets in + 4 pallets out at 20 DH each = 280.0.

        Each unit sits on its own pallet: handling counts pallets, one per
        picking (decision of 11 October 2026), never units.
        """
        self._make_tariff(
            "handling",
            rate_handling_in=20.0,
            rate_handling_out=20.0,
        )
        self._make_validated_picking("incoming", qty=10.0, pallet_count=10)
        self._make_validated_picking("outgoing", qty=4.0, pallet_count=4)
        line = self._make_line("wms_handling")
        qty = line._get_quantity_to_invoice(
            self.period_start, self.period_end, self.period_end
        )
        self.assertAlmostEqual(qty, 280.0, places=4)

    # ── Rule-of-23 (late-entry storage) ───────────────────────────────────

    # ── Règle fin de mois sur l'assiette du Stock facturable ───────────────────────
    #
    # ``_make_move_line_for_snapshot`` a été supprimée avec le repli
    # ``stock.move.line`` de ``_compute_late_entry_qty`` : chaque ligne
    # d'assiette EST désormais une palette et porte sa ``reception_datetime``
    # figée, il n'y a plus de combinaison orpheline à rattraper par une
    # heuristique de mouvement.

    def test_storage_rule23_late_rate(self):
        """Pallet arriving after day 23 → late equivalent qty = 10 * (100/260).

        Setup: rate_storage=260.0, rate_storage_late=100.0, late_rule="fixed_day_23".
        Ten pallets received on 2026-05-25 (after day 23). Expected:
        10 * (100/260).

        REQUALIFIÉ : la date d'entrée vient de
        ``wms.pallet.reception_datetime`` — l'ancrage de TASK-058 — et
        l'assiette compte les palettes, plus les unités d'une ligne de
        relevé. Dix palettes remplacent la ligne « qty=10 » : le montant
        attendu est inchangé, mais il est maintenant produit par la même
        donnée que la production.
        """
        late_product = self.env["product.product"].create(
            {
                "name": "Late Pallet Product",
                "type": "consu",
                "uom_id": self.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(self.env),
            }
        )

        # A separate contract for this test to avoid tariff uniqueness conflicts
        contract_late = self.env["contract.contract"].create(
            {
                "name": "Late Test Contract",
                "partner_id": self.partner.id,
            }
        )
        contract_late.action_wms_validate()
        tariff = self.env["wms.tariff.config"].create(
            {
                "contract_id": contract_late.id,
                "tariff_model": "storage",
                "rate_storage": 260.0,
                "rate_storage_late": 100.0,
                "late_rule": "fixed_day_23",
                "late_rule_fixed_day": 23,
            }
        )
        tariff.action_validate()

        # Dix palettes reçues le 25 mai (après le seuil du 24).
        self._make_pallets(
            10,
            received_on=datetime.datetime(2026, 5, 25, 10, 0, 0),
            product=late_product,
        )

        line = self.env["contract.line"].create(
            {
                "contract_id": contract_late.id,
                "product_id": self.product.id,
                "name": "Late storage line",
                "qty_type": "wms_storage",
                "quantity": 1.0,
                "price_unit": 260.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )

        qty = line._get_quantity_to_invoice(
            self.period_start, self.period_end, self.period_end
        )
        expected = 10.0 * (100.0 / 260.0)
        self.assertAlmostEqual(qty, expected, places=4)
        self.assertNotEqual(
            qty, 10.0, "le tarif réduit de la Règle fin de mois doit bien s'appliquer"
        )

    def test_storage_rule23_early_not_late(self):
        """Pallet arriving before day 23 (2026-05-22) → standard qty = 10.0 (no ratio).

        Pins the day-23 boundary: first_date >= threshold is False for May 22.
        REQUALIFIÉ comme le test tardif ci-dessus : dix palettes au lieu
        d'une ligne de relevé qty=10, montant attendu inchangé.
        """
        early_product = self.env["product.product"].create(
            {
                "name": "Early Pallet Product",
                "type": "consu",
                "uom_id": self.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(self.env),
            }
        )

        contract_early = self.env["contract.contract"].create(
            {
                "name": "Early Test Contract",
                "partner_id": self.partner.id,
            }
        )
        contract_early.action_wms_validate()
        tariff = self.env["wms.tariff.config"].create(
            {
                "contract_id": contract_early.id,
                "tariff_model": "storage",
                "rate_storage": 260.0,
                "rate_storage_late": 100.0,
                "late_rule": "fixed_day_23",
                "late_rule_fixed_day": 23,
            }
        )
        tariff.action_validate()

        # Dix palettes reçues le 22 mai (avant le seuil du 24).
        self._make_pallets(
            10,
            received_on=datetime.datetime(2026, 5, 22, 10, 0, 0),
            product=early_product,
        )

        line = self.env["contract.line"].create(
            {
                "contract_id": contract_early.id,
                "product_id": self.product.id,
                "name": "Early storage line",
                "qty_type": "wms_storage",
                "quantity": 1.0,
                "price_unit": 260.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )

        qty = line._get_quantity_to_invoice(
            self.period_start, self.period_end, self.period_end
        )
        self.assertAlmostEqual(qty, 10.0, places=4)

    # ── Non-3PL types unaffected ───────────────────────────────────────────

    def test_fixed_qty_type_unaffected(self):
        """contract.line with qty_type='fixed' still returns self.quantity (super())."""
        line = self.env["contract.line"].create(
            {
                "contract_id": self.contract.id,
                "product_id": self.product.id,
                "name": "Fixed line",
                "qty_type": "fixed",
                "quantity": 42.0,
                "price_unit": 100.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )
        qty = line._get_quantity_to_invoice(
            self.period_start, self.period_end, self.period_end
        )
        self.assertAlmostEqual(qty, 42.0, places=2)


@tagged("post_install", "-at_install")
class TestWmsBillingLateEntryReceptionAnchor(common.TransactionCase):
    """TASK-058 fix-request cycle 1 (F-1, INV-021, FLOW-014).

    ``_compute_late_entry_qty`` used to determine a pallet's "first month of
    storage" by finding the earliest ``stock.move.line`` landing at an
    internal location *within the current billing period only*, with no
    filter on the move's origin location and without using
    ``wms.pallet.reception_datetime`` (TASK-051). Consequence: a plain
    internal reslotting move (zone change, relocation) of a pallet that has
    been in stock for months, if it falls in the end-of-month window, was
    misread as a "fresh entry" and billed at the reduced rate — a silent
    under-billing defect. These tests prove the defect (would fail on the
    pre-fix code) and pin the fix (anchored on reception_datetime).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_dg")
        # location_id est invisible sur le formulaire de transfert sans le
        # multi-emplacement (même garde que test_pallet_open.py).
        cls.env.user.group_ids |= cls.env.ref("stock.group_stock_multi_locations")
        cls.owner = cls.env["res.partner"].create(
            {"name": "Owner Reslotting"}
        )
        cls.billing_product = cls.env["product.product"].create(
            {
                "name": "Storage Service Reslotting",
                "type": "service",
                "uom_id": cls.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(cls.env),
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.internal_picking_type = cls.env.ref("stock.picking_type_internal")
        cls.stock_loc = cls.env.ref("stock.stock_location_stock")
        cls.other_loc = cls.env["stock.location"].create(
            {
                "name": "Chambre Reslotting",
                "usage": "internal",
                "location_id": cls.stock_loc.id,
            }
        )

    # ── Fixtures ─────────────────────────────────────────────────────────

    def _contract_with_tariff(self, name):
        contract = self.env["contract.contract"].create(
            {
                "name": name,
                "partner_id": self.owner.id,
            }
        )
        contract.action_wms_validate()
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "storage",
                "rate_storage": 260.0,
                "rate_storage_late": 100.0,
                "late_rule": "fixed_day_23",
                "late_rule_fixed_day": 23,
            }
        ).action_validate()
        return contract

    def _storable_product(self, name):
        return self.env["product.product"].create(
            {
                "name": name,
                "type": "consu",
                "is_storable": True,
                "uom_id": self.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(self.env),
            }
        )

    def _make_line(self, contract, date_start):
        return self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.billing_product.id,
                "name": "Storage line reslotting",
                "qty_type": "wms_storage",
                "quantity": 1.0,
                "price_unit": 260.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": date_start,
            }
        )

    def _package_with_quant(self, product, quantity, location, name):
        package = self.env["stock.package"].create({"name": name})
        self.env["stock.quant"].create(
            {
                "product_id": product.id,
                "location_id": location.id,
                "quantity": quantity,
                "package_id": package.id,
                "owner_id": self.owner.id,
            }
        )
        return package

    def _pallet(self, product, package, reception_datetime):
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": product.id,
                "carton_qty": 1,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
                "reception_datetime": reception_datetime,
            }
        )
        pallet.state = "stored"
        return pallet

    def _relocate_package(self, product, package, quantity, src_loc, dest_loc, move_dt):
        """Reslotting : transfert interne qui déplace le colis intact.

        C'est exactement le mode de défaillance F-1 : un transfert interne
        (changement de zone), pas une entrée externe fournisseur.
        """
        picking_form = Form(
            self.env["stock.picking"].with_context(
                default_picking_type_id=self.internal_picking_type.id
            )
        )
        picking_form.location_id = src_loc
        picking_form.location_dest_id = dest_loc
        with picking_form.move_ids.new() as move_form:
            move_form.product_id = product
            move_form.product_uom_qty = quantity
        picking = picking_form.save()
        picking.action_confirm()
        picking.action_assign()
        move_lines = picking.move_ids.move_line_ids
        move_lines.write(
            {
                "package_id": package.id,
                "result_package_id": package.id,
                "owner_id": self.owner.id,
            }
        )
        picking.with_context(skip_backorder=True).button_validate()
        move_lines.write({"date": move_dt})
        return picking

    def _receive_into_package(
        self, product, quantity, dest_loc, package, move_dt, pallet
    ):
        """Entrée externe réelle (fournisseur → interne) dans un colis donné.

        Sert de témoin : une vraie entrée, contrairement à
        ``_relocate_package`` qui simule un reslotting interne.
        """
        supplier_loc = self.env.ref("stock.stock_location_suppliers")
        picking_type = self.env["stock.picking.type"].search(
            [("code", "=", "incoming"), ("company_id", "=", self.env.company.id)],
            limit=1,
        )
        picking = self.env["stock.picking"].create(
            {
                "wms_valeur_declaree": 1000.0,
                "partner_id": self.owner.id,
                "picking_type_id": picking_type.id,
                "location_id": supplier_loc.id,
                "location_dest_id": dest_loc.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": quantity,
                "location_id": supplier_loc.id,
                "location_dest_id": dest_loc.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            ml.quantity = quantity
            ml.result_package_id = package.id
            ml.owner_id = self.owner
        # La validation aligne la réception sur sa fiche de contrôle : la
        # palette n'est reçue dans ce colis que si elle le porte déjà.
        pallet.package_id = package
        _add_reception_control(picking, product, quantity, self.owner, pallet=pallet)
        picking.button_validate()
        for ml in picking.move_line_ids:
            ml.write({"date": move_dt, "owner_id": self.owner.id})
        return picking

    # ── F-1 : reslotting interne dans la fenêtre de fin de mois ─────────────

    def test_internal_reslotting_move_does_not_trigger_late_rate(self):
        """Palette en stock depuis des mois, reslotting en fenêtre de fin de
        mois → le tarif réduit ne doit PAS s'appliquer (F-1, INV-021).

        Réception en janvier (loin de toute fenêtre de fin de mois). Un
        simple changement d'emplacement (reslotting), sans aucune nouvelle
        entrée externe, a lieu le 25 mai — dans la fenêtre de fin de mois de
        la règle "fixed_day_23". Avant le correctif, ce mouvement interne
        devient "le plus ancien de la période" pour la clé
        (produit, nouvel emplacement, lot) et la palette est facturée au
        tarif réduit alors qu'elle est en stock depuis des mois.
        """
        product = self._storable_product("Reslotting Pallet Product")
        contract = self._contract_with_tariff("Contrat reslotting")
        package = self._package_with_quant(product, 10.0, self.stock_loc, "PACK-RESLOT")
        self._pallet(product, package, datetime.datetime(2026, 1, 10, 8, 0, 0))

        # Reslotting le 25 mai (après le seuil du 24) : changement de zone,
        # pas une entrée externe.
        self._relocate_package(
            product,
            package,
            10.0,
            self.stock_loc,
            self.other_loc,
            datetime.datetime(2026, 5, 25, 14, 0, 0),
        )

        period_start = datetime.date(2026, 5, 1)
        period_end = datetime.date(2026, 5, 31)

        line = self._make_line(contract, period_start)
        qty = line._get_quantity_to_invoice(period_start, period_end, period_end)

        # REQUALIFIÉ (INV-119) : l'assiette compte les palettes, plus les
        # unités produit d'une ligne de relevé. UNE palette de 10 unités vaut
        # 1, et non 10 — l'invariant testé, lui, est inchangé : le tarif
        # STANDARD s'applique, jamais le tarif réduit.
        self.assertAlmostEqual(
            qty,
            1.0,
            places=4,
            msg="Un reslotting interne ne doit jamais requalifier une "
            "palette ancienne en nouvelle entrée (tarif réduit)",
        )
        self.assertNotAlmostEqual(
            qty,
            1.0 * (100.0 / 260.0),
            places=4,
            msg="1 × (100/260) serait le tarif réduit : exactement le défaut "
            "F-1 que ce test barre",
        )

    # ── FLOW-014 : deux périodes de facturation consécutives ────────────────

    def test_two_consecutive_periods_second_month_never_late(self):
        """Facture la même palette sur son mois d'entrée puis le mois
        suivant : la seconde facture doit toujours porter le tarif normal.

        La palette entre réellement le 26 mai (après le seuil du 24) : le
        mois de mai est correctement facturé au tarif réduit. Un reslotting
        interne (changement de zone, pas une entrée) a ensuite lieu le 25
        juin, dans la fenêtre de fin de mois de juin. Avant le correctif, ce
        reslotting redevient "le mouvement le plus ancien" pour la clé
        (produit, nouvel emplacement, lot) de la période de juin et juin est
        facturé à tort au tarif réduit — exactement le scénario que FLOW-014
        exige de couvrir.
        """
        product = self._storable_product("Two Period Pallet Product")
        contract = self._contract_with_tariff("Contrat deux périodes")
        package = self.env["stock.package"].create({"name": "PACK-TWOPERIOD"})
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": product.id,
                "carton_qty": 1,
                "dimension_id": self.dimension.id,
            }
        )
        reception_dt = datetime.datetime(2026, 5, 26, 9, 0, 0)
        # Entrée externe réelle le 26 mai (après le seuil du 24) : la
        # palette entre physiquement en stock — pas un colis pré-rempli par
        # SQL. reception_datetime (TASK-051) reflète ce même instant.
        self._receive_into_package(
            product, 8.0, self.stock_loc, package, reception_dt, pallet
        )
        pallet.write({"package_id": package.id, "reception_datetime": reception_dt})
        pallet.state = "stored"

        may_start = datetime.date(2026, 5, 1)
        may_end = datetime.date(2026, 5, 31)

        line = self._make_line(contract, may_start)
        may_qty = line._get_quantity_to_invoice(may_start, may_end, may_end)
        # REQUALIFIÉ (INV-119) : une palette vaut 1, pas ses 8 unités.
        # Le rapport de tarif testé — et donc l'invariant — est identique.
        expected_late = 1.0 * (100.0 / 260.0)
        self.assertAlmostEqual(
            may_qty,
            expected_late,
            places=4,
            msg="Mai : entrée réelle après le seuil du 24 → tarif réduit "
            "(comportement attendu, sert de témoin)",
        )
        self.assertNotAlmostEqual(
            may_qty, 1.0, places=4, msg="Mai n'est pas au tarif standard"
        )

        # Reslotting interne le 25 juin (fenêtre de fin de mois de juin) —
        # aucune nouvelle entrée externe, la palette est simplement déplacée.
        self._relocate_package(
            product,
            package,
            8.0,
            self.stock_loc,
            self.other_loc,
            datetime.datetime(2026, 6, 25, 11, 0, 0),
        )

        june_start = datetime.date(2026, 6, 1)
        june_end = datetime.date(2026, 6, 30)

        june_qty = line._get_quantity_to_invoice(june_start, june_end, june_end)
        # REQUALIFIÉ (INV-119) : une palette vaut 1, pas ses 8 unités.
        self.assertAlmostEqual(
            june_qty,
            1.0,
            places=4,
            msg="Juin : aucune nouvelle entrée, seulement un reslotting → "
            "jamais rate_storage_late (FLOW-014)",
        )
        self.assertNotAlmostEqual(
            june_qty,
            expected_late,
            places=4,
            msg="Juin au tarif réduit serait le défaut F-1 sur le second mois",
        )


@tagged("post_install", "-at_install")
class TestWmsInvoiceDGGate(common.TransactionCase):
    """Test account.move DG gate logic.

    Tests the guard condition on x_wms_validation_state directly via a mock
    AccountMove singleton, avoiding the need for a full accounting setup.
    The gate is implemented in AccountMove.action_post() override; we test its
    condition by calling a helper that mimics the guard check.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create(
            {"name": "Invoice Owner"}
        )
        cls.contract = cls.env["contract.contract"].create(
            {
                "name": "Invoice Contract",
                "partner_id": cls.partner.id,
            }
        )

    def _check_gate(self, validation_state):
        """Invoke the DG gate check directly via a browse stub.

        We directly test the guard logic in AccountMove by writing a temporary
        record with the given x_wms_validation_state and x_wms_contract_id,
        then calling the validate/confirm actions.
        """
        # We test the guard by calling action_wms_invoice_validate and
        # action_wms_invoice_confirm with controlled state values.
        # This tests the model logic without needing a real posted invoice.
        Move = self.env["account.move"]

        # Use write_vals approach: create a mock record via new() (no DB record)
        move = Move.new(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner.id,
                "x_wms_contract_id": self.contract.id,
                "x_wms_validation_state": validation_state,
            }
        )
        return move

    def test_dg_gate_draft_blocks_validate_action(self):
        """action_wms_invoice_validate works when state is draft (resp. admin only)."""
        # The validate action should succeed on a draft move (it just sets state)
        # We test that calling validate on non-draft raises UserError
        move = self._check_gate("validated")
        with self.assertRaises(UserError):
            # Already validated → cannot validate again
            move.action_wms_invoice_validate()

    def test_dg_gate_confirm_requires_validated_state(self):
        """action_wms_invoice_confirm raises UserError when state is draft."""
        move = self._check_gate("draft")
        with self.assertRaises(UserError):
            # DG cannot confirm a draft-state invoice
            move.action_wms_invoice_confirm()

    def test_dg_gate_confirm_allowed_when_validated(self):
        """action_wms_invoice_confirm raises UserError unless DG group.

        DG check (has_group) will fail in test env without DG group assignment —
        the test verifies the group check fires, not that it passes.
        """
        move = self._check_gate("validated")
        with self.assertRaises(UserError):
            # User doesn't have DG group → UserError expected
            move.action_wms_invoice_confirm()

    def test_x_wms_validation_state_field_exists(self):
        """x_wms_validation_state field is present on account.move."""
        Move = self.env["account.move"]
        self.assertIn("x_wms_validation_state", Move._fields)
        self.assertIn("x_wms_contract_id", Move._fields)
        self.assertIn("x_wms_period_start", Move._fields)
        self.assertIn("x_wms_period_end", Move._fields)


@tagged("post_install", "-at_install")
class TestWmsInvoiceActionPost(common.TransactionCase):
    """Test that action_post() DG gate works on a real account.move record.

    Creates a real posted-eligible out_invoice and verifies:
    - action_post() raises UserError while x_wms_validation_state != "invoiced"
    - the DG confirmation of a validated invoice posts it (state == "posted")
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_resp_admin")
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_dg")
        cls.partner = cls.env["res.partner"].create(
            {"name": "DG Gate Test Partner"}
        )
        cls.contract = cls.env["contract.contract"].create(
            {
                "name": "DG Gate Contract",
                "partner_id": cls.partner.id,
            }
        )

    def _get_sale_journal(self):
        """Return a sale journal, creating one if necessary."""
        journal = self.env["account.journal"].search(
            [("type", "=", "sale"), ("company_id", "=", self.env.company.id)],
            limit=1,
        )
        if not journal:
            journal = self.env["account.journal"].create(
                {
                    "name": "Test Sales Journal",
                    "type": "sale",
                    "code": "TSALE",
                    "company_id": self.env.company.id,
                }
            )
        return journal

    def _get_income_account(self):
        """Return an income account for invoice lines.

        Odoo 19 replaced ``account.account.company_id`` with the many2many
        ``company_ids``: a chart of accounts can now be shared between
        companies. Searching on the old field raises, so the filter goes
        through ``company_ids``.
        """
        domain_base = [("company_ids", "in", self.env.company.id)]
        account = self.env["account.account"].search(
            [("account_type", "=", "income")] + domain_base, limit=1
        )
        if not account:
            account = self.env["account.account"].search(
                [("account_type", "like", "income")] + domain_base, limit=1
            )
        return account

    def _invoice_line_source(self):
        product = self.env["product.product"].create(
            {
                "name": "3PL Invoice Service",
                "type": "service",
                "uom_id": self.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(self.env),
            }
        )
        contract_line = self.env["contract.line"].create(
            {
                "contract_id": self.contract.id,
                "product_id": product.id,
                "name": "Posting gate source line",
                "qty_type": "fixed",
                "quantity": 1.0,
                "price_unit": 260.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": datetime.date(2026, 5, 1),
            }
        )
        return product, contract_line

    def _invoice_values(self, journal, account, product, contract_line):
        return {
            "move_type": "out_invoice",
            "partner_id": self.partner.id,
            "company_id": self.contract.company_id.id,
            "currency_id": self.contract.currency_id.id,
            "journal_id": journal.id,
            "invoice_date": datetime.date(2026, 5, 31),
            "invoice_payment_term_id": self.contract.payment_term_id.id or False,
            "x_wms_contract_id": self.contract.id,
            "x_wms_period_start": datetime.date(2026, 5, 1),
            "x_wms_period_end": datetime.date(2026, 5, 31),
            "x_wms_validation_state": "draft",
            "invoice_line_ids": [
                (
                    0,
                    0,
                    {
                        "name": "3PL Storage May 2026",
                        "product_id": product.id,
                        "quantity": 100.0,
                        "price_unit": 260.0,
                        "account_id": account.id if account else False,
                        "contract_line_id": contract_line.id,
                    },
                )
            ],
        }

    def _make_invoice(self, validation_state="draft"):
        """Create a real draft out_invoice with x_wms_contract_id set."""
        journal = self._get_sale_journal()
        account = self._get_income_account()
        product, contract_line = self._invoice_line_source()
        invoice_vals = self._invoice_values(journal, account, product, contract_line)
        move = self.env["contract.contract"]._wms_create_billing_move(invoice_vals)
        if validation_state == "validated":
            move.action_wms_invoice_validate()
        return move

    def test_action_post_blocked_when_draft(self):
        """action_post() raises UserError while x_wms_validation_state == 'draft'."""
        move = self._make_invoice(validation_state="draft")
        self.assertEqual(move.state, "draft")
        with self.assertRaises(UserError):
            move.action_post()

    def test_action_post_blocked_when_validated(self):
        """action_post() raises UserError while x_wms_validation_state == 'validated'
        (only 'invoiced' is allowed to pass through the DG gate).
        """
        move = self._make_invoice(validation_state="validated")
        self.assertEqual(move.state, "draft")
        with self.assertRaises(UserError):
            move.action_post()

    def test_dg_confirmation_posts_the_move(self):
        """The DG confirmation sets 'invoiced' and posts in the same action."""
        move = self._make_invoice(validation_state="validated")
        self.assertEqual(move.state, "draft")
        move.action_wms_invoice_confirm()
        self.assertEqual(move.x_wms_validation_state, "invoiced")
        self.assertEqual(move.state, "posted")
