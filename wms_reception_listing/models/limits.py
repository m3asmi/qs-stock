# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Bornes de fichier partagées (INV-055) — assistant ET modèle de listing.

Les plafonds durs vivent dans ce module unique afin que l'assistant
d'import et le modèle ``wms.reception.listing`` appliquent **strictement**
les mêmes limites. Historiquement, seule l'assistant vérifiait la taille :
un appel ORM/RPC direct ``create``/``write`` de ``raw_file`` pouvait donc
persister une pièce jointe arbitrairement grosse en contournant l'INV-055.
Ce module est le point unique qui rend le garde-fou inévitable.
"""

import base64

from odoo import _
from odoo.exceptions import UserError
from odoo.tools import BinaryValue

# Plafonds durs, non configurables. Les paramètres système peuvent resserrer
# ces bornes, jamais les relâcher : la borne codée (base64) puis décodée est
# bornée par ``_MAX_FILE_BYTES`` pour qu'une configuration accidentelle ou
# malveillante ne puisse pas rendre les chemins pre-decode illimités.
_DEFAULT_MAX_BYTES = 25 * 1024 * 1024  # 25 MB
_MAX_FILE_BYTES = 25 * 1024 * 1024  # 25 MB


# Nombre maximal d'octets d'une valeur base64 encodée représentant au plus
# ``max_bytes`` d'octets décodés. Le '4 * ceil(n/3)' est le coût d'encodage
# base64 ; le '+ 4' couvre la terminaison et l'éventuel padding.
def _B64_OF(n):
    return 4 * ((n + 2) // 3)


def get_max_bytes(env):
    """Borne ``max_bytes`` : paramètre système, plafonné au plafond dur.

    ``env`` sert uniquement à lire ``ir.config_parameter`` ; on passe le
    env plutôt que ``self`` pour rester utilisable depuis un modèle comme
    depuis un transitoire sans dépendre du compteur d'instances.
    """
    # System-wide import limits must be readable by stock users.
    param = env["ir.config_parameter"].sudo().get_str(
        "wms_reception_listing.max_bytes"
    )
    try:
        configured_limit = int(param) if param else _DEFAULT_MAX_BYTES
    except (TypeError, ValueError):
        return _DEFAULT_MAX_BYTES
    return min(
        configured_limit if configured_limit > 0 else _DEFAULT_MAX_BYTES,
        _MAX_FILE_BYTES,
    )


def check_file_size(env, encoded):
    """Enforce la même borne stricte encodée/décodée que l'assistant.

    Renvoie le contenu décodé (``bytes``) une fois la vérification passée.
    Lève ``UserError`` si la valeur base64 est trop grande, invalide ou se
    décode au-delà de la borne.

    C'est la garde appelée par ``wms.reception.listing.create``/``write``
    sur ``raw_file`` — le chemin direct ORM/RPC — et par l'assistant avant
    de persister le fichier.

    Odoo 20 : un champ binaire lu sur un enregistrement vaut un
    ``BinaryValue`` (contenu brut), une valeur reçue par RPC reste une chaîne
    base64, et un dict ``{filename, content}`` porte l'une ou l'autre.
    """
    max_bytes = get_max_bytes(env)
    if isinstance(encoded, dict):
        encoded = encoded.get("content")
    if isinstance(encoded, BinaryValue):
        if encoded.size > max_bytes:
            raise UserError(_("The uploaded file exceeds the configured size limit."))
        return encoded.content
    encoded = encoded or b""
    if len(encoded) > _B64_OF(max_bytes):
        raise UserError(_("The uploaded file exceeds the configured size limit."))
    try:
        content = base64.b64decode(encoded, validate=True)
    except (TypeError, ValueError):
        raise UserError(_("The uploaded file is not valid base64 data.")) from None
    if len(content) > max_bytes:
        raise UserError(_("The uploaded file exceeds the configured size limit."))
    return content
