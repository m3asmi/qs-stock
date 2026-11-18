# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La modification urgente d'une demande de sortie déjà transformée en bon.

Décisions de l'exploitant du 9 octobre 2026. Une demande gelée (son bon de
sortie existe) peut encore changer quand le client rappelle : la modification
est un objet à elle, avec son motif obligatoire, son demandeur, les anciennes
et les nouvelles valeurs de l'en-tête et des lignes, puis la décision d'un
approbateur du groupe dédié, qui n'est jamais le demandeur. Forme reprise de
l'acceptation des écarts de chargement (``wms_scan_enforce``) : motif,
identité, horodatage, rien de modifiable après la décision.

L'approbation, en une transaction : le bon est annulé, la demande reçoit les
nouvelles valeurs par la garde serveur existante, revient en brouillon et
régénère son bon. Un échec annule toute l'approbation ; la modification reste
demandée. Le propriétaire et la société ne changent jamais : un autre client
est une autre demande.
"""

import logging

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import SQL

from .security import has_server_guard, with_server_guard, without_defaults

_logger = logging.getLogger(__name__)

LINE_ENTRY_GROUP = "wms_outbound_request.group_outbound_line_entry"
APPROVE_GROUP = "wms_outbound_request.group_outbound_urgent_change_approve"

# Les champs d'en-tête qu'une modification peut changer. Ni ``owner_id`` ni
# ``company_id`` : un autre client est une autre demande.
HEADER_FIELDS = (
    "partner_id",
    "requested_date",
    "wms_picking_strategy",
    "strategy_pallet_id",
)

# Posés par le serveur seul : la décision, son auteur, et les anciennes
# valeurs, qui sont la trace de ce que la demande disait.
_SERVER_FIELDS = {
    "state",
    "requester_id",
    "request_datetime",
    "approver_id",
    "decision_datetime",
    "picking_id",
    "cancelled_picking_id",
    "generated_picking_id",
    "owner_id",
    "company_id",
} | {"old_%s" % name for name in HEADER_FIELDS}


def _raw(value):
    return value.id if isinstance(value, models.BaseModel) else value


class WmsOutboundChange(models.Model):
    _name = "wms.outbound.change"
    _description = "Outbound Request Urgent Change"
    _inherit = ["mail.thread"]
    _order = "id desc"
    _check_company_auto = True
    # L'approbateur n'a que la lecture de la modification ; il commente
    # pourtant sa décision dans le fil.
    _mail_post_access = "read"

    request_id = fields.Many2one(
        comodel_name="wms.outbound.request",
        string="Outbound Request",
        required=True,
        index=True,
        ondelete="restrict",
        domain="[('state', '=', 'done')]",
    )
    owner_id = fields.Many2one(
        related="request_id.owner_id", store=True, readonly=True, index=True
    )
    company_id = fields.Many2one(
        related="request_id.company_id", store=True, readonly=True, index=True
    )
    reason = fields.Text(
        string="Reason",
        required=True,
        help="Required: why the client's request changes after its delivery "
        "was generated.",
    )
    state = fields.Selection(
        selection=[
            ("requested", "Requested"),
            ("approved", "Approved"),
            ("refused", "Refused"),
            ("applied", "Applied"),
        ],
        default="requested",
        required=True,
        readonly=True,
        index=True,
        tracking=True,
    )
    requester_id = fields.Many2one(
        comodel_name="res.users", string="Requested By", readonly=True
    )
    request_datetime = fields.Datetime(string="Requested On", readonly=True)
    approver_id = fields.Many2one(
        comodel_name="res.users", string="Decided By", readonly=True, copy=False
    )
    decision_datetime = fields.Datetime(string="Decided On", readonly=True, copy=False)
    # Le bon que la modification change : remplacé entre-temps, elle ne
    # s'applique plus (décision du 11 octobre 2026).
    picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Delivery When Requested",
        readonly=True,
        copy=False,
    )
    cancelled_picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Cancelled Delivery",
        readonly=True,
        copy=False,
    )
    generated_picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Regenerated Delivery",
        readonly=True,
        copy=False,
    )

    old_partner_id = fields.Many2one(
        comodel_name="res.partner", string="Old Delivery Address", readonly=True
    )
    new_partner_id = fields.Many2one(
        comodel_name="res.partner", string="New Delivery Address"
    )
    old_requested_date = fields.Date(string="Old Requested Date", readonly=True)
    new_requested_date = fields.Date(string="New Requested Date")
    old_wms_picking_strategy = fields.Selection(
        selection=lambda self: self._selection_picking_strategy(),
        string="Old Picking Strategy",
        readonly=True,
    )
    new_wms_picking_strategy = fields.Selection(
        selection=lambda self: self._selection_picking_strategy(),
        string="New Picking Strategy",
    )
    old_strategy_pallet_id = fields.Many2one(
        comodel_name="wms.pallet", string="Old Specific Pallet", readonly=True
    )
    new_strategy_pallet_id = fields.Many2one(
        comodel_name="wms.pallet", string="New Specific Pallet", check_company=True
    )
    line_ids = fields.One2many(
        comodel_name="wms.outbound.change.line",
        inverse_name="change_id",
        string="Lines",
    )

    @api.model
    def _selection_picking_strategy(self):
        return self.env["wms.outbound.request"]._selection_picking_strategy()

    @api.depends("request_id.name")
    def _compute_display_name(self):
        for change in self:
            change.display_name = _(
                "%(request)s — urgent change #%(number)s",
                request=change.request_id.name or "",
                number=change.id or "",
            )

    # ------------------------------------------------------------------
    # Préremplissage : la modification s'ouvre sur les valeurs actuelles
    # ------------------------------------------------------------------
    @api.model
    def _wms_proposal_defaults(self, request):
        values = {"new_%s" % name: _raw(request[name]) for name in HEADER_FIELDS}
        values["line_ids"] = [
            fields.Command.create(
                {
                    "request_line_id": line.id,
                    "product_id": line.product_id.id,
                    "new_quantity": line.quantity,
                    "new_lot_id": line.lot_id.id,
                    "new_expiry_date": line.expiry_date,
                }
            )
            for line in request._wms_change_lines()
        ]
        return values

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        request = self.env["wms.outbound.request"].browse(values.get("request_id"))
        if len(request) != 1:
            return values
        for key, value in self._wms_proposal_defaults(request).items():
            if key in fields_list and key not in values:
                values[key] = value
        return values

    @api.onchange("request_id")
    def _onchange_request_id(self):
        # The saved request cannot be changed, and its proposal must survive
        # form reloads. Only a new form resets its unsaved proposal here.
        if self._origin.id:
            return
        request = self.request_id
        proposal = self._wms_proposal_defaults(request) if request else {}
        self.update(
            {
                **{
                    "new_%s" % name: proposal.get("new_%s" % name, False)
                    for name in HEADER_FIELDS
                },
                "line_ids": [fields.Command.clear(), *proposal.get("line_ids", [])],
            }
        )

    # ------------------------------------------------------------------
    # Frontière d'écriture
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        self._wms_check_can_request()
        guarded = has_server_guard(self)
        now = fields.Datetime.now()
        # Les demandes déjà servies dans ce lot : deux modifications d'une même
        # demande créées d'un seul appel seraient toutes deux en attente.
        in_batch = set()
        for vals in vals_list:
            if not guarded and _SERVER_FIELDS.intersection(vals):
                raise AccessError(
                    _(
                        "The state, the decision, the owner and the old values "
                        "of an urgent change are set by the server."
                    )
                )
            self._wms_check_reason(vals.get("reason"))
            request = self.env["wms.outbound.request"].browse(vals.get("request_id"))
            if len(request) != 1:
                raise UserError(_("An urgent change belongs to one outbound request."))
            request._wms_lock_for_edit()
            request._wms_check_urgent_change_allowed()
            self._wms_check_no_pending(request, pending_in_batch=request.id in in_batch)
            in_batch.add(request.id)
            vals.update(
                {
                    "state": "requested",
                    "requester_id": self.env.uid,
                    "request_datetime": now,
                    "picking_id": request.picking_id.id,
                }
            )
            for name in HEADER_FIELDS:
                vals["old_%s" % name] = _raw(request[name])
                vals.setdefault("new_%s" % name, _raw(request[name]))
        # Ni la décision ni les anciennes valeurs ne viennent d'un
        # ``default_<champ>`` du contexte de l'appelant.
        changes = super(
            WmsOutboundChange, without_defaults(self, _SERVER_FIELDS)
        ).create(vals_list)
        for change in changes:
            change._wms_check_proposal()
            change._wms_post(_("Urgent change requested."))
        return changes

    def write(self, vals):
        if not has_server_guard(self):
            if _SERVER_FIELDS.union({"request_id"}).intersection(vals):
                raise AccessError(
                    _(
                        "The request, the state, the decision, the owner and "
                        "the old values of an urgent change are set by the "
                        "server."
                    )
                )
            self._wms_check_editable()
            if "reason" in vals:
                self._wms_check_reason(vals["reason"])
        result = super().write(vals)
        if not has_server_guard(self):
            for change in self:
                change._wms_check_proposal()
        return result

    @api.model
    def _wms_check_can_request(self):
        if not self.env.su and not self.env.user.has_group(LINE_ENTRY_GROUP):
            raise AccessError(
                _(
                    "Only a member of the group allowed to add outbound request "
                    "lines may request an urgent change."
                )
            )

    @api.model
    def _wms_check_no_pending(self, request, pending_in_batch=False):
        """Une décision à la fois : les anciennes valeurs d'une seconde
        modification seraient périmées dès l'approbation de la première.
        ``pending_in_batch`` : une autre modification de la même demande est
        créée par le même appel, pas encore en base."""
        if pending_in_batch or request.urgent_change_ids.filtered(
            lambda change: change.state == "requested"
        ):
            raise UserError(
                _(
                    "Request %s already has an urgent change waiting for a "
                    "decision: have it approved or refused first.",
                    request.name,
                )
            )

    @api.model
    def _wms_check_reason(self, reason):
        if not (reason or "").strip():
            raise ValidationError(
                _(
                    "An urgent change needs a reason: say why the client's "
                    "request changes."
                )
            )

    def _wms_check_editable(self):
        """Modifiable par son demandeur seul, et jusqu'à la décision."""
        for change in self:
            if change.state != "requested":
                raise UserError(
                    _(
                        "Urgent change %s has been decided: it is the record of "
                        "that decision and can no longer be edited.",
                        change.display_name,
                    )
                )
            if not self.env.su and change.requester_id != self.env.user:
                raise AccessError(
                    _("Only its requester may edit urgent change %s.", change.display_name)
                )

    def _wms_touch(self):
        """Écrire la ligne de la modification quand l'une de ses lignes change.

        L'approbation écrit cette même ligne (sa décision) : une saisie et une
        approbation concurrentes se heurtent alors en sérialisation, et la
        seconde est rejouée sur l'état de la première. Sans cela, une saisie
        validée sur « demandée » pouvait être enregistrée après une approbation
        qui avait appliqué les anciennes lignes. Un verrou seul ne suffit pas :
        PostgreSQL n'oppose à une transaction REPEATABLE READ que les lignes
        réellement modifiées, pas celles seulement verrouillées. En SQL : l'ORM
        n'écrit pas une valeur égale à celle qu'il a en cache.
        """
        if not self:
            return
        self.flush_recordset()
        self.env.execute_query(
            SQL(
                "UPDATE wms_outbound_change SET write_uid = %s, write_date = %s "
                "WHERE id IN %s",
                self.env.uid,
                self.env.cr.now(),
                tuple(self.ids),
            )
        )
        self.invalidate_recordset(["write_uid", "write_date"])

    # ------------------------------------------------------------------
    # Contrôles du contenu
    # ------------------------------------------------------------------
    def _wms_header_changes(self):
        """{champ: (ancienne, nouvelle)} des champs d'en-tête qui changent."""
        self.ensure_one()
        return {
            name: (self["old_%s" % name], self["new_%s" % name])
            for name in HEADER_FIELDS
            if _raw(self["old_%s" % name]) != _raw(self["new_%s" % name])
        }

    def _wms_check_proposal(self):
        """Ce que la modification propose est servable pour ce client."""
        self.ensure_one()
        request = self.request_id
        rows = self.line_ids
        for row in rows:
            row._wms_check_row(request)
        seen = rows.mapped("request_line_id")
        if len(seen) != len(rows.filtered("request_line_id")):
            raise UserError(_("A request line appears twice in the urgent change."))
        if not self._wms_header_changes() and not rows.filtered(
            lambda row: row.operation != "unchanged"
        ):
            raise UserError(_("This urgent change changes nothing on the request."))
        self._wms_check_kept_articles()
        self._wms_check_availability()

    def _wms_check_kept_articles(self):
        """Le bon régénéré sert aussi les lignes gardées : leur article suit la
        règle d'une ligne ajoutée (CDC v3 §12.1), même donné depuis à un autre
        client ou privé de sa référence."""
        self.ensure_one()
        request = self.request_id
        products = self.env["product.product"].union(
            *(product for product, _lot, _pallet, _qty in self._wms_resulting_lines())
        )
        foreign = products.filtered(
            lambda product: product.wms_owner_id
            and product.wms_owner_id != request.owner_id
        )
        if foreign:
            raise UserError(
                _(
                    "Article %(product)s now belongs to another client than "
                    "%(owner)s: the urgent change cannot keep it on this request.",
                    product=foreign[0].display_name,
                    owner=request.owner_id.display_name,
                )
            )
        missing = products._wms_missing_reference_for_use(request.company_id)
        if missing:
            raise UserError(
                _(
                    "Article %s has no internal reference: set it on the article "
                    "before the urgent change keeps it on this request.",
                    missing[0].display_name,
                )
            )

    def _wms_resulting_lines(self):
        """Les lignes servies après la modification :
        [(article, lot, palette imposée, cartons)].

        Une ligne gardée garde sa palette imposée (décision du 09/11) ; une
        ligne ajoutée n'en a pas.
        """
        self.ensure_one()
        rows_by_line = {row.request_line_id: row for row in self.line_ids}
        no_pallet = self.env["wms.pallet"]
        result = []
        for line in self.request_id._wms_change_lines():
            row = rows_by_line.get(line)
            if not row:
                result.append((line.product_id, line.lot_id, line.pallet_id, line.quantity))
            elif not row.remove:
                result.append(
                    (row.product_id, row.new_lot_id, line.pallet_id, row.new_quantity)
                )
        for row in self.line_ids.filtered(lambda row: row.operation == "add"):
            result.append((row.product_id, row.new_lot_id, no_pallet, row.new_quantity))
        return result

    def _wms_check_availability(self):
        """Une ligne par article et lot, et rien au-delà du stock du client.

        Contrairement à l'import, rien n'est réduit au disponible : une
        modification approuvée sert exactement ce qu'elle dit, ou n'est pas
        appliquée (INV-127). Comme à l'import, deux palettes imposées
        différentes font deux lignes du même article et lot.
        """
        self.ensure_one()
        request = self.request_id
        by_product = {}
        by_lot = {}
        pallets_by_lot = {}
        imposed = {}
        for product, lot, pallet, quantity in self._wms_resulting_lines():
            key = (product, lot)
            pallets = pallets_by_lot.setdefault(key, set())
            if pallets and (not pallet or not all(pallets) or pallet in pallets):
                raise UserError(
                    _(
                        "The urgent change serves %(product)s%(lot)s twice: "
                        "keep one line per article and lot.",
                        product=product.display_name,
                        lot=_(" lot %s", lot.name) if lot else "",
                    )
                )
            pallets.add(pallet)
            by_lot[key] = by_lot.get(key, 0) + quantity
            by_product[product] = by_product.get(product, 0) + quantity
            if pallet:
                by_pallet = imposed.setdefault(pallet, {})
                by_pallet[(product, lot)] = by_pallet.get((product, lot), 0) + quantity
        for (product, lot), quantity in by_lot.items():
            if lot:
                self._wms_check_available(request, product, lot, quantity)
        for product, quantity in by_product.items():
            self._wms_check_available(request, product, None, quantity)
        for pallet, quantities in imposed.items():
            self._wms_check_imposed_pallet(request, pallet, quantities)

    @api.model
    def _wms_check_imposed_pallet(self, request, pallet, quantities):
        """Une ligne à palette imposée reste servie par cette palette seule.

        ``quantities`` : {(article, lot): cartons} des lignes qui l'imposent.
        Un article ou un lot que la palette ne porte pas pour ce client, ou des
        cartons au-delà de ce qu'elle garde, est refusé : aucune palette ne la
        remplacerait. La réservation de cette demande lui reste acquise
        (``_wms_pallet_available``).
        """
        total = 0
        for (product, lot), quantity in quantities.items():
            if pallet not in request._wms_owner_pallets(product, lot or None):
                raise UserError(
                    _(
                        "The imposed pallet %(pallet)s holds no %(product)s%(lot)s "
                        "of %(owner)s that can be served: keep the article and lot "
                        "of its line.",
                        pallet=pallet.name,
                        product=product.display_name,
                        lot=_(" lot %s", lot.name) if lot else "",
                        owner=request.owner_id.display_name,
                    )
                )
            if lot:
                self._wms_check_pallet_cartons(
                    request, pallet, product, lot, quantity
                )
            total += quantity
        self._wms_check_pallet_cartons(
            request, pallet, pallet.product_id, None, total
        )

    @api.model
    def _wms_check_pallet_cartons(self, request, pallet, product, lot, quantity):
        available = request._wms_pallet_available(pallet, lot or None)
        if quantity > available:
            raise UserError(
                _(
                    "The imposed pallet %(pallet)s has %(available)s carton(s) of "
                    "%(product)s%(lot)s, the urgent change asks for %(quantity)s.",
                    pallet=pallet.name,
                    available=available,
                    product=product.display_name,
                    lot=_(" lot %s", lot.name) if lot else "",
                    quantity=quantity,
                )
            )

    @api.model
    def _wms_check_available(self, request, product, lot, quantity):
        available = request._wms_available_cartons(product, lot)
        if quantity > available:
            raise UserError(
                _(
                    "%(owner)s has %(available)s carton(s) of %(product)s%(lot)s, "
                    "the urgent change asks for %(quantity)s.",
                    owner=request.owner_id.display_name,
                    available=available,
                    product=product.display_name,
                    lot=_(" lot %s", lot.name) if lot else "",
                    quantity=quantity,
                )
            )

    # ------------------------------------------------------------------
    # Décision
    # ------------------------------------------------------------------
    def _wms_check_decision(self):
        self.ensure_one()
        if self.state != "requested":
            raise UserError(
                _("Urgent change %s has already been decided.", self.display_name)
            )
        user = self.env.user
        if not user.has_group(APPROVE_GROUP):
            raise AccessError(
                _(
                    "Only a member of the group approving urgent outbound "
                    "changes may decide on %s.",
                    self.display_name,
                )
            )
        if user == self.requester_id:
            raise AccessError(
                _(
                    "You requested urgent change %s: another approver must "
                    "decide on it.",
                    self.display_name,
                )
            )

    def _wms_decide(self, state):
        # ``sudo`` : l'approbateur n'a que la lecture de la modification ; la
        # décision s'écrit par cette action seule, sous le jeton serveur.
        with_server_guard(self.sudo()).write(
            {
                "state": state,
                "approver_id": self.env.uid,
                "decision_datetime": fields.Datetime.now(),
            }
        )

    def action_approve(self):
        """Approuver : annuler le bon, appliquer, régénérer — tout ou rien."""
        for change in self:
            change._wms_check_decision()
            request = change.request_id
            request._wms_lock_for_edit()
            request._wms_check_urgent_change_allowed()
            change._wms_check_same_picking()
            change._wms_check_proposal()
            change._wms_decide("approved")
            old_picking = request.picking_id
            change._wms_apply()
            # ``sudo`` : même raison que ``_wms_decide``.
            with_server_guard(change.sudo()).write(
                {
                    "state": "applied",
                    "cancelled_picking_id": old_picking.id,
                    "generated_picking_id": request.picking_id.id,
                }
            )
            _logger.warning(
                "outbound request %s: urgent change %s applied by %s, delivery "
                "%s cancelled and %s generated",
                request.name,
                change.id,
                self.env.user.login,
                old_picking.name,
                request.picking_id.name,
            )
            change._wms_post(
                _(
                    "Urgent change approved by %(user)s: delivery %(old)s "
                    "cancelled, delivery %(new)s generated.",
                    user=self.env.user.display_name,
                    old=old_picking.name,
                    new=request.picking_id.name,
                )
            )
        return True

    def _wms_check_same_picking(self):
        """Le bon a été remplacé depuis la demande : les anciennes valeurs de
        la modification sont périmées, l'appliquer écraserait les nouvelles."""
        self.ensure_one()
        if self.picking_id and self.picking_id != self.request_id.picking_id:
            raise UserError(
                _(
                    "Urgent change %(change)s was requested on delivery "
                    "%(picking)s, which has since been replaced: request a new "
                    "change.",
                    change=self.display_name,
                    picking=self.picking_id.name,
                )
            )

    def _wms_lapse(self, picking):
        """Le bon annulé hors modification : la demande attendue tombe.

        Refusée par le système, sans approbateur, sous la garde serveur ;
        ``sudo`` comme ``_wms_decide`` : celui qui annule le bon n'a que la
        lecture de la modification.
        """
        for change in self.filtered(lambda change: change.state == "requested"):
            with_server_guard(change.sudo()).write(
                {
                    "state": "refused",
                    "approver_id": False,
                    "decision_datetime": fields.Datetime.now(),
                }
            )
            change.sudo()._wms_post(
                _("Urgent change lapsed: delivery %s was cancelled.", picking.name)
            )

    def action_refuse(self):
        for change in self:
            change._wms_check_decision()
            change._wms_decide("refused")
            change._wms_post(
                _("Urgent change refused by %s.", self.env.user.display_name)
            )
        return True

    def _wms_apply(self):
        """Les nouvelles valeurs, par la garde serveur de la demande."""
        self.ensure_one()
        request = self.request_id
        old_picking = request.picking_id
        old_picking.action_cancel()
        # Revenue en brouillon, la demande n'est plus gelée : les nouvelles
        # valeurs passent par ``write`` et ses contrôles, puis la génération
        # habituelle compose le nouveau bon. L'annulation du bon l'y a déjà
        # remise ; l'appel, sans effet une seconde fois, garde ce contrat ici.
        request._wms_reset_after_picking_cancel(old_picking)
        header = {
            name: _raw(new) for name, (_old, new) in self._wms_header_changes().items()
        }
        if header:
            request.write(header)
        for row in self.line_ids:
            row._wms_apply(request)
        # Un ancien bon peut porter un responsable sans choix sur la demande.
        # Le conserver lors de la régénération, sans attribuer le nouveau bon
        # à l'approbateur qui exécute cette action.
        request._wms_generate_picking(previous_picking=old_picking)

    # ------------------------------------------------------------------
    # Trace
    # ------------------------------------------------------------------
    def _wms_summary(self):
        """Le motif, puis chaque valeur ancienne → nouvelle."""
        self.ensure_one()
        parts = [_("Reason: %s", self.reason)]
        for name, (old, new) in self._wms_header_changes().items():
            parts.append(
                "%s : %s → %s"
                % (
                    self.env["wms.outbound.request"]._fields[name]._description_string(
                        self.env
                    ),
                    self._wms_display(name, old),
                    self._wms_display(name, new),
                )
            )
        parts += [
            row._wms_summary()
            for row in self.line_ids
            if row.operation != "unchanged"
        ]
        return parts

    def _wms_display(self, name, value):
        if isinstance(value, models.BaseModel):
            return value.display_name or "—"
        if name == "wms_picking_strategy":
            field = self._fields["new_wms_picking_strategy"]
            labels = dict(field._description_selection(self.env))
            return labels.get(value, value or "—")
        return value or "—"

    def _wms_post(self, title):
        """Le même texte sur la modification et sur la demande, pour toujours."""
        self.ensure_one()
        body = Markup("<br/>").join([title, *self._wms_summary()])
        self.message_post(body=body)
        self.request_id.message_post(
            body=Markup("<br/>").join([self.display_name, body])
        )
