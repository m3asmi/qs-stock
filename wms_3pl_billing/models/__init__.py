# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from . import wms_tariff_config
from . import wms_service_catalog
from . import wms_service_event
from . import wms_pallet
from . import wms_pallet_valuation
# docs/analysis/2026-09-07_base_stock_facturable_ecart_S5.md, option D :
# l'assiette du Stock facturable et son ancrage de sortie
# sur wms.pallet. Importé après wms_pallet_valuation : les deux étendent
# wms.pallet, l'ordre d'import fixe l'ordre du MRO.
from . import wms_billing_stock_basis
from . import contract_line
from . import contract_contract
from . import contract_coverage_rate
from . import account_move
from . import res_company
from . import res_partner
from . import wms_stock_snapshot
from . import stock_picking
