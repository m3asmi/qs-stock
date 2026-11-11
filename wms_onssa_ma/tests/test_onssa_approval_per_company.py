# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le numéro d'agrément ONSSA est une valeur par société sur la catégorie partagée.

La nomenclature (5 agréments, 26 sous-catégories) est commune à la base ; le
numéro qu'un entrepôt détient est la donnée de sa société. Le script de
migration de 20.0.2.1.0 porte les numéros déjà saisis sur la société qui a
des emplacements dans la catégorie, sinon sur la société principale.
"""
from odoo.modules.module import load_script
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import SQL
from odoo.tools.misc import file_path

MIGRATION = "wms_onssa_ma/migrations/20.0.2.1.0/pre-migrate.py"


@tagged("at_install", "-post_install")
class TestOnssaApprovalPerCompany(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Category = cls.env["wms.zone.category"]
        cls.company_a = cls.env.ref("base.main_company")
        cls.company_b = cls.env["res.company"].create({"name": "Entrepôt B ONSSA"})
        cls.master = Category.search([("code", "=", "PEC_CONGELES")], limit=1)
        # Deux agréments de test, hors nomenclature : aucun emplacement existant
        # ne doit fausser le choix de la société.
        cls.with_location = Category.create(
            {"name": "Agrément migré B", "code": "T_MIG_B", "onssa_master": True}
        )
        cls.with_location_child = Category.create(
            {
                "name": "Sous-catégorie migrée B",
                "code": "T_MIG_B_01",
                "parent_id": cls.with_location.id,
            }
        )
        cls.without_location = Category.create(
            {"name": "Agrément sans emplacement", "code": "T_MIG_NONE", "onssa_master": True}
        )
        warehouse_b = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company_b.id)], limit=1
        )
        # L'emplacement est classé dans la sous-catégorie : la hiérarchie compte.
        cls.env["stock.location"].create(
            {
                "name": "Chambre B",
                "usage": "internal",
                "location_id": warehouse_b.lot_stock_id.id,
                "company_id": cls.company_b.id,
                "wms_zone_category_id": cls.with_location_child.id,
            }
        )

    # T1 -----------------------------------------------------------------
    def test_number_written_under_a_company_is_not_read_under_another(self):
        under_a = self.master.with_company(self.company_a)
        under_b = self.master.with_company(self.company_b)
        under_a.onssa_approval_ref = "EF.1"
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertFalse(under_b.onssa_approval_ref, "B lit vide")
        under_b.onssa_approval_ref = "EF.2"
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual(under_a.onssa_approval_ref, "EF.1")
        self.assertEqual(under_b.onssa_approval_ref, "EF.2")

    def test_field_is_company_dependent_char(self):
        field = self.env["wms.zone.category"]._fields["onssa_approval_ref"]
        self.assertTrue(field.company_dependent)
        self.assertEqual(field.type, "char")
        self.assertFalse(field.required)
        self.assertFalse(field.translate)
        self.assertEqual(field.string, "ONSSA Approval")

    # T2 -----------------------------------------------------------------
    def _column_type(self):
        self.env.cr.execute(
            """
            SELECT udt_name FROM information_schema.columns
             WHERE table_name = 'wms_zone_category'
               AND column_name = 'onssa_approval_ref'
            """
        )
        return self.env.cr.fetchone()[0]

    def _put_back_varchar(self, values):
        """Remet la colonne dans l'état d'avant 20.0.2.1.0, avec ces numéros.

        Le changement de type est annulé avec la transaction du test.
        """
        self.env.flush_all()
        cr = self.env.cr
        cr.execute(SQL(
            "ALTER TABLE wms_zone_category"
            " ALTER COLUMN onssa_approval_ref TYPE varchar USING NULL"
        ))
        for category, number in values.items():
            cr.execute(SQL(
                "UPDATE wms_zone_category SET onssa_approval_ref = %s WHERE id = %s",
                number,
                category.id,
            ))
        self.env.invalidate_all()

    def test_migration_moves_each_number_to_the_right_company(self):
        self._put_back_varchar({
            self.with_location: "EF.MIG.B",
            self.without_location: "EF.MIG.MAIN",
            self.with_location_child: "",
        })
        self.assertEqual(self._column_type(), "varchar")
        script = load_script(file_path(MIGRATION), "wms_onssa_ma_pre_migrate_20_0_2_1_0")

        with self.assertLogs("wms_onssa_ma_pre_migrate_20_0_2_1_0", level="INFO") as logs:
            script.migrate(self.env.cr, "20.0.2.0.0")
        self.env.invalidate_all()

        self.assertEqual(self._column_type(), "jsonb")
        # Une seule société d'emplacement : son numéro est le sien.
        self.assertEqual(
            self.with_location.with_company(self.company_b).onssa_approval_ref, "EF.MIG.B"
        )
        self.assertFalse(self.with_location.with_company(self.company_a).onssa_approval_ref)
        # Aucun emplacement : la société principale, et le journal le dit.
        self.assertEqual(
            self.without_location.with_company(self.company_a).onssa_approval_ref,
            "EF.MIG.MAIN",
        )
        self.assertFalse(self.without_location.with_company(self.company_b).onssa_approval_ref)
        self.assertTrue(
            any("T_MIG_NONE" in line for line in logs.output),
            "Le repli sur la société principale est journalisé",
        )
        # Vide reste NULL, ni perdu ni dupliqué ailleurs.
        self.env.cr.execute(
            "SELECT id, onssa_approval_ref FROM wms_zone_category WHERE id IN %s",
            [(self.with_location.id, self.without_location.id, self.with_location_child.id)],
        )
        stored = dict(self.env.cr.fetchall())
        self.assertIsNone(stored[self.with_location_child.id])
        self.assertEqual(stored[self.with_location.id], {str(self.company_b.id): "EF.MIG.B"})
        self.assertEqual(
            stored[self.without_location.id], {str(self.company_a.id): "EF.MIG.MAIN"}
        )

        # Rejouable : la colonne est déjà jsonb, rien ne bouge.
        script.migrate(self.env.cr, "20.0.2.0.0")
        self.env.cr.execute(
            "SELECT onssa_approval_ref FROM wms_zone_category WHERE id = %s",
            [self.with_location.id],
        )
        self.assertEqual(self.env.cr.fetchone()[0], {str(self.company_b.id): "EF.MIG.B"})

    # T3 -----------------------------------------------------------------
    def test_field_stays_in_both_views(self):
        Category = self.env["wms.zone.category"]
        for xmlid, view_type in (
            ("wms_zone_constraint.view_wms_zone_category_list", "list"),
            ("wms_zone_constraint.view_wms_zone_category_form", "form"),
        ):
            arch = Category.get_view(self.env.ref(xmlid).id, view_type)["arch"]
            self.assertIn('name="onssa_approval_ref"', arch, xmlid)
