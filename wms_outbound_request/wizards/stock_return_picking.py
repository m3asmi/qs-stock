# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le retour natif pose ``return_id`` sous le jeton serveur du module.

``return_id`` est l'une des origines qui ouvrent la règle « une sortie naît
d'une demande » (``stock.picking._wms_has_legitimate_origin``). Posé à la
main, il vaudrait dérogation sans motif ni trace : seul l'assistant de retour
d'Odoo, qui le pose à partir du transfert réellement retourné, en a le droit.
"""

from odoo import models

from ..models.security import with_server_guard


class StockReturnPicking(models.TransientModel):
    _inherit = "stock.return.picking"

    def _create_return(self):
        return super(StockReturnPicking, with_server_guard(self))._create_return()

    def _create_exchange(self, return_picking):
        return super(StockReturnPicking, with_server_guard(self))._create_exchange(
            with_server_guard(return_picking)
        )
