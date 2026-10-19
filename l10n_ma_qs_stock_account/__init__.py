from . import models
from . import wizard


def _l10n_ma_stock_post_init(env):
    # Companies already on the `ma` chart, archived ones included (reactivating a company loads no
    # chart): CGNC stock account links in empty fields, average cost for a blank company. A company
    # that loads the chart afterwards gets the same with the chart (account.chart.template).
    companies = env["res.company"].with_context(active_test=False).search([("chart_template", "=", "ma")])
    companies._l10n_ma_stock_setup()
