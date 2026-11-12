// Copyright 2026 Qamar Soft — LGPL-3.0
// Scanner l'étiquette d'une palette sur la fiche mobile ouvre sa ligne de
// contrôle (tâche 523). Odoo 20.0 n'a plus de widget de scan pour les
// formulaires : le BarcodePlugin du module barcodes émet « barcode_scanned »
// quand le lecteur tape hors de tout champ ; ce widget l'écoute tant qu'il est
// monté. Rien n'est écrit sur la fiche : le serveur cherche la ligne et refuse,
// avec le message habituel, une palette d'une autre fiche ou un code inconnu.
import { Component, usePlugin, useProps } from "@odoo/owl";
import { BarcodePlugin } from "@barcodes/barcode_plugin";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useBus, useService } from "@web/core/utils/hooks";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

export class PalletScanWidget extends Component {
    static template = "wms_reception_control.PalletScanWidget";
    props = useProps(standardWidgetProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.scanning = false;
        const barcode = usePlugin(BarcodePlugin);
        // useBus : abonné au montage, désabonné au démontage.
        useBus(barcode.bus, "barcode_scanned", (ev) => this.onScan(ev.detail.barcode));
    }

    async onScan(code) {
        const { record } = this.props;
        // Un scan arrivé pendant l'appel précédent est ignoré : un double scan
        // n'ouvre pas deux fois la ligne. Un scan fait pendant qu'une boîte de
        // dialogue couvre la fiche (ligne en saisie, recherche, refus) est
        // ignoré aussi : changer de page perdrait sa saisie. Le service des
        // dialogues pose la classe modal-open sur le body tant qu'une boîte
        // est ouverte et la retire à la fermeture de la dernière
        // (web/static/src/core/dialog/dialog_plugin.js, DialogPlugin.add).
        // Chaque scan ignoré le dit (tâche 525) : sans message, le contrôleur
        // croirait le lecteur en panne.
        let ignored = "";
        if (this.scanning) {
            ignored = _t("The previous scan is still being processed.");
        } else if (!record.resId) {
            ignored = _t("Save the sheet before scanning a pallet.");
        } else if (document.body.classList.contains("modal-open")) {
            ignored = _t("Close the open dialog before scanning a pallet.");
        }
        if (ignored) {
            this.notification.add(ignored, { type: "warning" });
            return;
        }
        this.scanning = true;
        try {
            // Le serveur ne voit que la fiche enregistrée : une palette ajoutée
            // à l'écran (liste éditable) serait refusée comme absente. Une
            // fiche aux changements non enregistrés est donc d'abord
            // enregistrée, par l'enregistrement habituel de l'utilisateur,
            // pour que ses lignes en attente soient trouvées. Un
            // enregistrement refusé s'arrête là : le formulaire signale
            // lui-même le champ invalide.
            if ((await record.isDirty()) && (await record.save()) === false) {
                return;
            }
            // Une erreur du serveur (UserError) remonte au service d'erreurs,
            // qui l'affiche dans la boîte de dialogue habituelle.
            const action = await this.orm.call(
                record.resModel,
                "action_open_scanned_pallet",
                [[record.resId], code]
            );
            await this.action.doAction(action);
        } finally {
            this.scanning = false;
        }
    }
}

registry.category("view_widgets").add("wms_reception_pallet_scan", {
    component: PalletScanWidget,
});
