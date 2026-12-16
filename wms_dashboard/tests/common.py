# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Shared test fixture helpers.

wms_onssa_ma is not a declared dependency of wms_dashboard, but the test
harness (the repository test gate in scripts/) installs the whole wms_* suite whenever
it cannot compute a narrower diff against 19.0 (uncommitted work), so it is
present in practice. wms_onssa_ma makes the ONSSA category mandatory on every
storable product and gives ``wms.zone.category`` a mandatory ``code`` —
these helpers guard for both, the same pattern already used by
wms_pallet/tests/test_wms_pallet.py and
wms_forfait_overrun/tests/test_occupancy_record.py, so fixtures stay valid
whether or not wms_onssa_ma ends up installed.
"""


def wms_category_vals(env, name, code):
    vals = {"name": name}
    if "code" in env["wms.zone.category"]._fields:
        vals["code"] = code
    return vals


def wms_product_category_vals(env, category):
    if "wms_zone_category_id" in env["product.template"]._fields:
        return {"wms_zone_category_id": category.id}
    return {}
