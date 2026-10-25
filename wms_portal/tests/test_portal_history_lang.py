# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""L'historique de stock du portail, PDF et XLSX, dans la langue du client.

Comme les documents de livraison suivent la langue de leur destinataire, le PDF
et le XLSX de l'historique suivent celle du contact du client portail : en
arabe, la page du PDF et la feuille du XLSX se lisent de droite à gauche, sous
des libellés arabes ; en français, les textes restent mot pour mot ceux
d'avant ; en anglais, l'anglais.

La porte de test installe une base en anglais seul : l'arabe et le français
sont activés ici, et seuls les termes de ce module chargés.
"""
import io
import re
from datetime import date

from openpyxl import load_workbook

from odoo.tests import tagged
from odoo.tests.common import HttpCase

from .test_portal_http import _wms_produit_stockable

# Ce que lit le client, colonne Propriétaire comprise : le périmètre couvre
# deux sites, donc deux propriétaires.
TITRE_PDF = {
    "ar_001": "سجل المخزون —",
    "fr_FR": "Historique du stock —",
    "en_US": "Stock History —",
}
PROPRIETAIRES_PDF = {
    "ar_001": "المالكون:",
    "fr_FR": "Propriétaires :",
    "en_US": "Owners:",
}
COLONNES_PDF = {
    "ar_001": [
        "المنتج",
        "الموقع",
        "رقم الدفعة/الرقم التسلسلي",
        "المالك",
        "الكمية",
    ],
    "fr_FR": ["Produit", "Emplacement", "Lot/série", "Propriétaire", "Qté"],
    "en_US": ["Product", "Location", "Lot/Serial", "Owner", "Qty"],
}
FEUILLE_XLSX = {
    "ar_001": "سجل المخزون",
    "fr_FR": "Historique du stock",
    "en_US": "Stock History",
}
COLONNES_XLSX = {
    "ar_001": (
        "المنتج",
        "الموقع",
        "رقم الدفعة / الرقم التسلسلي",
        "المالك",
        "الكمية",
        "المخزون بتاريخ",
    ),
    "fr_FR": (
        "Produit",
        "Emplacement",
        "Lot / série",
        "Propriétaire",
        "Qté",
        "Stock à la date du",
    ),
    "en_US": (
        "Product",
        "Location",
        "Lot / Serial",
        "Owner",
        "Qty",
        "Stock at Date",
    ),
}


@tagged("post_install", "-at_install", "wms_portal")
class TestPortalHistoryLang(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        for code in ("ar_001", "fr_FR"):
            env["res.lang"]._activate_lang(code)
        # Les termes du gabarit PDF n'entrent en base que pour les langues
        # actives à l'installation : ceux de ce module, et d'aucun autre.
        env["ir.module.module"]._load_module_terms(
            ["wms_portal"], ["ar_001", "fr_FR"]
        )

        location = env["stock.location"].search(
            [("usage", "=", "internal"), ("company_id", "=", env.company.id)],
            limit=1,
        )
        if not location:
            location = env["stock.location"].create(
                {"name": "TestLangue108", "usage": "internal"}
            )
        groupe = env["res.partner"].create({"name": "GroupeLangue108"})
        for suffixe in ("A", "B"):
            site = env["res.partner"].create(
                {"name": f"SiteLangue108{suffixe}", "parent_id": groupe.id}
            )
            produit = _wms_produit_stockable(env, f"ArticleLangue108{suffixe}")
            env["stock.quant"].sudo().create(
                {
                    "product_id": produit.id,
                    "location_id": location.id,
                    "quantity": 4.0,
                    "owner_id": site.id,
                }
            )
        cls.client_portail = env["res.users"].create(
            {
                "name": "Portail Langue 108",
                "login": "portal_langue_108",
                "email": "portal_langue_108@example.com",
                "partner_id": groupe.id,
                "group_ids": [(6, 0, [env.ref("base.group_portal").id])],
                "password": "portal_langue_108_pw",
            }
        )

    def _connecter(self, lang):
        self.client_portail.lang = lang
        self.authenticate("portal_langue_108", "portal_langue_108_pw")

    def _pdf(self):
        today = date.today().isoformat()
        resp = self.url_open(f"/my/stock/history/pdf?history_date={today}")
        self.assertEqual(resp.status_code, 200)
        # En mode test, `_render_qweb_pdf` renvoie le HTML du rapport.
        return resp.content.decode("utf-8")

    def _xlsx(self):
        today = date.today().isoformat()
        resp = self.url_open(f"/my/stock/history/xlsx?history_date={today}")
        self.assertEqual(resp.status_code, 200)
        return load_workbook(io.BytesIO(resp.content)).active

    def _verifier_pdf(self, html, lang, sens):
        self.assertRegex(html, rf'<body[^>]*\sdir="{sens}"')
        self.assertIn(TITRE_PDF[lang], html)
        self.assertIn(PROPRIETAIRES_PDF[lang], html)
        entete = re.search(r"<thead>(.*?)</thead>", html, re.S).group(1)
        colonnes = re.findall(r"<th[^>]*>([^<]*)</th>", entete)
        self.assertEqual([th.strip() for th in colonnes], COLONNES_PDF[lang])

    def _verifier_xlsx(self, feuille, lang):
        self.assertEqual(feuille.title, FEUILLE_XLSX[lang])
        self.assertEqual(
            next(feuille.iter_rows(max_row=1, values_only=True)),
            COLONNES_XLSX[lang],
        )

    def test_client_arabe_lit_de_droite_a_gauche_en_arabe(self):
        self._connecter("ar_001")
        self._verifier_pdf(self._pdf(), "ar_001", "rtl")
        feuille = self._xlsx()
        self._verifier_xlsx(feuille, "ar_001")
        self.assertTrue(
            feuille.sheet_view.rightToLeft,
            "la feuille arabe se lit de droite à gauche",
        )

    def test_client_francais_garde_les_textes_d_avant(self):
        self._connecter("fr_FR")
        self._verifier_pdf(self._pdf(), "fr_FR", "ltr")
        feuille = self._xlsx()
        self._verifier_xlsx(feuille, "fr_FR")
        self.assertFalse(feuille.sheet_view.rightToLeft)

    def test_client_anglais_lit_l_anglais(self):
        self._connecter("en_US")
        self._verifier_pdf(self._pdf(), "en_US", "ltr")
        feuille = self._xlsx()
        self._verifier_xlsx(feuille, "en_US")
        self.assertFalse(feuille.sheet_view.rightToLeft)

    def test_la_langue_du_contact_decide_pas_celle_de_la_session(self):
        """La session fige la langue du client à sa connexion.

        Ses documents suivent pourtant celle de son contact, comme les
        documents de livraison suivent leur destinataire : un client connecté
        en français, que l'entrepôt passe à l'arabe, télécharge en arabe sans
        se reconnecter.
        """
        self._connecter("fr_FR")
        self.client_portail.lang = "ar_001"
        self._verifier_pdf(self._pdf(), "ar_001", "rtl")
        feuille = self._xlsx()
        self._verifier_xlsx(feuille, "ar_001")
        self.assertTrue(feuille.sheet_view.rightToLeft)
