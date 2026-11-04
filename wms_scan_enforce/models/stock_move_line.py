# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .stock_picking import with_first_scan_guard

_SCANNED_STATES = ("done", "done_forced")

# Le changement de palette d'une ligne est posé par l'écran de scan seul :
# capacité privée, non sérialisable, comme celle du premier scan.
_PALLET_SWAP_GUARD = object()
_PALLET_SWAP_GUARD_KEY = "_wms_scan_enforce_pallet_swap_guard"
_PALLET_SWAP_FIELDS = frozenset(
    (
        "wms_swap_reason",
        "wms_swap_replaced_package_id",
        "wms_swap_user_id",
        "wms_swap_datetime",
    )
)


def _check_pallet_swap_guard(records, vals):
    if (
        _PALLET_SWAP_FIELDS.intersection(vals)
        and records.env.context.get(_PALLET_SWAP_GUARD_KEY) is not _PALLET_SWAP_GUARD
    ):
        raise AccessError(
            records.env._("The pallet change of a move line is recorded by the scan.")
        )


# La palette et l'emplacement lus au rangement sont posés par l'écran de scan
# seul, sous la même sorte de capacité privée.
_PUTAWAY_SCAN_GUARD = object()
_PUTAWAY_SCAN_GUARD_KEY = "_wms_scan_enforce_putaway_scan_guard"
_PUTAWAY_SCAN_FIELDS = frozenset(("wms_scan_package_id", "wms_scan_location_dest_id"))


def _check_putaway_scan_guard(records, vals):
    if (
        _PUTAWAY_SCAN_FIELDS.intersection(vals)
        and records.env.context.get(_PUTAWAY_SCAN_GUARD_KEY)
        is not _PUTAWAY_SCAN_GUARD
    ):
        raise AccessError(
            records.env._("The scanned pallet and location are recorded by the scan.")
        )


# La marque « scannée » d'une ligne n'est posée que par l'écran de scan : la
# règle « une palette ne sort que scannée » la lit (``_wms_scan_pending``). Le
# code en sudo (installation, tâches planifiées) la pose comme avant.
def _check_marked_homes(homes):
    """Une marque ne vaut que sur le bon où elle a été posée (relecture 12,
    décision du lead du 04/11/2026). Une ligne marquée qui finit sur une
    sortie armée y reste sur son bon d'avant, sur un mouvement du même article
    et du même bon qu'elle : la fusion, le rattachement d'une ligne créée et
    le reliquat d'Odoo, qui déplace d'abord ses mouvements, le sont. Tout
    autre déplacement est refusé hors sudo."""
    for line, home in homes.items():
        move = line.move_id
        picking = move.picking_id or line.picking_id
        if not wms_scan_armed(picking):
            continue
        if (
            move
            and line.picking_id == picking == home
            and move.product_id == line.product_id
        ):
            continue
        raise AccessError(
            line.env._("A scanned move line stays on the transfer it was scanned on.")
        )


_SCAN_MARK_GUARD = object()
_SCAN_MARK_GUARD_KEY = "_wms_scan_enforce_scan_mark_guard"


def with_scan_mark_guard(records):
    return records.with_context(**{_SCAN_MARK_GUARD_KEY: _SCAN_MARK_GUARD})


def _scan_mark_allowed(records):
    return (
        records.env.su
        or records.env.context.get(_SCAN_MARK_GUARD_KEY) is _SCAN_MARK_GUARD
    )


def _scan_mark_error(records):
    return AccessError(
        records.env._("A move line is marked scanned by the scan screen only.")
    )


def _sets_scan_mark(vals):
    return bool(vals.get("barcode_scanned")) or (
        vals.get("barcode_scan_state") == "done_forced"
    )


def _may_create_scan_mark(records, vals_list):
    """Une ligne créée porte la marque si ses valeurs la posent, ou une valeur
    par défaut du contexte que ses valeurs ne remplacent pas."""
    context = records.env.context
    defaults = {
        fname: context[f"default_{fname}"]
        for fname in ("barcode_scanned", "barcode_scan_state")
        if f"default_{fname}" in context
    }
    return any(_sets_scan_mark({**defaults, **vals}) for vals in vals_list)


def _is_scan(vals):
    return bool(vals.get("barcode_scanned")) or (
        vals.get("barcode_scan_state") in _SCANNED_STATES
    )


# Finir sans scan, sur une sortie armée, revient au responsable du stock, noté
# au bon (décision du lead du 04/11/2026). La règle tient là où tout chemin de
# l'écran aboutit : la marque « done_forced » d'une ligne, la suppression d'une
# ligne réservée par l'écran, la clôture de la demande d'un mouvement
# (``stock_move``), quel que soit le bouton qui y mène.


def wms_scan_armed(picking):
    """Le bon sort sous le scan bloquant : sortie d'un type armé dans une
    société 3PL."""
    return (
        picking.picking_type_code == "outgoing"
        and picking.picking_type_id._wms_scan_enforced()
    )


def unscanned_line(line):
    """Une ligne ni scannée, ni « terminée » par un responsable."""
    return not line.barcode_scanned and line.barcode_scan_state != "done_forced"


def line_note_values(line):
    return {
        "product": line.product_id.display_name,
        "lot": line.lot_id.name or "-",
        "package": line.package_id.name or "-",
        "qty": line.qty_picked,
        "uom": line.uom_id.name,
    }


def check_forced(env, trace):
    """Refuser à qui n'est pas responsable du stock ce que ``trace`` finit
    sans scan."""
    if trace and not env.su and not env.user.has_group("stock.group_stock_manager"):
        raise UserError(
            env._("Scan the pallet: only a stock manager finishes a line without a scan.")
        )


def post_forced_notes(env, trace):
    """La note au bon de chaque ligne finie sans scan : qui, quelle ligne."""
    for picking, values in trace:
        picking.message_post(
            body=env._(
                "Line finished without a scan by %(user)s: %(product)s, lot "
                "%(lot)s, pallet %(package)s, %(qty)s %(uom)s.",
                user=env.user.name,
                **values,
            ),
            subtype_xmlid="mail.mt_note",
        )


def _forced_trace(lines):
    """(bon, valeurs de la note) des lignes non scannées d'une sortie armée ;
    rien en sudo."""
    if lines.env.su:
        return []
    return [
        (line.picking_id, line_note_values(line))
        for line in lines
        if unscanned_line(line) and wms_scan_armed(line.picking_id)
    ]


class StockMoveLine(models.Model):
    """Deux règles de scan sur la ligne de mouvement.

    Une ligne de sortie partie sans sa palette ne la prend pas après coup.
    Après le déplacement des quants, Odoo 20 repasse son contrôle de colis
    entier (fin de ``stock.move.line._action_done``, puis
    ``stock.picking._check_entire_pack``) : une ligne qui a pris autant de
    cartons qu'il en reste dans la palette y est marquée « colis entier », la
    palette en destination, alors que ses cartons sont partis sans elle. La
    palette entamée, restée dans l'allée, aurait alors cette sortie pour
    dernier mouvement (type de flux de son étiquette, ``wms_package_label``),
    et ``wms_pallet`` perdrait le lot pris (tâche 105). La marque est retirée
    avant que la sortie ne soit close, donc avant que ``wms_pallet`` ne lise
    ses lignes.

    Le premier scan d'un bon est noté sur le bon au moment du scan. La ligne
    scannée peut ensuite être supprimée (déréservation, correction) : la trace
    reste sur le bon, et la modification urgente de sa demande reste refusée
    (décision du 9 octobre 2026).

    Une palette prise à la place de la palette réservée garde sur sa ligne le
    motif donné au scan, la palette remplacée, l'utilisateur et la date
    (décision du 11 octobre 2026). Ces champs ne s'écrivent que par le scan.
    """

    _inherit = "stock.move.line"

    wms_swap_reason = fields.Char(
        string="Pallet Change Reason", readonly=True, copy=False
    )
    wms_swap_replaced_package_id = fields.Many2one(
        comodel_name="stock.package",
        string="Replaced Pallet",
        readonly=True,
        copy=False,
    )
    wms_swap_user_id = fields.Many2one(
        comodel_name="res.users",
        string="Pallet Changed By",
        readonly=True,
        copy=False,
    )
    wms_swap_datetime = fields.Datetime(
        string="Pallet Changed On", readonly=True, copy=False
    )
    # Au rangement : la palette et l'emplacement lus par l'écran de scan. La
    # validation exige qu'ils soient encore ceux de la ligne.
    wms_scan_package_id = fields.Many2one(
        comodel_name="stock.package",
        string="Scanned Pallet",
        readonly=True,
        copy=False,
    )
    wms_scan_location_dest_id = fields.Many2one(
        comodel_name="stock.location",
        string="Scanned Destination",
        readonly=True,
        copy=False,
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            _check_pallet_swap_guard(self, vals)
            _check_putaway_scan_guard(self, vals)
        # Un scan ne se pose que par un utilisateur du stock : la règle
        # générale des lignes de mouvement (``wms_security``) le garantit, et
        # refuse d'abord un utilisateur sans rôle de stock.
        if _may_create_scan_mark(self, vals_list) and not _scan_mark_allowed(self):
            # Le point de sauvegarde défait la création refusée, même pour un
            # appelant qui intercepterait l'erreur.
            with self.env.cr.savepoint():
                super().create(vals_list)
                raise _scan_mark_error(self)
        lines = super().create(vals_list)
        marked = lines.filtered(
            lambda line: line.barcode_scanned
            or line.barcode_scan_state == "done_forced"
        )
        marked._wms_note_first_scan()
        return lines

    def write(self, vals):
        homes = self._wms_marked_homes(vals)
        if not homes:
            return self._wms_write(vals)
        # Refusée, la ligne reste où elle était, même pour un appelant qui
        # intercepterait l'erreur.
        with self.env.cr.savepoint():
            result = self._wms_write(vals)
            _check_marked_homes(homes)
        return result

    def _wms_marked_homes(self, vals):
        """{ligne marquée : son bon} avant une écriture qui la déplace, hors
        sudo. Le bon d'une ligne est celui de son mouvement, sinon le sien."""
        if self.env.su or not {"move_id", "picking_id"} & vals.keys():
            return {}
        return {
            line: line.move_id.picking_id or line.picking_id
            for line in self
            if line.barcode_scanned or line.barcode_scan_state == "done_forced"
        }

    def _wms_write(self, vals):
        _check_pallet_swap_guard(self, vals)
        _check_putaway_scan_guard(self, vals)
        if _sets_scan_mark(vals) and not _scan_mark_allowed(self):
            # Après la règle générale des lignes (``wms_security``), qui refuse
            # d'abord un utilisateur sans rôle de stock ; le point de
            # sauvegarde défait l'écriture refusée, même pour un appelant qui
            # intercepterait l'erreur.
            with self.env.cr.savepoint():
                super().write(vals)
                raise _scan_mark_error(self)
        trace = []
        if vals.get("barcode_scan_state") == "done_forced" and not vals.get(
            "barcode_scanned"
        ):
            # « terminée » de la carte, « Forcer » de l'écran.
            trace = _forced_trace(self)
            check_forced(self.env, trace)
        result = super().write(vals)
        post_forced_notes(self.env, trace)
        if _is_scan(vals):
            self._wms_note_first_scan()
        return result

    def unlink(self):
        # L'écran supprime les lignes d'un mouvement « en attente » (carte,
        # opérations détaillées) : une ligne réservée ou prélevée, non scannée,
        # d'une sortie armée suit la règle de « terminée ». Hors de l'écran,
        # annuler une réservation reste un geste natif.
        trace = []
        if self.env.context.get(_SCAN_MARK_GUARD_KEY) is _SCAN_MARK_GUARD:
            trace = _forced_trace(
                self.filtered(lambda line: line.quantity or line.qty_picked)
            )
            check_forced(self.env, trace)
        result = super().unlink()
        post_forced_notes(self.env, trace)
        return result

    def action_barcode_detailed_operation_unlink(self):
        # Le bouton des opérations détaillées de l'écran.
        return super(
            StockMoveLine, with_scan_mark_guard(self)
        ).action_barcode_detailed_operation_unlink()

    def _wms_note_first_scan(self):
        pickings = self.picking_id.filtered(
            lambda picking: not picking.wms_first_scan_datetime
        )
        # ``sudo`` : le scanneur n'a pas forcément l'écriture du bon ; la date
        # est posée par ce seul chemin, sous sa garde. ``skip_validation_check``
        # : un bon en cours de validation (base_tier_validation) refuse toute
        # écriture d'un champ non autorisé ; cette trace ne doit jamais faire
        # échouer le scan.
        with_first_scan_guard(pickings.sudo()).with_context(
            skip_validation_check=True
        ).write({"wms_first_scan_datetime": fields.Datetime.now()})

    def _wms_record_pallet_swap(self, replaced, reason):
        """Noter sur ces lignes la palette prise à la place de ``replaced``."""
        self.with_context(**{_PALLET_SWAP_GUARD_KEY: _PALLET_SWAP_GUARD}).write(
            {
                "wms_swap_reason": reason,
                "wms_swap_replaced_package_id": replaced.id,
                "wms_swap_user_id": self.env.user.id,
                "wms_swap_datetime": fields.Datetime.now(),
            }
        )

    def _wms_putaway_pallet(self):
        """La palette que la ligne range : à la réception, son colis de
        destination, qui n'a pas encore de stock ; au rangement interne, la
        palette qu'elle prend."""
        self.ensure_one()
        if self.picking_id.picking_type_id.code == "incoming":
            return self.result_package_id
        return self.package_id

    def _wms_scan_pending(self):
        """La ligne reste à scanner : elle prend des cartons, sans scan ni
        marque « terminée » posée depuis l'écran.

        L'état de scan d'OCA 18.0 (``barcode_scan_state``) passe « fait » dès
        que la quantité prélevée couvre la réservation : une ligne cochée
        « prélevée » depuis le bureau le serait sans scan. La règle « une
        palette ne sort que scannée » lit donc ``barcode_scanned``, que seul
        l'écran pose (décision du lead du 01/11/2026).

        La marque « terminée » (``done_forced``) compte comme un scan : sur une
        sortie armée, elle ne se pose sur une ligne non scannée que pour un
        responsable du stock, validation forcée notée au bon (``write``,
        décision du lead du 04/11/2026, qui revient sur celle du 01/11).

        La quantité jugée est celle que la ligne fera sortir
        (``_wms_loaded_qty``) : une ligne sans réservation dont la prise est
        posée au bureau sort elle aussi, ``stock_move_line_qty_picked``
        recopiant la prise dans la quantité à la validation."""
        self.ensure_one()
        return (
            self.uom_id.compare(self._wms_loaded_qty(), 0) > 0
            and not self.barcode_scanned
            and self.barcode_scan_state != "done_forced"
        )

    def _wms_loaded_qty(self):
        """La quantité que la ligne fait sortir, dans son unité : la prise
        comptée (``qty_picked``) d'une ligne prélevée, la réservation d'une
        ligne que personne n'a prélevée, comme la validation d'Odoo."""
        self.ensure_one()
        return self.qty_picked if self.picked else self.quantity

    def _wms_record_putaway_scan(self, package, location):
        """Noter sur ces lignes la palette et l'emplacement lus au rangement."""
        self.with_context(**{_PUTAWAY_SCAN_GUARD_KEY: _PUTAWAY_SCAN_GUARD}).write(
            {
                "wms_scan_package_id": package.id,
                "wms_scan_location_dest_id": location.id,
            }
        )

    def _action_done(self):
        loose = self.filtered(
            lambda line: line.picking_code == "outgoing"
            and line.company_id.wms_3pl
            and line.package_id
            and not line.result_package_id
        )
        res = super()._action_done()
        remarked = loose.exists().filtered(
            lambda line: line.result_package_id == line.package_id
        )
        if remarked:
            remarked.write({"result_package_id": False, "is_entire_pack": False})
        return res
