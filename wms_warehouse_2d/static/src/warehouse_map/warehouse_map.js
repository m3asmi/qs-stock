/** @odoo-module **/
// Copyright 2026 Qamar Soft — LGPL-3.0
"use strict";

import {
    Component,
    onMounted,
    onWillUnmount,
    proxy,
    signal,
    t,
    useProps,
} from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";
import { localization } from "@web/core/l10n/localization";

const { DateTime } = luxon;

// Règle métier : « Rafraîchissement automatique toutes les 5 minutes
// (paramétrable) ». La valeur reste modifiable à l'écran ; c'est le défaut
// qui doit valoir 5 minutes.
const DEFAULT_REFRESH_INTERVAL = 300; // seconds

/**
 * LocationPopover — shows the positions of the clicked cell (a corridor ×
 * rack tile) with their details. Rendered at fixed position relative to
 * viewport.
 *
 * Position clamping happens here, after mount, against the popover's own
 * measured size (`offsetWidth`/`offsetHeight`) — not a guessed constant.
 * The content is variable (owners, products, pallet references, blocked
 * reason…), so a fixed 300×280 assumption drifts from the real box and lets
 * it run off-screen on a small viewport.
 */
class LocationPopover extends Component {
    static template = "wms_warehouse_2d.LocationPopover";
    props = useProps({
        tile: t.object(),
        anchor: t.object(),
        onClose: t.function(),
        onPrint: t.function(),
    });
    rootRef = signal.ref();

    setup() {
        this.state = proxy({ style: this._provisionalStyle() });
        onMounted(() => this._clampToViewport());
    }

    /** Ferme au clavier comme à la souris : la cible tactile n'est pas un vrai bouton. */
    onCloseKeydown(ev) {
        if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            ev.preventDefault();
            this.props.onClose();
        }
    }

    /** Placement provisoire, avant la première mesure réelle. */
    _provisionalStyle() {
        const { right, top } = this.props.anchor;
        return `left:${right + 8}px;top:${top}px;`;
    }

    _clampToViewport() {
        const el = this.rootRef();
        if (!el) {
            return;
        }
        const width = el.offsetWidth;
        const height = el.offsetHeight;
        const { left: anchorLeft, right, top } = this.props.anchor;
        const viewW = window.innerWidth;
        const viewH = window.innerHeight;

        let left = right + 8;
        let clampedTop = top;

        if (left + width > viewW) {
            left = anchorLeft - width - 8;
        }
        if (clampedTop + height > viewH) {
            clampedTop = Math.max(8, viewH - height - 8);
        }
        left = Math.max(8, left);

        this.state.style = `left:${left}px;top:${clampedTop}px;`;
    }
}

/**
 * WarehouseMap — interactive 2D floor plan.
 *
 * Features:
 *  - CSS grid layout keyed by corridor × rack axes
 *  - Color coding by fill_state (empty/partial/full/unknown)
 *  - Click → LocationPopover with product + owner breakdown
 *  - Search by product name or barcode → highlight matching cells
 *  - Owner filter → gray out cells with no stock for that owner
 *  - Auto-refresh via setInterval; interval cleared on unmount
 */
class WarehouseMap extends Component {
    static template = "wms_warehouse_2d.WarehouseMap";
    static components = { LocationPopover };
    mapGridRef = signal.ref();

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");

        this.state = proxy({
            locations: [],
            tiles: [],
            corridors: [],
            racks: [],
            total: 0,
            searchQuery: "",
            selectedOwnerId: null,
            selectedChamberId: null,
            selectedZoneId: null,
            selectedCategoryId: null,
            owners: [],
            chambers: [],
            zones: [],
            productCategories: [],
            popoverTile: null,
            popoverAnchor: null,
            refreshInterval: DEFAULT_REFRESH_INTERVAL,
            loading: true,
            errorMessage: null,
            lastRefreshed: null,
            // "not_configured" : rien n'est positionné dans l'entrepôt.
            // "no_match" : des cellules existent ailleurs, aucune ne
            // correspond au filtre en cours. Distinction fournie par le
            // service (get_map_data), pas devinée côté client.
            emptyReason: null,
        });

        this._refreshTimer = null;
        this._cellRefs = {};

        // owl does not await onMounted. If the user leaves while the two initial
        // RPCs are in flight, onWillUnmount runs first (clearing a timer that does
        // not exist yet) and _startAutoRefresh then arms an interval on a dead
        // component — polling the server every refreshInterval seconds for the
        // life of the tab and writing to destroyed reactive state on each tick.
        this._isUnmounted = false;

        onMounted(async () => {
            await this._loadOwners();
            await this._loadMapData();
            if (this._isUnmounted) {
                return;
            }
            this._startAutoRefresh();
        });

        onWillUnmount(() => {
            this._isUnmounted = true;
            this._stopAutoRefresh();
        });
    }

    // ─── Data loading ───────────────────────────────────────────────

    async _loadOwners() {
        try {
            const filters = await this.orm.call(
                "wms.warehouse.map",
                "get_map_filters",
                [],
                {}
            );
            if (this._isUnmounted) {
                return;
            }
            this.state.owners = filters.owners || [];
            this.state.chambers = filters.chambers || [];
            this.state.zones = filters.zones || [];
            this.state.productCategories = filters.product_categories || [];
        } catch {
            // Non-fatal: the filters simply won't populate
            this.state.owners = [];
            this.state.chambers = [];
            this.state.zones = [];
            this.state.productCategories = [];
        }
    }

    async _loadMapData() {
        if (this._isUnmounted) {
            return;
        }
        this.state.errorMessage = null;
        try {
            // Use ORM call_kw to invoke the AbstractModel method via standard
            // Odoo JSON-RPC — this keeps within the Odoo security model and
            // does not require a separate HTTP controller route.
            const kwargs = {};
            if (this.state.selectedOwnerId) {
                kwargs.owner_id = this.state.selectedOwnerId;
            }
            if (this.state.selectedChamberId) {
                kwargs.chamber_id = this.state.selectedChamberId;
            }
            if (this.state.selectedZoneId) {
                kwargs.zone_id = this.state.selectedZoneId;
            }
            if (this.state.selectedCategoryId) {
                kwargs.product_category_id = this.state.selectedCategoryId;
            }
            const data = await this.orm.call(
                "wms.warehouse.map",
                "get_map_data",
                [],
                kwargs
            );
            if (this._isUnmounted) {
                return;
            }
            this.state.locations = data.locations || [];
            this.state.tiles = data.tiles || [];
            this.state.corridors = data.meta ? data.meta.corridors : [];
            this.state.racks = data.meta ? data.meta.racks : [];
            this.state.total = data.meta ? data.meta.total : 0;
            this.state.emptyReason = data.meta ? data.meta.empty_reason || null : null;
            // Format horaire de la langue de l'utilisateur, pas celui du
            // navigateur : un poste en anglais affichait « 8:19:21 AM » dans
            // une interface en français.
            this.state.lastRefreshed = DateTime.now().toFormat(localization.timeFormat);
        } catch (err) {
            if (!this._isUnmounted) {
                this.state.errorMessage =
                    _t("Échec du chargement du plan de l'entrepôt.") +
                    " " +
                    (err.message ||
                        _t("Consultez le journal du serveur pour le détail."));
            }
        } finally {
            // finally still runs after the unmounted early-return above.
            if (!this._isUnmounted) {
                this.state.loading = false;
            }
        }
    }

    // ─── Auto-refresh ────────────────────────────────────────────────

    _startAutoRefresh() {
        this._stopAutoRefresh();
        const interval = Math.max(10, this.state.refreshInterval) * 1000;
        this._refreshTimer = setInterval(() => {
            this._loadMapData();
        }, interval);
    }

    _stopAutoRefresh() {
        if (this._refreshTimer !== null) {
            clearInterval(this._refreshTimer);
            this._refreshTimer = null;
        }
    }

    // ─── Event handlers ──────────────────────────────────────────────

    onSearchInput(ev) {
        this.state.searchQuery = ev.target.value;
    }

    onOwnerChange(ev) {
        const val = ev.target.value;
        this.state.selectedOwnerId = val ? parseInt(val, 10) : null;
        this.state.loading = true;
        this._loadMapData();
    }

    onChamberChange(ev) {
        this.state.selectedChamberId = this._parseSelection(ev);
        this._reload();
    }

    onZoneChange(ev) {
        this.state.selectedZoneId = this._parseSelection(ev);
        this._reload();
    }

    onCategoryChange(ev) {
        this.state.selectedCategoryId = this._parseSelection(ev);
        this._reload();
    }

    _parseSelection(ev) {
        const val = ev.target.value;
        return val ? parseInt(val, 10) : null;
    }

    _reload() {
        this.state.loading = true;
        this._loadMapData();
    }

    /**
     * Export PDF de la fiche de localisation, depuis la cellule
     * que l'opérateur vient d'ouvrir.
     */
    async onPrintLocationSheet(location) {
        const action = await this.orm.call(
            "wms.warehouse.map",
            "action_print_location_sheet",
            [location.id]
        );
        await this.action.doAction(action);
    }

    onRefreshIntervalChange(ev) {
        const val = parseInt(ev.target.value, 10);
        if (!isNaN(val) && val >= 10) {
            this.state.refreshInterval = val;
            this._startAutoRefresh();
        }
    }

    onManualRefresh() {
        this.state.loading = true;
        this._loadMapData();
    }

    onCellClick(tile, ev) {
        // The real clamp against viewport bounds happens in LocationPopover
        // itself, once its actual size is known (see _clampToViewport).
        // Here we only capture the anchor: where the clicked cell sits.
        const rect = ev.currentTarget.getBoundingClientRect();
        this.state.popoverTile = tile;
        this.state.popoverAnchor = {
            left: rect.left,
            right: rect.right,
            top: rect.top,
            bottom: rect.bottom,
        };
    }

    /**
     * Clavier : Entrée ou Espace activent la cellule comme le ferait un
     * clic, pour l'opérateur qui navigue au clavier plutôt qu'au doigt.
     */
    onCellKeydown(tile, ev) {
        if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            ev.preventDefault();
            this.onCellClick(tile, ev);
        }
    }

    onPopoverClose() {
        this.state.popoverTile = null;
        this.state.popoverAnchor = null;
    }

    onOverlayClick() {
        this.onPopoverClose();
    }

    // ─── Derived state helpers ────────────────────────────────────────

    /**
     * Returns a map: `${corridor}__${rack}` → tile, carrying its positions.
     * Used by the template to render the grid.
     *
     * A cell stands for every position of its rack. Its colour and rate are
     * the tile's, computed by the server over all those positions: showing
     * the fullest position alone painted a rack « Full 100 % » while nine of
     * its ten positions were empty.
     */
    get tileGrid() {
        const byId = {};
        for (const loc of this.state.locations) {
            byId[loc.id] = loc;
        }
        const grid = {};
        for (const tile of this.state.tiles) {
            grid[tile.key] = {
                ...tile,
                locations: tile.location_ids.map((id) => byId[id]).filter(Boolean),
            };
        }
        return grid;
    }

    /**
     * Returns the set of location ids whose cells should be highlighted
     * because they contain a product matching the search query.
     */
    get highlightedIds() {
        const q = this.state.searchQuery.trim().toLowerCase();
        if (!q) return new Set();
        const matched = new Set();
        for (const loc of this.state.locations) {
            const inProducts = loc.top_products.some((p) =>
                p.name.toLowerCase().includes(q)
            );
            // Le métier veut « référence produit ou ID palette » : chercher
            // le seul nom d'article laissait l'opérateur sans réponse quand
            // il saisissait le code lu sur l'étiquette.
            const inPallets = (loc.pallet_refs || []).some((ref) =>
                String(ref).toLowerCase().includes(q)
            );
            if (inProducts || inPallets) {
                matched.add(loc.id);
            }
        }
        return matched;
    }

    /**
     * Returns the set of location ids that are grayed out because
     * they have no stock for the selected owner.
     */
    get grayedIds() {
        const ownerId = this.state.selectedOwnerId;
        const categoryId = this.state.selectedCategoryId;
        if (!ownerId && !categoryId) return new Set();
        const grayed = new Set();
        for (const loc of this.state.locations) {
            const hasOwnerStock =
                !ownerId ||
                loc.owner_breakdown.some((o) => o.id === ownerId && o.qty > 0);
            const hasCategoryStock =
                !categoryId || loc.has_category_stock !== false;
            if (!hasOwnerStock || !hasCategoryStock) {
                grayed.add(loc.id);
            }
        }
        return grayed;
    }

    /**
     * Une case est surlignée dès qu'une de ses positions porte ce qui est
     * cherché, et grisée seulement quand aucune ne porte le stock filtré.
     */
    cellClass(tile) {
        const classes = ["wms-location-cell", `fill-${tile.fill_state}`];
        const highlighted = this.highlightedIds;
        const grayed = this.grayedIds;
        if (tile.location_ids.some((id) => highlighted.has(id))) {
            classes.push("highlighted");
        }
        if (grayed.size && tile.location_ids.every((id) => grayed.has(id))) {
            classes.push("grayed-out");
        }
        return classes.join(" ");
    }

    /**
     * Libellé porté par la cellule pour un lecteur d'écran : le rayonnage et
     * son taux de remplissage, ce que le badge de couleur seul ne dit pas.
     */
    cellAriaLabel(tile) {
        return _t("%(name)s, %(fill)s%%", {
            name: tile.name,
            fill: tile.fill_percent,
        });
    }
}

registry
    .category("actions")
    .add("wms_warehouse_map", WarehouseMap);
