# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Les sons que l'écran de scan reçoit.

``stock_barcodes`` les envoie par le bus (``play_sounds`` :
``stock_barcodes_sound``, ``ok`` ou ``ko``) ; le client web joue la cloche ou
le son d'erreur à leur réception (``views.esm.js``). Rien d'autre ne sonne.
"""

from contextlib import contextmanager
from unittest.mock import patch


@contextmanager
def record_sounds(env):
    """Les sons envoyés pendant le bloc, dans l'ordre : ``["ok"]``, ``["ko"]``…"""
    sounds = []
    bus_class = type(env["bus.bus"])
    send = bus_class._sendone

    def recording(bus, target, notification_type, message):
        if notification_type == "stock_barcodes_sound":
            sounds.append(message["sound"])
        return send(bus, target, notification_type, message)

    with patch.object(bus_class, "_sendone", recording):
        yield sounds
