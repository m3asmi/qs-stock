/** @odoo-module **/

import { registry } from "@web/core/registry";
import { KanbanRenderer } from "@web/views/kanban/kanban_renderer";
import { kanbanView } from "@web/views/kanban/kanban_view";

// The ordinary barcode kanban adds a scanner banner for every stock.picking
// list. This dedicated list must route every entry through its live card action.
class ResumeKanbanRenderer extends KanbanRenderer {
    static template = "web.KanbanRenderer";
}

registry.category("views").add("wms_resume_kanban", {
    ...kanbanView,
    Renderer: ResumeKanbanRenderer,
});
