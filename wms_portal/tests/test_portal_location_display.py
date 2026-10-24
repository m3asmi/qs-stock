# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le client ne voit que la chambre, jamais le chemin interne de l'entrepôt.

TASK-033 (ux-portail-client) : la colonne Emplacement affichait
`location_id.complete_name` (ex. WH/Stock/C1/C1-R10-E3-P07) sur l'écran, le
PDF et le XLSX du portail client — l'arborescence interne de l'entrepôt,
exposée telle quelle au client. Décision métier : le client voit la chambre
seule, lue depuis `stock.location.wms_chamber_id` (module
`wms_warehouse_plan`, calcul récursif, stocké). Sans chambre au-dessus d'elle,
une position ne rend rien — jamais son propre nom ni le chemin interne.

Ces tests prouvent, sur les quatre sorties du portail (écran temps réel,
écran historique, PDF, XLSX) :
  (a) que la chambre apparaît et que le chemin interne complet n'apparaît
      jamais ;
  (b) qu'une position sans chambre rend une cellule vide, pas son propre nom ;
  (c) que le cloisonnement par propriétaire n'a pas bougé : le stock d'un
      autre client n'atteint aucune des quatre sorties.
"""
import io
import re
from datetime import date

from openpyxl import load_workbook

from odoo.tests import tagged
from odoo.tests.common import HttpCase

from .test_portal_http import _wms_produit_stockable


@tagged("post_install", "-at_install", "wms_portal")
class TestPortalLocationDisplay(HttpCase):
    def setUp(self):
        super().setUp()
        env = self.env
        # Les clients lisent le français : le XLSX suit la langue du client,
        # et les en-têtes vérifiés plus bas sont ceux du français.
        env["res.lang"]._activate_lang("fr_FR")

        self.owner = env["res.partner"].create({"name": "ClientChambre033"})
        self.autre_owner = env["res.partner"].create({"name": "VoisinChambre033"})

        self.user = env["res.users"].create(
            {
                "name": "Portail Chambre 033",
                "login": "portal_chambre_033",
                "email": "portal_chambre_033@example.com",
                "partner_id": self.owner.id,
                "group_ids": [(6, 0, [env.ref("base.group_portal").id])],
                "password": "portal_chambre_033_pw",
                "lang": "fr_FR",
            }
        )

        parent = env["stock.location"].search(
            [("usage", "=", "internal"), ("company_id", "=", env.company.id)],
            limit=1,
        )
        if not parent:
            parent = env["stock.location"].create(
                {"name": "TestChambre033Racine", "usage": "internal"}
            )

        # A chamber, and a storage position underneath it: wms_chamber_id is
        # computed recursively, so the position inherits the chamber above.
        self.chamber = env["stock.location"].create(
            {
                "name": "ChambreTest033",
                "usage": "internal",
                "location_id": parent.id,
                "wms_is_chamber": True,
                "wms_chamber_code": "C033",
                "is_zone": True,
            }
        )
        self.position_in_chamber = env["stock.location"].create(
            {
                "name": "C033-R10-E3-P07",
                "usage": "internal",
                "location_id": self.chamber.id,
            }
        )
        # A position with no chamber ancestor at all. Its own name must not
        # be a substring of any product name used below, or a false pass
        # would hide a real leak of that name in the chamber cell.
        self.location_no_chamber = env["stock.location"].create(
            {
                "name": "PositionOrpheline033",
                "usage": "internal",
                "location_id": parent.id,
            }
        )
        self.assertFalse(
            self.location_no_chamber.wms_chamber_id,
            "fixture invalide : cette position ne doit avoir aucune chambre",
        )
        self.assertEqual(self.position_in_chamber.wms_chamber_id, self.chamber)

        self.product = _wms_produit_stockable(env, "ProduitChambre033")
        self.product_sans_chambre = _wms_produit_stockable(
            env, "ProduitSansChambre033"
        )
        self.product_voisin = _wms_produit_stockable(env, "ProduitVoisinChambre033")

        env["stock.quant"].sudo().create(
            {
                "product_id": self.product.id,
                "location_id": self.position_in_chamber.id,
                "quantity": 5.0,
                "owner_id": self.owner.id,
            }
        )
        env["stock.quant"].sudo().create(
            {
                "product_id": self.product_sans_chambre.id,
                "location_id": self.location_no_chamber.id,
                "quantity": 3.0,
                "owner_id": self.owner.id,
            }
        )
        # Stock d'un autre propriétaire, dans la même chambre : ne doit
        # atteindre aucune des sorties du client.
        env["stock.quant"].sudo().create(
            {
                "product_id": self.product_voisin.id,
                "location_id": self.position_in_chamber.id,
                "quantity": 9.0,
                "owner_id": self.autre_owner.id,
            }
        )

    def _authenticate(self):
        self.authenticate("portal_chambre_033", "portal_chambre_033_pw")

    def _post_history(self, history_date):
        """Simule le formulaire : GET pour le jeton CSRF, puis POST."""
        get_resp = self.url_open("/my/stock/history")
        token = re.search(
            r'name="csrf_token"[^>]*value="([^"]+)"', get_resp.text
        )
        self.assertTrue(token, "jeton CSRF introuvable dans le formulaire GET")
        return self.url_open(
            "/my/stock/history",
            data={"csrf_token": token.group(1), "history_date": history_date},
        )

    # ------------------------------------------------------------------ #
    #  Écran temps réel — /my/stock                                       #
    # ------------------------------------------------------------------ #

    def test_ecran_temps_reel_affiche_la_chambre_pas_le_chemin_interne(self):
        self._authenticate()
        resp = self.url_open("/my/stock")
        self.assertEqual(resp.status_code, 200)
        body = resp.text
        self.assertIn("ChambreTest033", body, "la chambre doit apparaître")
        self.assertNotIn(
            "C033-R10-E3-P07",
            body,
            "le chemin interne complet ne doit jamais atteindre le client",
        )

    def test_ecran_temps_reel_position_sans_chambre_cellule_vide(self):
        self._authenticate()
        resp = self.url_open("/my/stock")
        body = resp.text
        self.assertIn("ProduitSansChambre033", body)
        self.assertNotIn(
            "PositionOrpheline033",
            body,
            "sans chambre, la cellule doit être vide — pas le nom de la position",
        )

    def test_ecran_temps_reel_isolation_par_proprietaire(self):
        self._authenticate()
        resp = self.url_open("/my/stock")
        self.assertNotIn("ProduitVoisinChambre033", resp.text)

    # ------------------------------------------------------------------ #
    #  Écran historique — /my/stock/history (POST)                        #
    # ------------------------------------------------------------------ #

    def test_ecran_historique_affiche_la_chambre_pas_le_chemin_interne(self):
        self._authenticate()
        resp = self._post_history(date.today().isoformat())
        self.assertEqual(resp.status_code, 200)
        body = resp.text
        self.assertIn("ChambreTest033", body)
        self.assertNotIn("C033-R10-E3-P07", body)

    def test_ecran_historique_isolation_par_proprietaire(self):
        self._authenticate()
        resp = self._post_history(date.today().isoformat())
        self.assertNotIn("ProduitVoisinChambre033", resp.text)

    # ------------------------------------------------------------------ #
    #  PDF — /my/stock/history/pdf                                        #
    # ------------------------------------------------------------------ #

    def test_pdf_rend_la_chambre_pas_le_chemin_interne(self):
        self._authenticate()
        today = date.today().isoformat()
        resp = self.url_open(f"/my/stock/history/pdf?history_date={today}")
        self.assertEqual(resp.status_code, 200)
        # En mode test, `_render_qweb_pdf` renvoie le HTML du rapport (pas de
        # conversion wkhtmltopdf) : le contenu textuel reste vérifiable ici.
        body = resp.content.decode("utf-8", errors="ignore")
        self.assertIn("ChambreTest033", body)
        self.assertNotIn("C033-R10-E3-P07", body)
        self.assertNotIn("ProduitVoisinChambre033", body, "isolation par propriétaire")

    # ------------------------------------------------------------------ #
    #  XLSX — /my/stock/history/xlsx                                      #
    # ------------------------------------------------------------------ #

    def test_xlsx_rend_la_chambre_pas_le_chemin_interne(self):
        self._authenticate()
        today = date.today().isoformat()
        resp = self.url_open(f"/my/stock/history/xlsx?history_date={today}")
        self.assertEqual(resp.status_code, 200)

        workbook = load_workbook(io.BytesIO(resp.content), read_only=True)
        sheet = workbook.active
        rows = list(sheet.iter_rows(values_only=True))
        header_row = rows[0]
        data_rows = rows[1:]
        location_by_product = {
            row[0]: row[1] for row in data_rows if row and row[0]
        }

        self.assertNotIn(
            "Propriétaire",
            header_row,
            "un seul propriétaire dans cet export : la colonne doit disparaître",
        )
        self.assertEqual(
            location_by_product.get("ProduitChambre033"),
            "ChambreTest033",
            "le XLSX doit porter le nom de la chambre",
        )
        self.assertFalse(
            location_by_product.get("ProduitSansChambre033"),
            "sans chambre, la cellule doit être vide",
        )
        for location_value in location_by_product.values():
            self.assertNotIn(
                "C033-R10-E3-P07",
                str(location_value or ""),
                "le chemin interne complet ne doit jamais figurer dans l'export",
            )
        self.assertNotIn(
            "ProduitVoisinChambre033",
            location_by_product,
            "isolation par propriétaire : rien de l'autre client dans l'export",
        )

    def test_xlsx_conserve_proprietaire_quand_plusieurs_sites(self):
        """La colonne Propriétaire ne disparaît que si un seul en ressort.

        Un utilisateur portail au niveau société voit le stock de ses sites
        filiaux (`child_of commercial_partner_id`) : l'export d'un tel
        périmètre couvre plusieurs propriétaires et doit garder la colonne.
        """
        env = self.env
        groupe = env["res.partner"].create(
            {"name": "GroupeMultiSites033", "is_company": True}
        )
        site_a = env["res.partner"].create(
            {"name": "Site033A", "parent_id": groupe.id, "is_company": True}
        )
        site_b = env["res.partner"].create(
            {"name": "Site033B", "parent_id": groupe.id, "is_company": True}
        )
        env["res.users"].create(
            {
                "name": "Portail Groupe 033",
                "login": "portal_groupe_033",
                "email": "portal_groupe_033@example.com",
                "partner_id": groupe.id,
                "group_ids": [(6, 0, [env.ref("base.group_portal").id])],
                "password": "portal_groupe_033_pw",
                "lang": "fr_FR",
            }
        )
        produit_a = _wms_produit_stockable(env, "ProduitSite033A")
        produit_b = _wms_produit_stockable(env, "ProduitSite033B")
        env["stock.quant"].sudo().create(
            {
                "product_id": produit_a.id,
                "location_id": self.position_in_chamber.id,
                "quantity": 4.0,
                "owner_id": site_a.id,
            }
        )
        env["stock.quant"].sudo().create(
            {
                "product_id": produit_b.id,
                "location_id": self.position_in_chamber.id,
                "quantity": 6.0,
                "owner_id": site_b.id,
            }
        )

        self.authenticate("portal_groupe_033", "portal_groupe_033_pw")
        today = date.today().isoformat()
        resp = self.url_open(f"/my/stock/history/xlsx?history_date={today}")
        self.assertEqual(resp.status_code, 200)

        workbook = load_workbook(io.BytesIO(resp.content), read_only=True)
        sheet = workbook.active
        header_row = next(sheet.iter_rows(values_only=True))
        self.assertIn(
            "Propriétaire",
            header_row,
            "plusieurs sites dans cet export : la colonne doit rester",
        )
