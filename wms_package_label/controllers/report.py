# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Let Odoo retry concurrent pallet-label downloads as whole requests."""

import json

from odoo.http import route

from psycopg2.errors import SerializationFailure
from werkzeug.exceptions import InternalServerError

from odoo.addons.web.controllers.report import ReportController


_PALLET_LABEL_PDF_URL = "/report/pdf/wms_package_label.report_package_pallet_label"


class WmsPackageLabelReportController(ReportController):
    @route()
    def report_download(self, data, context=None, token=None, readonly=True):
        try:
            return super().report_download(
                data, context=context, token=token, readonly=readonly
            )
        except InternalServerError as exc:
            if isinstance(exc.__cause__, SerializationFailure) and self._is_pallet_label_pdf(data):
                # web's report_download wraps every rendering error as a 500.
                # Expose only this report's database serialization conflict to
                # Odoo's outer request retry; all other errors keep web's flow.
                raise exc.__cause__ from exc
            raise

    @staticmethod
    def _is_pallet_label_pdf(data):
        try:
            url, report_type = json.loads(data)[:2]
        except (TypeError, ValueError):
            return False
        if (
            not isinstance(report_type, str)
            or not report_type.startswith("qweb-pdf")
            or not isinstance(url, str)
        ):
            return False
        path = url.split("?", 1)[0]
        return path == _PALLET_LABEL_PDF_URL or path.startswith(_PALLET_LABEL_PDF_URL + "/")
