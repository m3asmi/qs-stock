from odoo import models


class AccountChartTemplate(models.AbstractModel):
    _inherit = "account.chart.template"

    def _post_load_data(self, template_code, company, template_data):
        # No @template data here: installing a module that has some reloads the chart of every
        # company with force_update (account/models/ir_module.py:72-87, decision D3). The links go
        # in empty fields only, after the chart is loaded; companies that had it before the
        # module get them from the post_init_hook.
        res = super()._post_load_data(template_code, company, template_data)
        if template_code == "ma":
            (company or self.env.company)._l10n_ma_stock_setup()
        return res
