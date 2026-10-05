# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Garde-fou : le bouton caméra de scan dépend d'un montage muet (TASK-047).

TASK-047 a posé le bouton caméra sur l'écran de scan de stock_barcodes. Ce
n'est pas un widget de champ Odoo : c'est un montage OWL programmatique, posé
dans le fichier PARTAGÉ (avec les autres clients QS)
oca-qs/stock_barcodes/static/src/views/form/form_controller.esm.js, ancré sur
l'icône `.barcode-info .fa-barcode` de la vue de base
`stock_barcodes.view_stock_barcodes_read_form`. Si cette ancre disparaît, le
montage est ignoré EN SILENCE — pas d'erreur, pas de log, juste un
`if (faBarcode) { ... }` qui ne s'exécute jamais.

Un futur re-portage de stock_barcodes depuis l'amont OCA (qui écraserait ce
fichier par la version vanilla) ou une modification de la vue de base qui
renomme/déplace l'ancre ferait donc disparaître la caméra chez tous les
clients QS, sans que rien ne le signale aujourd'hui — sauf ce test.

Ce test verrouille les deux moitiés du contrat :
  (A) le fichier JS partagé importe toujours BarcodeScanner et interroge
      toujours le sélecteur `.barcode-info .fa-barcode` ;
  (B) l'arch de la vue de base contient toujours un conteneur `barcode-info`
      avec un élément `fa-barcode` en DESCENDANT — pas seulement présent
      quelque part dans le document, car c'est cette imbrication précise que
      le sélecteur CSS du contrôleur exploite.
"""
import os

from lxml import etree

from odoo.modules.module import get_module_path
from odoo.tests.common import TransactionCase


class TestCameraMountGuard(TransactionCase):
    """Garde-fou contre la disparition silencieuse de la caméra (TASK-047)."""

    def test_form_controller_still_imports_and_queries_the_anchor(self):
        """Le contrôleur JS partagé doit toujours importer BarcodeScanner et
        interroger `.barcode-info .fa-barcode` : sinon le montage est ignoré
        sans erreur et la caméra disparaît en silence à la prochaine synchro
        OCA de stock_barcodes.
        """
        module_path = get_module_path("stock_barcodes")
        self.assertTrue(
            module_path,
            "Le module stock_barcodes est introuvable sur l'addons_path : "
            "impossible de vérifier le montage de la caméra de scan.",
        )
        controller_path = os.path.join(
            module_path,
            "static",
            "src",
            "views",
            "form",
            "form_controller.esm.js",
        )
        self.assertTrue(
            os.path.isfile(controller_path),
            "form_controller.esm.js a disparu de stock_barcodes : c'est ce "
            "fichier qui monte le bouton caméra de scan (TASK-047). Sans "
            "lui, plus aucune caméra sur aucun écran de scan.",
        )
        with open(controller_path, encoding="utf-8") as controller_file:
            content = controller_file.read()

        self.assertIn(
            'import {BarcodeScanner} from "@barcodes/components/barcode_scanner";',
            content,
            "Le contrôleur de formulaire de stock_barcodes n'importe plus "
            "BarcodeScanner : un re-portage depuis l'amont OCA a "
            "probablement écrasé ce fichier par sa version vanilla. Le "
            "bouton caméra ne sera plus jamais monté, sans qu'aucune "
            "erreur ne le signale.",
        )
        self.assertIn(
            ".barcode-info .fa-barcode",
            content,
            "Le contrôleur ne cherche plus l'ancre `.barcode-info "
            ".fa-barcode` : le `if (faBarcode)` du montage programmatique "
            "échouera silencieusement (aucune erreur, aucun log) et la "
            "caméra disparaîtra de l'écran de scan chez tous les clients "
            "QS.",
        )

    def test_base_scan_view_still_nests_fa_barcode_inside_barcode_info(self):
        """L'ancre DOM doit garder son imbrication : fa-barcode doit être un
        DESCENDANT de barcode-info, pas seulement présent ailleurs dans la
        vue — c'est cette relation que le sélecteur CSS du contrôleur
        exploite pour retrouver l'icône et y accrocher la caméra.
        """
        view = self.env.ref("stock_barcodes.view_stock_barcodes_read_form")
        root = etree.fromstring(view.arch)

        containers = root.xpath(
            '//*[contains(concat(" ", normalize-space(@class), " "), '
            '" barcode-info ")]'
        )
        self.assertTrue(
            containers,
            "Le conteneur `barcode-info` a disparu de la vue de base "
            "stock_barcodes.view_stock_barcodes_read_form : l'ancre du "
            "montage de la caméra de scan n'existe plus.",
        )
        # `querySelector` parcourt le document entier et retient la première
        # correspondance : il suffit donc qu'UN des conteneurs porte l'icône.
        # N'examiner que le premier rendrait ce garde-fou faussement rouge le
        # jour où la vue gagnerait un second bandeau — et un test qui crie au
        # loup finit supprimé.
        descendants = [
            icon
            for container in containers
            for icon in container.xpath(
                './/*[contains(concat(" ", normalize-space(@class), " "), '
                '" fa-barcode ")]'
            )
        ]
        self.assertTrue(
            descendants,
            "`fa-barcode` n'est plus un DESCENDANT de `barcode-info` dans "
            "la vue de base : le sélecteur CSS `.barcode-info .fa-barcode` "
            "du contrôleur ne matchera plus rien, et le montage de la "
            "caméra sera ignoré en silence — elle disparaît de l'écran de "
            "scan sans qu'aucune erreur ne le signale.",
        )
