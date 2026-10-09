# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import fields, models


class WizStockBarcodesRead(models.AbstractModel):
    """Photo de l'article sur l'écran de scan.

    L'affichage de la photo produit sur le terminal est obligatoire, à la
    réception comme à l'expédition : c'est la mesure corrective opposée au
    risque nommé en cadrage — confondre deux
    articles au même emballage et à la référence différente. La photo existait
    déjà sur la fiche article et sur le bon de livraison ; elle manquait au
    seul endroit où l'erreur se commet, l'écran de scan.

    Le champ est posé sur le socle abstrait du scan plutôt que sur un assistant
    précis : les écrans de réception, d'expédition et de transfert interne
    partagent tous ce socle, et une photo qui n'apparaîtrait qu'à l'entrée
    laisserait l'erreur passer à la sortie.

    `stock_barcodes` appartient au dépôt OCA partagé par les autres clients QS :
    la photo est donc greffée ici, sans modifier le module partagé.
    """

    _inherit = "wiz.stock.barcodes.read"

    wms_product_image = fields.Image(
        string="Product Photo",
        related="product_id.image_128",
        readonly=True,
        help="Photo de l'article scanné, affichée pour lever toute confusion "
        "entre deux références au même emballage.",
    )

    def _clean_barcode_scanned(self, barcode):
        """Le code QR de l'étiquette palette se lit comme son code-barres.

        Sa première ligne est la référence de la palette, ce que porte le
        code-barres ; les suivantes, ses détails (décision du 8 octobre 2026).
        Lu d'un bloc, par la caméra, le code QR donne sa première ligne. Un
        lecteur réglé en clavier envoie chaque saut de ligne comme une
        validation : chaque ligne arrive seule, et une ligne de détail ne donne
        rien. Le format est celui de ``wms_package_label``.
        """
        return self.env["stock.package"]._wms_label_qr_reference(
            super()._clean_barcode_scanned(barcode)
        )

    def dummy_on_barcode_scanned(self):
        # Une ligne de détail lue seule ne laisse rien à lire : la traiter
        # chercherait chaque option sur une valeur vide, et signalerait un code
        # introuvable juste après la palette que la première ligne a trouvée.
        if not self.barcode:
            return False
        return super().dummy_on_barcode_scanned()
