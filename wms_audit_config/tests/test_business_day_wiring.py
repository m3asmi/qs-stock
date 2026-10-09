# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""TASK-085 — câblage de la frontière du jour métier dans ses consommateurs.

``res.company.wms_business_day`` existait déjà et était testé
(``test_business_day.py``, INV-135) mais rien ne l'appelait :
``wms_3pl_billing`` (Règle fin de mois) et ``wms_forfait_overrun``
(couverture contractuelle) découpaient encore le jour calendaire sur un
``.date()`` UTC naïf implicite, et ``wms_stock_snapshot`` clôturait chaque
jour à 23:59:59 UTC. Ces tests prouvent que les points d'extension exposés
par ces trois modules sont bien surchargés ici, avec un fuseau de clôture
décalé de UTC (Africa/Casablanca, UTC+1) pour qu'un mauvais câblage se voie.
"""
import datetime

from odoo.tests.common import TransactionCase


def _wms_category_vals(env):
    """Catégorie ONSSA, uniquement là où le champ existe (voir wms_3pl_billing)."""
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref("wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


class TestBusinessDayWiring(TransactionCase):
    """TASK-085 — plus aucun consommateur ne recalcule le jour métier localement."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_resp_admin")
        cls.company = cls.env.company
        cls.company.wms_closing_tz = "Africa/Casablanca"

    # ── Hooks au niveau méthode ──────────────────────────────────────────

    def test_contract_line_hook_matches_business_day(self):
        """``contract.line._wms_business_day_of`` route par le jour métier."""
        # 22:50 UTC (23:50 locale, le 30) et 23:10 UTC (00:10 locale, le 31) :
        # deux horodatages tels qu'Odoo les stocke (naïfs, en UTC).
        before = datetime.datetime(2026, 5, 30, 22, 50, 0)
        after = datetime.datetime(2026, 5, 30, 23, 10, 0)

        owner = self.env["res.partner"].create({"name": "QA Hook Owner"})
        contract = self.env["contract.contract"].create(
            {
                "name": "QA Hook Contract",
                "partner_id": owner.id,
                "company_id": self.company.id,
            }
        )
        contract.action_wms_validate()
        product = self.env["product.product"].create(
            {
                "name": "QA Hook Service",
                "type": "service",
                "uom_id": self.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(self.env),
            }
        )
        line = self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": product.id,
                "name": "QA hook line",
                "qty_type": "wms_storage",
                "quantity": 1.0,
                "price_unit": 260.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": datetime.date(2026, 5, 1),
            }
        )

        day_before = line._wms_business_day_of(before)
        day_after = line._wms_business_day_of(after)

        self.assertNotEqual(day_before, day_after)
        self.assertEqual(day_before, self.company.wms_business_day(before))
        self.assertEqual(day_after, self.company.wms_business_day(after))

    def test_occupancy_record_hook_matches_business_day(self):
        """``wms.occupancy.record._wms_business_day_of`` route par le jour métier."""
        # Mêmes deux horodatages naïfs UTC que le test précédent.
        before = datetime.datetime(2026, 5, 30, 22, 50, 0)
        after = datetime.datetime(2026, 5, 30, 23, 10, 0)

        occupancy = self.env["wms.occupancy.record"]
        day_before = occupancy._wms_business_day_of(before)
        day_after = occupancy._wms_business_day_of(after)

        self.assertNotEqual(day_before, day_after)
        self.assertEqual(day_before, self.company.wms_business_day(before))
        self.assertEqual(day_after, self.company.wms_business_day(after))

    def test_stock_snapshot_cutoff_matches_business_day_end(self):
        """``wms.stock.snapshot._wms_snapshot_cutoff`` clôture le jour métier."""
        snapshot_date = datetime.date(2026, 5, 30)
        cutoff = self.env["wms.stock.snapshot"]._wms_snapshot_cutoff(snapshot_date)

        # Fin du 30 mai à Casablanca (UTC+1) == 22:59:59 UTC.
        self.assertEqual(cutoff, datetime.datetime(2026, 5, 30, 22, 59, 59))
        self.assertEqual(self.company.wms_business_day(cutoff), snapshot_date)

        one_second_later = cutoff + datetime.timedelta(seconds=1)
        self.assertNotEqual(
            self.company.wms_business_day(one_second_later), snapshot_date
        )

    # ── Régression comportementale ───────────────────────────────────────

    def test_late_storage_rule_counts_on_business_day(self):
        """Fin de mois — une palette reçue à 23:10 UTC le 23 mai bascule au tarif réduit.

        23:10 UTC le 23 mai est 00:10 le 24 à Casablanca (UTC+1) : le seuil de
        fin de mois (``fixed_day_23`` réduit à partir du 24, voir
        ``wms.tariff.config._wms_get_late_threshold_day``) doit s'appliquer,
        alors que le jour calendaire UTC naïf (23) la classerait encore au
        tarif plein. Sans le câblage de TASK-085, cette palette serait
        facturée au tarif plein (qty=1.0) malgré une réception locale du 24 ;
        avec le câblage, elle bascule au tarif réduit — aucune formule de
        montant n'a changé, seul le jour retenu diffère.
        """
        owner = self.env["res.partner"].create({"name": "QA Late Rule Owner"})
        product = self.env["product.product"].create(
            {
                "name": "QA Late Rule Product",
                "type": "consu",
                "uom_id": self.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(self.env),
            }
        )
        contract = self.env["contract.contract"].create(
            {
                "name": "QA Late Rule Contract",
                "partner_id": owner.id,
                "company_id": self.company.id,
            }
        )
        contract.action_wms_validate()
        tariff = self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "storage",
                "rate_storage": 260.0,
                "rate_storage_late": 100.0,
                "late_rule": "fixed_day_23",
                "late_rule_fixed_day": 23,
            }
        )
        tariff.action_validate()

        # 23:10 UTC (naïf, tel qu'Odoo le stocke) == 00:10 le 24 à Casablanca
        # (UTC+1) : jour métier 24 mai.
        reception = datetime.datetime(2026, 5, 23, 23, 10, 0)
        # Reçue, donc rangée dans un colis posé en stock : une palette en
        # brouillon ne se facture pas (décision du 9 octobre 2026).
        package = self.env["stock.package"].create(
            {"location_id": self.env.ref("stock.stock_location_stock").id}
        )
        self.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": product.id,
                "carton_qty": 1,
                "dimension_id": self.env.ref(
                    "wms_pallet.pallet_dimension_euro"
                ).id,
                "reception_datetime": reception,
                "company_id": self.company.id,
                "package_id": package.id,
                "state": "stored",
            }
        )

        line = self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": product.id,
                "name": "QA late storage line",
                "qty_type": "wms_storage",
                "quantity": 1.0,
                "price_unit": 260.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": datetime.date(2026, 5, 1),
            }
        )

        qty = line._get_quantity_to_invoice(
            datetime.date(2026, 5, 1),
            datetime.date(2026, 5, 31),
            datetime.date(2026, 5, 31),
        )
        expected_late = 1.0 * (100.0 / 260.0)
        self.assertAlmostEqual(qty, expected_late, places=4)
        self.assertNotEqual(
            qty,
            1.0,
            "le tarif réduit de fin de mois doit s'appliquer : la réception à "
            "23:10 UTC est le 24 mai à Casablanca, pas le 23",
        )
