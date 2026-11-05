# Copyright 2026 Qamar Soft
# License AGPL-3 or later (https://www.gnu.org/licenses/agpl).
import polib

from odoo.tests import TransactionCase, tagged
from odoo.tools import file_open
from odoo.tools.translate import code_translations

MODULE = "qs_lot_recall"


@tagged("post_install", "-at_install")
class TestCodeTranslations(TransactionCase):
    """Odoo 20 serves a Python message's translation only when its .po entry carries the
    odoo-python mark (odoo/tools/translate.py, CodeTranslations); the module has no .pot that
    would bring it."""

    def test_python_messages_are_served_in_french(self):
        with file_open(f"{MODULE}/i18n/fr.po") as po_file:
            entries = [
                entry for entry in polib.pofile(po_file.read())
                if entry.msgstr and not entry.obsolete and any(
                    place.startswith(f"code:addons/{MODULE}/") and place.endswith(".py")
                    for place, _line in entry.occurrences
                )
            ]
        self.assertTrue(entries)
        served = code_translations.get_python_translations(MODULE, "fr_FR")
        for entry in entries:
            with self.subTest(msgid=entry.msgid):
                self.assertEqual(served.get(entry.msgid), entry.msgstr)
