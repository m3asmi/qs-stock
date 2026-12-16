# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import re

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.barcode import get_barcode_check_digit

SSCC_SEQUENCE_CODE = "qs_stock_pallet.sscc"
# An SSCC is 18 digits: extension digit, GS1 company prefix, serial reference, check digit.
SSCC_LENGTH = 18
# GS1 company prefixes run from 4 to 12 digits; the serial reference takes the rest.
GS1_PREFIX_MIN = 4
GS1_PREFIX_MAX = 12


def sscc_check_digit(body):
    """GS1 modulo 10 check digit of the 17 first digits of an SSCC.

    Odoo's helper ignores the last digit it is given (the check digit it recomputes),
    so the body goes in with a placeholder digit.
    """
    return get_barcode_check_digit(body + "0")


class ResCompany(models.Model):
    _inherit = "res.company"

    qs_gs1_company_prefix = fields.Char(
        string="GS1 Company Prefix",
        help="Company prefix allocated by GS1 (4 to 12 digits). Without it, pallets keep "
        "the native package name instead of an SSCC.",
    )
    qs_sscc_extension_digit = fields.Integer(
        string="SSCC Extension Digit",
        default=0,
        help="First digit of the SSCC (0 to 9), chosen by the company.",
    )

    @api.constrains("qs_gs1_company_prefix")
    def _check_qs_gs1_company_prefix(self):
        for company in self.filtered("qs_gs1_company_prefix"):
            prefix = company.qs_gs1_company_prefix
            # ASCII digits only: the barcode cannot encode other numerals.
            if not re.fullmatch(r"[0-9]+", prefix) or not (
                GS1_PREFIX_MIN <= len(prefix) <= GS1_PREFIX_MAX
            ):
                raise ValidationError(
                    self.env._("The GS1 company prefix must have 4 to 12 digits.")
                )

    @api.constrains("qs_sscc_extension_digit")
    def _check_qs_sscc_extension_digit(self):
        for company in self:
            if not 0 <= company.qs_sscc_extension_digit <= 9:
                raise ValidationError(
                    self.env._("The SSCC extension digit must be between 0 and 9.")
                )

    def _qs_sscc_sequence(self):
        """The company's own SSCC serial sequence, created on first use."""
        self.ensure_one()
        # sudo: an inventory user names pallets but may not read or create sequences.
        sequences = self.env["ir.sequence"].sudo()
        sequence = sequences.search(
            [("code", "=", SSCC_SEQUENCE_CODE), ("company_id", "=", self.id)], limit=1
        )
        if not sequence:
            sequence = sequences.create(
                {
                    "name": self.env._("SSCC serial - %(company)s", company=self.name),
                    "code": SSCC_SEQUENCE_CODE,
                    "company_id": self.id,
                    "padding": 0,
                    "number_increment": 1,
                }
            )
        return sequence

    def _qs_next_sscc(self):
        """Next SSCC of the company, or False when it has no GS1 company prefix."""
        self.ensure_one()
        prefix = self.qs_gs1_company_prefix
        if not prefix:
            return False
        serial_length = SSCC_LENGTH - 2 - len(prefix)
        sequence = self._qs_sscc_sequence()
        # A standard sequence draws outside the transaction: a refusal after the draw would
        # still spend the number. The check after the draw stays for two pallets named at once.
        # The record that draws (a date-range subsequence when the sequence uses them), its
        # next number reread: nextval does not invalidate the cached one. One date for the
        # check and the draw, so that both pick the same subsequence.
        sequence_date = self.env.context.get("ir_sequence_date") or fields.Date.context_today(
            self
        )
        current = sequence._get_current_sequence(sequence_date=sequence_date)
        current.invalidate_recordset(["number_next_actual"])
        if len(str(current.number_next_actual)) > serial_length:
            self._qs_raise_sscc_exhausted()
        serial = sequence.next_by_id(sequence_date=sequence_date)
        if len(serial) > serial_length:
            self._qs_raise_sscc_exhausted()
        body = "%d%s%s" % (self.qs_sscc_extension_digit, prefix, serial.zfill(serial_length))
        return body + str(sscc_check_digit(body))

    def _qs_raise_sscc_exhausted(self):
        raise UserError(
            self.env._(
                "The SSCC serial numbers of %(company)s are exhausted for the GS1 "
                "company prefix %(prefix)s.",
                company=self.name,
                prefix=self.qs_gs1_company_prefix,
            )
        )
