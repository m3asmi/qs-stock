# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import _, api, fields, models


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

    À la sortie encore, une palette de l'article autre que celles réservées sur
    le bon avertit dès le scan et nomme les palettes réservées ; le scan ne
    s'applique qu'avec un motif, gardé sur la ligne qui prend la palette avec la
    palette remplacée, l'utilisateur et la date (décision du 11 octobre 2026).
    Rien n'est bloqué au-delà : le motif donné, la sortie suit son cours.
    """

    _inherit = "wiz.stock.barcodes.read.picking"

    wms_swap_reserved_package_ids = fields.Many2many(
        comodel_name="stock.package",
        string="Reserved Pallets",
        compute="_compute_wms_swap",
    )
    wms_swap_required = fields.Boolean(
        string="Pallet Change Reason Required", compute="_compute_wms_swap"
    )
    wms_swap_reason = fields.Char(
        string="Pallet Change Reason",
        help="Why another pallet than the reserved one is taken.",
    )

    @api.depends(
        "picking_id.picking_type_id.code",
        "picking_id.picking_type_id.wms_scan_required",
        "product_id",
        "package_id",
        "picking_id.move_line_ids.package_id",
        "picking_id.move_line_ids.wms_swap_reason",
    )
    def _compute_wms_swap(self):
        for wizard in self:
            reserved = wizard._wms_swap_reserved_packages()
            wizard.wms_swap_reserved_package_ids = reserved
            wizard.wms_swap_required = bool(reserved)

    def _wms_swap_reserved_packages(self):
        """Les palettes réservées de l'article quand la palette scannée n'est
        sur aucune ligne du bon ; vide sinon, et hors sortie."""
        self.ensure_one()
        packages = self.env["stock.package"]
        # Le bon décide, jamais le code de l'écran, que le client peut écrire ;
        # sans bon, aucune ligne réservée à comparer. Le contrôle suit le scan
        # bloquant de la sortie (spécification).
        picking_type = self.picking_id.picking_type_id
        if (
            picking_type.code != "outgoing"
            or not picking_type.wms_scan_required
            or not self.package_id
            or not self.product_id
        ):
            return packages
        lines = self.picking_id.move_line_ids.filtered(
            lambda line: line.product_id == self.product_id
            and line.package_id
            and line.state not in ("done", "cancel")
        )
        if self.package_id in lines.package_id:
            return packages
        # Une palette déjà prise avec un motif n'est pas une palette réservée.
        return lines.filtered(lambda line: not line.wms_swap_reason).package_id

    def _wms_swap_replaced_package(self, reserved):
        """La palette réservée que la palette scannée remplace : une pas encore
        scannée ni déjà remplacée, du même lot si possible."""
        replaced = self.picking_id.move_line_ids.wms_swap_replaced_package_id
        lines = self.picking_id.move_line_ids.filtered(
            lambda line: line.package_id in reserved
        )
        lines = lines.filtered(lambda line: line.package_id not in replaced) or lines
        pending = lines.filtered(lambda line: not line.barcode_scanned) or lines
        same_lot = pending.filtered(lambda line: line.lot_id == self.lot_id)
        return (same_lot or pending)[:1].package_id

    def check_done_conditions(self):
        res = super().check_done_conditions()
        if not res:
            return res
        reserved = self._wms_swap_reserved_packages()
        if reserved and not (self.wms_swap_reason or "").strip():
            self._set_messagge_info(
                "more_match",
                _(
                    "Pallet %(scanned)s is not the one reserved for this article "
                    "(%(reserved)s): enter the reason for the change, then confirm.",
                    scanned=self.package_id.name,
                    reserved=", ".join(reserved.mapped("name")),
                ),
            )
            return False
        return res

    def action_clean_values(self):
        res = super().action_clean_values()
        self.wms_swap_reason = False
        return res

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
        previous_package = self.package_id
        res = super().set_info_from_quants(quants)
        if locked and self.picking_type_code == "outgoing":
            self.result_package_id = locked
        self._wms_drop_stored_destination()
        # Un motif donné pour une palette ne vaut pas pour la suivante.
        if self.package_id != previous_package:
            self.wms_swap_reason = False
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
        # Lu avant que le scan ne pose sa ligne : la palette scannée y serait.
        reserved = self._wms_swap_reserved_packages()
        replaced = reserved and self._wms_swap_replaced_package(reserved)
        reason = (self.wms_swap_reason or "").strip()
        # Une palette restée d'une confirmation précédente emporterait ces
        # cartons avec elle.
        self._wms_drop_stored_destination()
        move_lines_dic = super()._process_stock_move_line()
        lines = self.env["stock.move.line"].browse(list(move_lines_dic or ()))
        if self.picking_type_code == "outgoing" and package and lines:
            self._wms_settle_pallet_destination(package, lines.picking_id)
        # ``check_done_conditions`` n'a laissé passer la palette qu'avec un
        # motif ; ``replaced`` se lit sur le bon, pas sur le code de l'écran.
        if replaced and reason and lines:
            lines.filtered(
                lambda line: line.package_id == package
                and not line.wms_swap_reason
            )._wms_record_pallet_swap(replaced, reason)
            self.wms_swap_reason = False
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
