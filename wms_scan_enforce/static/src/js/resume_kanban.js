/** @odoo-module **/

import { useListener } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { KanbanRenderer } from "@web/views/kanban/kanban_renderer";
import { kanbanView } from "@web/views/kanban/kanban_view";

// The ordinary barcode kanban adds a scanner banner for every stock.picking
// list. This dedicated list must route every entry through its live card action.
class ResumeKanbanRenderer extends KanbanRenderer {
    static template = "web.KanbanRenderer";

    setup() {
        super.setup(...arguments);
        // A card with two live gestures must wait for the operator to focus
        // one of its buttons; the hidden card link cannot choose for them.
        useListener(() => this.rootRef(), "keydown", (event) => {
            if (event.key !== "Enter" || !(event.target instanceof HTMLElement)) {
                return;
            }
            const target = event.target;
            if (!target.classList.contains("o_kanban_record") &&
                !target.matches("button[name='action_wms_resume']")) {
                return;
            }
            if (event.isComposing || event.altKey || event.ctrlKey ||
                event.metaKey || event.shiftKey || target.disabled ||
                document.activeElement !== target || this.uiService.isBlocked) {
                return;
            }
            event.preventDefault();
            event.stopPropagation();
            if (event.repeat) {
                return;
            }
            if (target.classList.contains("o_kanban_record")) {
                const buttons = target.querySelectorAll("button[name='action_wms_resume']");
                if (buttons.length === 1) {
                    target.querySelector("a[name='action_wms_resume_card']")?.click();
                }
            } else {
                target.click();
            }
        }, { capture: true });
    }

    focusNextCard(area, direction) {
        const activeCard = document.activeElement.closest(".o_kanban_record");
        if (!activeCard || !area) {
            return false;
        }
        const groups = this.props.list.isGrouped
            ? [...area.querySelectorAll(".o_kanban_group")]
            : [area];
        const cards = groups.map((group) => [...group.querySelectorAll(
            ".o_kanban_record:has(button[name='action_wms_resume'])"
        )]).filter((group) => group.length);
        const groupIndex = cards.findIndex((group) => group.includes(activeCard));
        if (groupIndex < 0) {
            return false;
        }
        const cardIndex = cards[groupIndex].indexOf(activeCard);
        const nextCard = this.getNextCard(
            direction, cardIndex, cards, groupIndex, this.props.list.isGrouped
        );
        if (nextCard instanceof HTMLElement) {
            nextCard.focus();
        }
        // A boundary is still handled here, so Up does not move to search.
        return true;
    }
}

registry.category("views").add("wms_resume_kanban", {
    ...kanbanView,
    Renderer: ResumeKanbanRenderer,
});
