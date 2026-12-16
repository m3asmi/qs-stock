# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from . import reception_control_interface  # noqa: F401
from . import res_company  # noqa: F401
from . import ir_attachment  # noqa: F401
from . import wms_pallet  # noqa: F401
from . import wms_reception_control  # noqa: F401
from . import wms_reception_control_line  # noqa: F401
from . import wms_reception_listing  # noqa: F401
from . import res_partner  # noqa: F401
from . import res_config_settings  # noqa: F401
# Avant stock_picking : la dernière classe importée passe en tête du MRO de
# stock.picking, et les tests de wms_3pl_billing y prennent la première classe
# de ce module pour contourner son button_validate.
from . import stock_picking_label  # noqa: F401
from . import stock_picking  # noqa: F401
