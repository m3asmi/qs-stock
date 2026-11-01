# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""En français, les deux menus qui ouvrent les fiches de contrôle portent le même
nom : le catalogue ne renomme plus celui de l'Inventaire en « Contrôles de
réception », nom que gardent l'action et la liste. Une base déjà chargée en
français garde l'ancien nom en base : la migration 20.0.2.3.1 l'efface."""

import importlib.util
import json
from pathlib import Path

from odoo.tests import TransactionCase, tagged

MENU = "wms_reception_control.wms_reception_control_action_menuitem"
STALE = "Contrôles de réception"
_SCRIPT = Path(__file__).parents[1] / "migrations" / "20.0.2.3.1" / "post-migrate.py"


def _migration():
    spec = importlib.util.spec_from_file_location(
        "wms_reception_control_20_0_2_3_1_post_migrate", _SCRIPT
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate


@tagged("post_install", "-at_install")
class TestMenuFrench(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(
            ["wms_reception_control"], ["fr_FR"], overwrite=True
        )

    def _french_name(self, xmlid):
        return self.env.ref(xmlid).with_context(lang="fr_FR").name

    def test_both_menus_read_control_sheets(self):
        for xmlid in (
            MENU,
            "wms_reception_control.menu_wms_finance_reception_control",
        ):
            self.assertEqual(self._french_name(xmlid), "Fiches de contrôle", xmlid)

    def test_the_action_keeps_its_name(self):
        self.assertEqual(
            self._french_name("wms_reception_control.wms_reception_control_action"),
            STALE,
        )


@tagged("post_install", "-at_install")
class TestMenuFrenchMigration(TransactionCase):
    """A base loaded in French before the fix holds the stale name in the
    menu's stored translations; each test puts it back, as such a base has it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.migrate = staticmethod(_migration())
        cls.menu = cls.env.ref(MENU)

    def _store(self, translations):
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE ir_ui_menu SET name = name || %s::jsonb WHERE id = %s",
            [json.dumps(translations), self.menu.id],
        )
        self.env.invalidate_all()

    def _stored(self):
        self.env.flush_all()
        self.env.cr.execute("SELECT name FROM ir_ui_menu WHERE id = %s", [self.menu.id])
        return self.env.cr.fetchone()[0]

    def test_the_stale_french_name_is_cleared(self):
        self._store({"fr_FR": STALE, "fr_BE": STALE})
        self.assertEqual(self.menu.with_context(lang="fr_FR").name, STALE)
        self.migrate(self.env.cr, "20.0.2.3.0")
        self.env.invalidate_all()
        self.assertEqual(self.menu.with_context(lang="fr_FR").name, "Fiches de contrôle")
        stored = self._stored()
        self.assertEqual(stored["en_US"], "Fiches de contrôle")
        self.assertNotIn(STALE, stored.values())

    def test_a_name_set_by_hand_stays(self):
        self._store({"fr_FR": "Contrôles à l'arrivée"})
        self.migrate(self.env.cr, "20.0.2.3.0")
        self.env.invalidate_all()
        self.assertEqual(
            self.menu.with_context(lang="fr_FR").name, "Contrôles à l'arrivée"
        )
