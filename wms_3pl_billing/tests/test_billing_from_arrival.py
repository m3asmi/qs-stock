# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Une palette se facture depuis son arrivée (décision du 9 octobre 2026).

Le listing crée ses palettes en brouillon à sa confirmation, avant le camion.
L'entreposage et la couverture du risque les lisaient sans regarder leur état,
datées de leur création : une palette annoncée était facturée dès l'annonce,
et une palette qui n'arrivait jamais l'était chaque mois. Désormais :

- reçue, une palette est datée de la validation de sa réception
  (``wms_reception_control``, au passage de « brouillon » à « rangée ») ;
- encore en brouillon, elle n'est facturée ni en entreposage ni en
  couverture du risque, quelle que soit sa date ;
- la Règle fin de mois lit cette date d'arrivée.

Une assiette déjà facturée ne se réécrit pas, même quand l'une de ses
palettes repasse en brouillon : voir ``test_invoice_generation.py``.
"""
import datetime

from freezegun import freeze_time

from odoo.tests import common, tagged

from .common_received_pallets import create_received_pallets
from .test_wms_3pl_billing import _add_reception_control, _wms_category_vals

APRIL = (datetime.date(2026, 4, 1), datetime.date(2026, 4, 30))
MAY = (datetime.date(2026, 5, 1), datetime.date(2026, 5, 31))
JUNE = (datetime.date(2026, 6, 1), datetime.date(2026, 6, 30))


class BillingFromArrivalCase(common.TransactionCase):
    """Un client, son contrat validé, l'entreposage et la couverture du risque.

    Tarif d'entreposage 260, réduit à 100 pour une entrée à partir du 24
    (Règle fin de mois ``fixed_day_23``) ; couverture du risque à 0,17 % de la
    valeur déclarée.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_resp_admin")
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_dg")
        cls.owner = cls.env["res.partner"].create({"name": "Client à l'arrivée"})
        unit = cls.env.ref("uom.product_uom_unit")
        cls.service = cls.env["product.product"].create(
            {
                "name": "Prestation facturée à l'arrivée",
                "type": "service",
                "uom_id": unit.id,
                **_wms_category_vals(cls.env),
            }
        )
        cls.article = cls.env["product.product"].create(
            {
                "name": "Article reçu",
                "type": "consu",
                "is_storable": True,
                "uom_id": unit.id,
                **_wms_category_vals(cls.env),
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.contract = cls.env["contract.contract"].create(
            {
                "name": "Contrat facturé à l'arrivée",
                "partner_id": cls.owner.id,
                # Le taux facturé est celui du contrat, plus celui de la grille.
                "wms_risk_coverage_rate": 0.17,
            }
        )
        cls.contract.action_wms_validate()
        for tariff_model, values in (
            (
                "storage",
                {
                    "rate_storage": 260.0,
                    "rate_storage_late": 100.0,
                    "late_rule": "fixed_day_23",
                    "late_rule_fixed_day": 23,
                },
            ),
            ("insurance", {"rate_insurance": 0.17}),
        ):
            cls.env["wms.tariff.config"].create(
                {"contract_id": cls.contract.id, "tariff_model": tariff_model, **values}
            ).action_validate()
        cls.storage_line, cls.insurance_line = cls.env["contract.line"].create(
            [
                {
                    "contract_id": cls.contract.id,
                    "product_id": cls.service.id,
                    "name": name,
                    "qty_type": qty_type,
                    "quantity": 1.0,
                    "price_unit": price_unit,
                    "recurring_rule_type": "monthly",
                    "recurring_interval": 1,
                    "date_start": APRIL[0],
                }
                for name, qty_type, price_unit in (
                    ("Entreposage", "wms_storage", 260.0),
                    ("Couverture du risque", "wms_insurance", 1.0),
                )
            ]
        )

    def _pallet_vals(self, reception_datetime, declared_value):
        return {
            "owner_id": self.owner.id,
            "product_id": self.article.id,
            "carton_qty": 1,
            "dimension_id": self.dimension.id,
            "declared_value": declared_value,
            "reception_datetime": reception_datetime,
            "company_id": self.env.company.id,
        }

    def _qty(self, line, period):
        return line._get_quantity_to_invoice(period[0], period[1], period[1])

    def _basis(self, period):
        return self.env["wms.billing.stock.basis"].search(
            [
                ("contract_id", "=", self.contract.id),
                ("period_start", "=", period[0]),
                ("period_end", "=", period[1]),
            ]
        )


@tagged("post_install", "-at_install")
class TestPalletNeverReceived(BillingFromArrivalCase):
    """Une palette restée en brouillon n'est jamais facturée."""

    def test_draft_pallet_is_billed_neither_for_storage_nor_for_insurance(self):
        """Ni entreposage ni couverture du risque, quelle que soit sa date ;
        la palette reçue à côté d'elle, elle, est facturée."""
        received = create_received_pallets(
            self.env["wms.pallet"],
            [self._pallet_vals(datetime.datetime(2026, 5, 10, 10, 0), 10000.0)],
        )
        # Annoncées en avril et en mai, jamais reçues : sans la règle, la
        # première serait du stock initial de mai, la seconde une entrée.
        announced = self.env["wms.pallet"].create(
            [
                self._pallet_vals(datetime.datetime(2026, 4, 20, 10, 0), 20000.0),
                self._pallet_vals(datetime.datetime(2026, 5, 12, 10, 0), 40000.0),
            ]
        )
        self.assertEqual(set(announced.mapped("state")), {"draft"})

        for period in (MAY, JUNE):
            self.assertEqual(self._qty(self.storage_line, period), 1.0)
            self.assertEqual(self._basis(period).pallet_id, received)
        self.assertEqual(self._qty(self.insurance_line, APRIL), 0.0)
        self.assertAlmostEqual(self._qty(self.insurance_line, MAY), 17.0, places=2)
        self.assertEqual(self._qty(self.insurance_line, JUNE), 0.0)


@tagged("post_install", "-at_install")
class TestCancelledPalletNeverBilled(BillingFromArrivalCase):
    """Décision du 11 octobre 2026 : une palette annulée n'est jamais arrivée."""

    def test_cancelled_pallet_is_billed_neither_for_storage_nor_for_insurance(self):
        received = create_received_pallets(
            self.env["wms.pallet"],
            [self._pallet_vals(datetime.datetime(2026, 5, 10, 10, 0), 10000.0)],
        )
        # Datée dans la période, comme une palette annoncée puis annulée.
        cancelled = self.env["wms.pallet"].create(
            self._pallet_vals(datetime.datetime(2026, 5, 12, 10, 0), 40000.0)
        )
        cancelled._wms_cancel_announced()

        self.assertEqual(self._qty(self.storage_line, MAY), 1.0)
        self.assertEqual(self._basis(MAY).pallet_id, received)
        self.assertAlmostEqual(self._qty(self.insurance_line, MAY), 17.0, places=2)


@tagged("post_install", "-at_install")
class TestBilledFromReceptionValidation(BillingFromArrivalCase):
    """De l'annonce à la facture : la validation de la réception date la palette.

    Exige ``wms_reception_control`` et le circuit d'approbation de
    ``wms_picking_workflow``, sans lesquels aucune réception ne se valide ;
    ni l'un ni l'autre n'est une dépendance de ce module.
    """

    def setUp(self):
        super().setUp()
        if "wms.reception.control" not in self.env or not self.env.ref(
            "wms_picking_workflow.group_n2_chef_entrepot", raise_if_not_found=False
        ):
            self.skipTest("wms_reception_control and wms_picking_workflow are optional")

    def _announce(self, when):
        """Une réception d'une palette, annoncée à ``when`` : la palette naît
        en brouillon sur sa fiche de contrôle, comme à la confirmation d'un
        listing."""
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )
        supplier = self.env.ref("stock.stock_location_suppliers")
        with freeze_time(when):
            picking = self.env["stock.picking"].create(
                {
                    # wms_reception_valuation exige la valeur déclarée ; la
                    # palette la reçoit, base de sa couverture du risque.
                    "wms_valeur_declaree": 10000.0,
                    "partner_id": self.owner.id,
                    "picking_type_id": warehouse.in_type_id.id,
                    "location_id": supplier.id,
                    "location_dest_id": warehouse.lot_stock_id.id,
                }
            )
            self.env["stock.move"].create(
                {
                    "picking_id": picking.id,
                    "product_id": self.article.id,
                    "uom_id": self.article.uom_id.id,
                    "product_uom_qty": 1.0,
                    "location_id": supplier.id,
                    "location_dest_id": warehouse.lot_stock_id.id,
                }
            )
            picking.action_confirm()
            picking.action_assign()
            picking.move_line_ids.write({"quantity": 1.0, "owner_id": self.owner.id})
            _add_reception_control(picking, self.article, 1.0, self.owner)
        pallet = picking.wms_reception_control_ids.line_ids.pallet_id
        self.assertEqual(pallet.state, "draft")
        return picking, pallet

    def _receive(self, picking, when):
        with freeze_time(when):
            picking.button_validate()
        self.assertEqual(picking.state, "done")

    def test_announced_on_the_20th_received_on_the_25th_is_billed_late(self):
        """Annoncée le 20, reçue le 25 : tarif réduit de son mois d'entrée."""
        picking, pallet = self._announce("2026-05-20 10:00:00")
        self._receive(picking, "2026-05-25 10:00:00")

        self.assertEqual(pallet.state, "stored")
        self.assertEqual(
            pallet.reception_datetime, datetime.datetime(2026, 5, 25, 10, 0)
        )
        self.assertAlmostEqual(
            self._qty(self.storage_line, MAY), 100.0 / 260.0, places=6
        )
        self.assertEqual(
            self._basis(MAY).reception_datetime, pallet.reception_datetime
        )
        self.assertAlmostEqual(self._qty(self.insurance_line, MAY), 17.0, places=2)

    def test_announced_on_the_29th_received_on_the_2nd_bills_from_the_2nd(self):
        """Annoncée le 29 mai, reçue le 2 juin : rien en mai ; juin facture
        une entrée du mois, au tarif standard (le 2 est avant le seuil)."""
        picking, pallet = self._announce("2026-05-29 10:00:00")
        self._receive(picking, "2026-06-02 10:00:00")

        self.assertEqual(
            pallet.reception_datetime, datetime.datetime(2026, 6, 2, 10, 0)
        )
        self.assertEqual(self._qty(self.storage_line, MAY), 0.0)
        self.assertFalse(self._basis(MAY))
        self.assertEqual(self._qty(self.insurance_line, MAY), 0.0)
        self.assertEqual(self._qty(self.storage_line, JUNE), 1.0)
        self.assertEqual(self._basis(JUNE).reason, "receipt")
        self.assertAlmostEqual(self._qty(self.insurance_line, JUNE), 17.0, places=2)
