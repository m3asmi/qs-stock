from odoo.tests import TransactionCase, tagged
from odoo.tools.translate import code_translations


@tagged("post_install", "-at_install")
class TestReferenceWidgetLang(TransactionCase):
    """L'assistant de dérogation montre le champ référence du cœur, dont le
    français et l'arabe sont vides dans ``web`` : ce module les fournit."""

    def _web_terms(self, lang):
        messages = code_translations.get_web_translations("wms_zone_constraint", lang)
        return {m["id"]: m["string"] for m in messages["messages"]}

    def test_reference_widget_placeholders_are_translated(self):
        attendus = {
            "fr_FR": {
                "Select a model...": "Sélectionnez un modèle...",
                "Search a record...": "Rechercher un enregistrement...",
            },
            "ar_001": {
                "Select a model...": "اختر نموذجًا...",
                "Search a record...": "ابحث عن سجل...",
            },
        }
        for lang, termes in attendus.items():
            traduits = self._web_terms(lang)
            for source, traduction in termes.items():
                with self.subTest(lang=lang, source=source):
                    self.assertEqual(traduits.get(source), traduction)
