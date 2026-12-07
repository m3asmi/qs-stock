# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Fixtures partagées des tests de la demande de sortie (TASK-082).

Deux clients (Alpha et Gamma) possèdent du stock du même article : c'est le
décor imposé par FLOW-089 / UAT-02. Les palettes sont créées comme dans
``wms_picking_strategy`` (colis + quant + palette ``stored``) pour que la
proposition et la réservation observent le même stock.
"""

import base64
import io
from datetime import date

from openpyxl import Workbook

from odoo.tests.common import TransactionCase

# En-têtes du format de sortie utilisés par les classeurs de test. L'ordre est libre :
# la reconnaissance se fait par alias, pas par position.
HEADER = [
    "Client",
    "Référence article",
    "Désignation",
    "Quantité",
    "Unité",
    "Palette",
    "Lot",
    "DLC",
]


def make_xlsx(rows):
    """Build an in-memory XLSX workbook without formulas, base64 as a str.

    Odoo 20 binary fields refuse bytes: a base64 str is what RPC sends.
    """
    workbook = Workbook()
    worksheet = workbook.active
    for row in rows:
        worksheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return base64.b64encode(buffer.getvalue()).decode()


class OutboundRequestCase(TransactionCase):
    @classmethod
    def _disable_tier_validation(cls):
        """Neutraliser les paliers d'approbation posés sur les transferts.

        Ce module ne dépend pas de ``wms_picking_workflow`` (TASK-068) ; le
        modèle n'existe donc pas dans un run ciblé, mais existe dans la suite
        complète. Vérifier qu'aucun palier ne bloque la génération d'un
        picking de sortie est explicitement demandé par le contrat.
        """
        if "tier.definition" not in cls.env:
            return
        cls.env["tier.definition"].search(
            [("model_id.model", "=", "stock.picking")]
        ).unlink()

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._disable_tier_validation()
        cls.alpha = cls.env["res.partner"].create({"name": "Client Alpha 082"})
        cls.gamma = cls.env["res.partner"].create({"name": "Client Gamma 082"})
        category_vals = {"name": "PEC TASK-082"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_082"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.customer_loc = cls.env.ref("stock.stock_location_customers")
        cls.picking_type_out = cls.env.ref("stock.picking_type_out")
        cls.shelf = cls.env["stock.location"].create(
            {
                "name": "Allée A1 082",
                "usage": "internal",
                "location_id": cls.stock.id,
            }
        )

        cls.product_a = cls._make_product("Article A 082", "PA-082")
        cls.product_b = cls._make_product("Article B 082", "PB-082")
        cls.product_shared = cls._make_product("Article Partagé 082", "PS-082")

        # Alpha : 200 cartons de A, répartis sur quatre palettes.
        cls.alpha_pallets_a = [
            cls._make_pallet(
                cls.product_a,
                50,
                owner=cls.alpha,
                expiry_date=date(2027, 1, 1 + index),
                name="A%02d" % index,
            )
            for index in range(4)
        ]
        # Gamma possède du B : Alpha n'en a aucun (ligne « indisponible »).
        cls.gamma_pallet_b = cls._make_pallet(
            cls.product_b, 40, owner=cls.gamma, expiry_date=date(2027, 6, 1), name="B00"
        )

    # ------------------------------------------------------------------
    # Fabriques
    # ------------------------------------------------------------------
    @classmethod
    def _make_product(cls, name, default_code):
        vals = {"name": name, "default_code": default_code, "is_storable": True}
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            vals["wms_zone_category_id"] = cls.category.id
        return cls.env["product.product"].create(vals)

    @classmethod
    def _make_pallet(
        cls,
        product,
        carton_qty,
        owner,
        expiry_date=None,
        lot=None,
        name="P",
        location=None,
    ):
        package = cls.env["stock.package"].create(
            {"name": "PACK-082-%s-%s" % (product.default_code, name)}
        )
        quant_vals = {
            "product_id": product.id,
            "location_id": (location or cls.shelf).id,
            "quantity": carton_qty,
            "package_id": package.id,
        }
        if lot:
            quant_vals["lot_id"] = lot.id
        cls.env["stock.quant"].create(quant_vals)
        vals = {
            "owner_id": owner.id,
            "product_id": product.id,
            "sanitary_category_id": cls.category.id,
            "carton_qty": carton_qty,
            "dimension_id": cls.dimension.id,
            "package_id": package.id,
        }
        if expiry_date is not None or lot is not None:
            line_vals = {"carton_qty": carton_qty}
            if expiry_date is not None:
                line_vals["expiry_date"] = expiry_date
            if lot is not None:
                line_vals["lot_id"] = lot.id
            vals["lot_line_ids"] = [(0, 0, line_vals)]
        pallet = cls.env["wms.pallet"].create(vals)
        pallet.state = "stored"
        return pallet

    # ------------------------------------------------------------------
    # Helpers de demande / import
    # ------------------------------------------------------------------
    def _make_request(self, owner=None, strategy=None, pallet=None):
        vals = {
            "owner_id": (owner or self.alpha).id,
            "requested_date": date(2026, 9, 7),
        }
        if strategy:
            vals["wms_picking_strategy"] = strategy
        if pallet is not None:
            vals["strategy_pallet_id"] = pallet.id
        return self.env["wms.outbound.request"].create(vals)

    def _import(self, request, rows, filename="listing_sortie.xlsx", raw=None):
        if isinstance(raw, bytes):
            # Odoo 20 binary fields refuse bytes: send base64 as a str, like RPC.
            raw = raw.decode()
        wizard = self.env["wms.outbound.request.import"].create(
            {
                "request_id": request.id,
                "file": raw if raw is not None else make_xlsx(rows),
                "filename": filename,
            }
        )
        wizard.action_import()
        return request

    # ------------------------------------------------------------------
    # Classeur de référence FLOW-088 : 20 lignes, 6 rejets attendus
    # ------------------------------------------------------------------
    def flow_088_rows(self):
        """Le classeur FLOW-088.

        Depuis la décision de l'exploitant du 2026-09-24, deux lignes du même
        article et du même lot sont un doublon quelle que soit leur référence
        client : les 14 lignes exploitables portent donc 14 articles distincts
        (PA-082 et 13 articles créés ici, chacun avec une palette d'Alpha),
        au lieu de 14 références client du même article.
        """
        rows = [list(HEADER)]
        good = []
        for index in range(14):
            code = "PA-082" if index == 0 else "PF-082-%02d" % index
            if index and not self.env["product.product"].search_count(
                [("default_code", "=", code)]
            ):
                product = self._make_product("Article F 082-%02d" % index, code)
                self._make_pallet(product, 50, owner=self.alpha, name="F%02d" % index)
            good.append(
                [
                    "REF-CLI-%03d" % index,
                    code,
                    "Article %s" % code,
                    5,
                    "carton",
                    "",
                    "",
                    "",
                ]
            )
        rows.extend(good)
        # 3 articles introuvables au catalogue.
        for index in range(3):
            rows.append(
                [
                    "REF-CLI-X%d" % index,
                    "ZZ-999",
                    "Article fantôme",
                    2,
                    "carton",
                    "",
                    "",
                    "",
                ]
            )
        # 2 doublons stricts de lignes déjà présentes.
        rows.append(list(good[0]))
        rows.append(list(good[1]))
        # 1 quantité indisponible : Alpha ne possède aucun carton de B.
        rows.append(
            ["REF-CLI-B", "PB-082", "Article B 082", 3, "carton", "", "", ""]
        )
        return rows
