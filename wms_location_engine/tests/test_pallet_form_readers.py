# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La fiche palette s'ouvre pour un lecteur sans droit de stock (16 octobre 2026).

La suggestion du moteur lit le stock et les emplacements : elle n'est montrée
qu'aux utilisateurs du stock. Un lecteur de la palette (finance, libération de
quarantaine) ouvre la fiche sans elle.
"""

from lxml import etree

from odoo.fields import Command
from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestPalletFormReaders(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Une catégorie sanitaire : une couche client (ONSSA) l'exige sur tout
        # article stockable.
        category = cls.env["wms.zone.category"].create(
            {"name": "Reader category", "code": "READER_CAT"}
        )
        cls.pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.env["res.partner"].create({"name": "Reader owner"}).id,
                "product_id": cls.env["product.product"]
                .create(
                    {
                        "name": "Reader article",
                        "is_storable": True,
                        "wms_zone_category_id": category.id,
                    }
                )
                .id,
                "sanitary_category_id": category.id,
                "carton_qty": 10,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
            }
        )
        cls.reader = cls.env["res.users"].create(
            {
                "name": "Pallet reader",
                "login": "pallet-reader@form.test",
                "group_ids": [
                    Command.set(
                        [
                            cls.env.ref("base.group_user").id,
                            cls.env.ref("wms_security.group_finance").id,
                        ]
                    )
                ],
            }
        )

    def test_reader_without_stock_rights_opens_the_pallet(self):
        self.assertFalse(self.reader.has_group("stock.group_stock_user"))
        form = Form(self.pallet.with_user(self.reader))
        self.assertEqual(form.carton_qty, 10)
        self.assertFalse(self._suggestion_nodes(self.reader))

    def test_stock_user_still_sees_the_suggestion(self):
        self.assertTrue(self._suggestion_nodes(self.env.user))

    def _suggestion_nodes(self, user):
        arch = (
            self.env["wms.pallet"].with_user(user).get_view(view_type="form")["arch"]
        )
        return etree.fromstring(arch).xpath(
            "//field[@name='wms_suggested_location_id']"
        )
