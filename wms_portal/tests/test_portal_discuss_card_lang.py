from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestPortalDiscussCardLang(TransactionCase):
    """La carte « Discuss » du portail vient de ``portal_discuss``, dont le
    français et l'arabe sont vides : ce module les fournit, et dépend de
    ``portal_discuss`` pour que la carte existe quand ses termes se chargent."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for code in ("ar_001", "fr_FR"):
            cls.env["res.lang"]._activate_lang(code)
        cls.env["ir.module.module"]._load_module_terms(["wms_portal"], ["ar_001", "fr_FR"])

    def test_discuss_card_is_translated(self):
        carte = self.env.ref("portal_discuss.portal_entry_discuss")
        attendus = {
            "fr_FR": ("Discussion", "Accédez à vos conversations"),
            "ar_001": ("المحادثات", "اطّلع على محادثاتك"),
        }
        for lang, (nom, description) in attendus.items():
            with self.subTest(lang=lang):
                traduite = carte.with_context(lang=lang)
                self.assertEqual(traduite.name, nom)
                self.assertEqual(traduite.description, description)

    def test_portal_discuss_loads_before_this_module(self):
        module = self.env["ir.module.module"].search([("name", "=", "wms_portal")])
        self.assertIn("portal_discuss", module.dependencies_id.mapped("name"))
