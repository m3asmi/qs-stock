/** @odoo-module **/
// Copyright 2026 Qamar Soft — LGPL-3.0
"use strict";

import {
    Component,
    markRaw,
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
 * LocationPopover — shows the clicked position with its details. Rendered at
 * fixed position relative to viewport.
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
        location: t.object(),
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
 *  - CSS grid layout keyed by corridor × rack axes; each rack is a block
 *    holding its own tile and one tile per position (levels × depth)
 *  - Color coding by fill_state (empty/partial/full/blocked/unknown)
 *  - Click on a position → LocationPopover with product + owner breakdown
 *  - Search by product name or barcode → highlight matching positions
 *  - Owner filter → gray out positions with no stock for that owner
 *  - Auto-refresh via setInterval; interval cleared on unmount
 *
 * About 7,000 positions for a large warehouse: the server data is kept raw
 * (markRaw, never made reactive item by item), the derived sets are computed
 * once per render (mapView), and one click handler on the grid serves every
 * position tile. Measured on 28/10/2026, 7,000 generated positions in 118
 * racks: get_map_data about 0.7 s on the server, render about 0.1 s after
 * the response (the previous one-tile-per-rack map took 0.9 to 1.1 s).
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
            selectedLevel: null,
            selectedCategoryId: null,
            owners: [],
            chambers: [],
            zones: [],
            levels: [],
            productCategories: [],
            popoverLocation: null,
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
            zoneFill: null,
            ageLegend: [],
            colorBy: "fill",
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
            this.state.levels = filters.levels || [];
            this.state.productCategories = filters.product_categories || [];
        } catch {
            // Non-fatal: the filters simply won't populate
            this.state.owners = [];
            this.state.chambers = [];
            this.state.zones = [];
            this.state.levels = [];
            this.state.productCategories = [];
        }
    }

    async _loadMapData() {
        if (this._isUnmounted) {
            return;
        }
        // L'erreur reste affichée tant qu'aucun chargement ne réussit : une
        // actualisation automatique ne remontre pas le plan d'un autre filtre.
        // Un geste de l'utilisateur (filtre, bouton) lève le drapeau « loading »
        // et efface l'erreur.
        if (this.state.loading) {
            this.state.errorMessage = null;
        }
        // Seule la réponse au dernier chargement lancé s'affiche : un filtre
        // changé vite ne se fait pas écraser par une réponse plus ancienne.
        this._loadSeq = (this._loadSeq || 0) + 1;
        const loadSeq = this._loadSeq;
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
            if (this.state.selectedLevel) {
                kwargs.level = this.state.selectedLevel;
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
            if (this._isUnmounted || loadSeq !== this._loadSeq) {
                return;
            }
            // Lus, jamais modifiés : rendre réactifs quelques milliers
            // d'emplacements, objet par objet, ralentirait chaque rendu.
            this.state.locations = markRaw(data.locations || []);
            this.state.tiles = markRaw(data.tiles || []);
            this.state.corridors = data.meta ? data.meta.corridors : [];
            this.state.racks = data.meta ? data.meta.racks : [];
            this.state.total = data.meta ? data.meta.total : 0;
            this.state.zoneFill = data.meta ? data.meta.zone_fill || null : null;
            this.state.ageLegend = data.meta ? data.meta.age_legend || [] : [];
            this.state.emptyReason = data.meta ? data.meta.empty_reason || null : null;
            // Format horaire de la langue de l'utilisateur, pas celui du
            // navigateur : un poste en anglais affichait « 8:19:21 AM » dans
            // une interface en français.
            this.state.lastRefreshed = DateTime.now().toFormat(localization.timeFormat);
            this.state.errorMessage = null;
        } catch (err) {
            if (!this._isUnmounted && loadSeq === this._loadSeq) {
                // Le plan d'avant n'est plus montré sous l'erreur : sa fiche
                // ouverte se ferme.
                this.state.popoverLocation = null;
                this.state.errorMessage =
                    _t("Échec du chargement du plan de l'entrepôt.") +
                    " " +
                    (err.message ||
                        _t("Consultez le journal du serveur pour le détail."));
            }
        } finally {
            // finally still runs after the early returns above: a superseded
            // load leaves the spinner to the load that replaced it.
            if (!this._isUnmounted && loadSeq === this._loadSeq) {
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
        // The open popover still holds the previous owner's map response.
        this.onPopoverClose();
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

    onLevelChange(ev) {
        // Un niveau est un code (« 10 », « A »), pas un identifiant : pas de parseInt.
        this.state.selectedLevel = ev.target.value || null;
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

    /**
     * Un seul écouteur pour toutes les cases de position : la case cliquée
     * se reconnaît à l'emplacement qu'elle porte (`data-location-id`).
     */
    onGridClick(ev) {
        const cell = ev.target.closest("[data-location-id]");
        if (cell) {
            this.onCellClick(cell);
        }
    }

    /**
     * Clavier : Entrée ou Espace activent la case comme le ferait un
     * clic, pour l'opérateur qui navigue au clavier plutôt qu'au doigt.
     */
    onGridKeydown(ev) {
        if (ev.key !== "Enter" && ev.key !== " " && ev.key !== "Spacebar") {
            return;
        }
        const cell = ev.target.closest("[data-location-id]");
        if (cell) {
            ev.preventDefault();
            this.onCellClick(cell);
        }
    }

    onCellClick(cell) {
        const locationId = parseInt(cell.dataset.locationId, 10);
        const location = this.state.locations.find((loc) => loc.id === locationId);
        if (!location) {
            return;
        }
        if (
            this.state.selectedOwnerId &&
            !location.owner_breakdown.some(
                (owner) => owner.id === this.state.selectedOwnerId && owner.qty > 0
            )
        ) {
            return;
        }
        // The real clamp against viewport bounds happens in LocationPopover
        // itself, once its actual size is known (see _clampToViewport).
        // Here we only capture the anchor: where the clicked cell sits.
        const rect = cell.getBoundingClientRect();
        this.state.popoverLocation = location;
        this.state.popoverAnchor = {
            left: rect.left,
            right: rect.right,
            top: rect.top,
            bottom: rect.bottom,
        };
    }

    onPopoverClose() {
        this.state.popoverLocation = null;
        this.state.popoverAnchor = null;
    }

    onOverlayClick() {
        this.onPopoverClose();
    }

    // ─── Derived state helpers ────────────────────────────────────────

    /**
     * Ce que la grille dessine, calculé une fois par rendu et non une fois
     * par case : avec quelques milliers de positions, recalculer les
     * ensembles à chaque case rendait le plan inutilisable.
     *
     *  - grid : `${corridor}__${rack}` → case du rayonnage. Sa couleur et son
     *    taux sont ceux du serveur, calculés sur toutes ses positions ;
     *    `positions` porte une case par position, à son propre état ;
     *  - byId : emplacement (nom, taux, contenu) de chaque position ;
     *  - highlighted, grayed : positions surlignées par la recherche,
     *    estompées par le filtre de propriétaire ou de catégorie.
     */
    get mapView() {
        const byId = new Map();
        for (const loc of this.state.locations) {
            byId.set(loc.id, loc);
        }
        const grid = {};
        for (const tile of this.state.tiles) {
            grid[tile.key] = tile;
        }
        return {
            grid,
            byId,
            highlighted: this.highlightedIds,
            grayed: this.grayedIds,
        };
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
     * Le bloc d'un rayonnage est surligné dès qu'une de ses positions porte
     * ce qui est cherché : le rayonnage se repère de loin, la position dans
     * le bloc. Grisé avec toutes ses positions, son surlignage s'estompe.
     */
    rackClass(tile, view) {
        const classes = ["wms-rack-block"];
        if (tile.location_ids.some((id) => view.highlighted.has(id))) {
            classes.push("highlighted");
        }
        if (this.isRackGrayed(tile, view)) {
            classes.push("grayed-out");
        }
        return classes.join(" ");
    }

    /** Couleur d'une case ou d'une position : son remplissage, ou son âge. */
    colourClass(item) {
        if (this.state.colorBy === "age") {
            return `age-${item.age_state}`;
        }
        return `fill-${item.fill_state}`;
    }

    onColorByChange(ev) {
        this.state.colorBy = ev.target.value === "age" ? "age" : "fill";
    }

    /** La case du rayonnage, grisée avec toutes ses positions. */
    rackTileClass(tile, view) {
        const classes = ["wms-rack-tile", this.colourClass(tile)];
        if (this.isRackGrayed(tile, view)) {
            classes.push("grayed-out");
        }
        return classes.join(" ");
    }

    /**
     * Un rayonnage n'est grisé que quand aucune de ses positions ne porte le
     * stock filtré.
     */
    isRackGrayed(tile, view) {
        const grayed = view.grayed;
        return Boolean(grayed.size) && tile.location_ids.every((id) => grayed.has(id));
    }

    /** Case d'une position : sa couleur, la recherche et les filtres. */
    positionClass(position, view) {
        const classes = ["wms-position-cell", this.colourClass(position)];
        if (view.highlighted.has(position.location_id)) {
            classes.push("highlighted");
        }
        if (view.grayed.has(position.location_id)) {
            classes.push("grayed-out");
        }
        return classes.join(" ");
    }

    /** Place de la position dans le bloc : un niveau par colonne, une profondeur par ligne. */
    positionStyle(position) {
        return `grid-column:${position.level_index + 1};grid-row:${position.depth_index + 1};`;
    }

    /**
     * Colonnes et lignes du bloc d'un rayonnage : 12 × 10 px par position,
     * et plus quand la case l'exige (cible tactile d'un téléphone).
     */
    rackPositionsStyle(tile) {
        return (
            `grid-template-columns:repeat(${tile.levels.length}, minmax(12px, auto));` +
            `grid-template-rows:repeat(${tile.depth_count}, minmax(10px, auto));`
        );
    }

    /**
     * Libellé porté par la case pour un lecteur d'écran, et en infobulle :
     * le rayonnage ou la position, et son taux de remplissage, ce que la
     * couleur seule ne dit pas. Un seul « % » : la substitution par clés
     * (`sprintf` de web) ne réduit pas « %% », qui s'affichait tel quel.
     */
    cellAriaLabel(entry) {
        if (this.state.colorBy === "age") {
            // En mode âge, la couleur dit l'âge : le libellé le dit aussi.
            const item = this.state.ageLegend.find((l) => l.state === entry.age_state);
            return `${entry.name}, ${item ? item.label : ""}`;
        }
        return _t("%(name)s, %(fill)s%", {
            name: entry.name,
            fill: entry.fill_percent,
        });
    }
}

registry
    .category("actions")
    .add("wms_warehouse_map", WarehouseMap);
