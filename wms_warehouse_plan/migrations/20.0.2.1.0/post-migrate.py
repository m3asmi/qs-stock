# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Passer au tiret les adresses générées avec le souligné : C1_R10 → C1-R10.

Le générateur écrit désormais C1-R10-E3-P07 et retrouve ses rayonnages par leur
nom : sans ce renommage, une nouvelle génération sur une chambre existante
doublerait rayonnages et positions. Par l'ORM, pour que le nom complet suive.
Rejouable : une adresse déjà au tiret ne correspond plus au motif.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    renamed = env["wms.location.generator"]._wms_hyphenate_legacy_addresses()
    _logger.info("wms_warehouse_plan: %s generated addresses hyphenated.", renamed)
