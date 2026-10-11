# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models


class WizStockBarcodesReadPicking(models.TransientModel):
    """À la sortie, une palette ne part en colis que si elle part entière.

    Le scan d'une palette (``set_info_from_quants`` de ``stock_barcodes``)
    pose son colis comme source et comme destination, avant que le magasinier
    n'ait saisi le nombre de cartons pris. Sortie en partie, la palette se
    retrouvait à deux endroits — une part chez le client, le reste dans
    l'allée — et Odoo 20 refusait la validation (tâche 105, décision du
    9 octobre 2026).

    À la sortie, un colis de destination qui contient du stock n'est donc
    jamais gardé tel quel : c'est la palette que le scan vient de poser, ou une
    palette d'une confirmation précédente. Le scan n'en pose plus, et l'écran
    n'en garde aucune d'une confirmation à l'autre, même verrouillée (cadenas
    de l'écran) : des cartons pris en partie n'entrent jamais dans une autre
    palette stockée. Un colis vide, créé pour l'expédition (« Créer un colis »)
    ou choisi à la main, reste sa destination, et le cadenas le garde d'une
    confirmation à l'autre.

    À chaque confirmation, la palette devient la destination de ses lignes si
    les lignes scannées de la sortie prennent tout son contenu, tous lots et
    articles confondus ; sinon aucune de ses lignes ne la garde : les cartons
    la quittent et le reste y demeure, à son emplacement, avec son lot et son
    propriétaire. Réceptions et transferts internes ne changent pas.
    """

    _inherit = "wiz.stock.barcodes.read.picking"

    def _wms_drop_stored_destination(self):
        """Écarter un colis de destination qui contient du stock, à la sortie."""
        destination = self.result_package_id
        if (
            self.picking_type_code == "outgoing"
            and destination
            and destination.quant_ids.filtered(lambda quant: quant.quantity > 0)
        ):
            self.result_package_id = False

    def set_info_from_quants(self, quants):
        # ``stock_barcodes`` remplace la destination par la palette scannée,
        # cadenas ou non : la destination verrouillée est remise.
        locked = self.keep_result_package and self.result_package_id
        res = super().set_info_from_quants(quants)
        if locked and self.picking_type_code == "outgoing":
            self.result_package_id = locked
        self._wms_drop_stored_destination()
        return res

    def _get_candidate_line_domain(self):
        domain = super()._get_candidate_line_domain()
        if self.picking_type_code == "outgoing":
            # Odoo pose la palette en destination de la ligne réservée quand
            # la réservation la prend entière : une ligne pas encore scannée se
            # reprend quelle que soit sa destination ; une ligne scannée garde
            # le colis où le magasinier l'a mise.
            domain = [
                leaf for leaf in domain if leaf[0] != "result_package_id"
            ] + [
                "|",
                ("barcode_scanned", "=", False),
                ("result_package_id", "=", self.result_package_id.id),
            ]
        return domain

    def _process_stock_move_line(self):
        package = self.package_id
        # Une palette restée d'une confirmation précédente emporterait ces
        # cartons avec elle.
        self._wms_drop_stored_destination()
        move_lines_dic = super()._process_stock_move_line()
        if self.picking_type_code == "outgoing" and package and move_lines_dic:
            pickings = (
                self.env["stock.move.line"].browse(list(move_lines_dic)).picking_id
            )
            self._wms_settle_pallet_destination(package, pickings)
        return move_lines_dic

    def _wms_settle_pallet_destination(self, package, pickings):
        """La palette est la destination de ses lignes si, et seulement si, la
        sortie la prend entière.

        ``stock_barcodes`` en décide ligne par ligne, en comparant la ligne au
        seul lot scanné : prendre tout un lot d'une palette qui en porte deux la
        ferait partir en colis, le reste dans l'allée. Ici, les lignes scannées
        de la palette se comparent à tout son contenu, par le contrôle même
        qu'Odoo applique à la réservation (``_check_move_lines_map_quant``).
        Une ligne envoyée dans un autre colis, choisi par le magasinier, le
        garde.
        """
        lines = pickings.move_line_ids.filtered(
            lambda line: line.package_id == package
            and line.state not in ("done", "cancel")
        )
        scanned = lines.filtered("barcode_scanned")
        # Des cartons mis dans un autre colis : la palette ne part pas entière.
        repacked = scanned.filtered(
            lambda line: line.result_package_id
            and line.result_package_id != package
        )
        if scanned and not repacked and package._check_move_lines_map_quant(scanned):
            lines.filtered(
                lambda line: not line.result_package_id
            ).result_package_id = package
        else:
            lines.filtered(
                lambda line: line.result_package_id == package
            ).result_package_id = False
