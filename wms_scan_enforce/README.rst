Scan Enforce
============

.. |badge1| image:: https://img.shields.io/badge/maturity-Beta-yellow.png
    :target: https://odoo-community.org/page/development-status
    :alt: Beta
.. |badge2| image:: https://img.shields.io/badge/licence-AGPL--3-blue.svg
    :target: http://www.gnu.org/licenses/agpl-3.0-standalone.html
    :alt: License: AGPL-3

|badge1| |badge2|

Scan bloquant à la sortie et contrôle au chargement : comparaison sur six
dimensions avec la demande de sortie, bon de livraison non validable sur écart
non traité, et relevé quotidien des sorties bloquées faute de scan.

Le bouton « Comparer à la demande client » du bon de sortie refait la
comparaison. S'il reste un écart à traiter, il ouvre la liste des écarts du
bon ; sinon (aucun écart, ou tous corrigés ou acceptés), le bon reste affiché
avec « Aucun écart à traiter entre la demande … et le chargement de … »
(recette client du 29 octobre 2026).

Sur une sortie d'une société 3PL, la demande non préparée part au reliquat à la
validation, sans assistant (``wms_outbound_request``) : ce manque n'est pas un
écart, ni de quantité ni de palettes, et une ligne dont rien n'est chargé
attend entière au reliquat. Un chargement qui diffère de la préparation reste
un écart : plus que la demande, un autre lot, une autre DLC, une autre
palette. Un manque abandonné (type « Jamais de reliquat », « Pas de
reliquat ») reste un écart de quantité (CDC v3 §7.2, décision du client du
17 novembre 2026 ; ``tests/test_outbound_auto_backorder.py``).

Le reliquat d'une telle sortie se compare lui aussi, aux mêmes règles, au reste
de la demande : pour chaque ligne, la quantité demandée moins ce que les bons
précédents de la chaîne des reliquats ont livré, rien pour une ligne dont un bon
précédent a abandonné le reste (« Pas de reliquat ») ou dont il n'avait plus de
mouvement ; son propre manque part à son tour au reliquat. Un mouvement du
reliquat ne revient qu'à une ligne qui lui doit encore ; une ligne qui lui doit
encore sans mouvement manque au chargement. Ce qui part au reliquat se compte
ligne par ligne : le reliquat d'une ligne ne couvre jamais le manque accepté
d'une autre ligne du même article.
Une palette au-delà de la proposition de la ligne y reste un écart ; une
palette de moins ne l'est pas quand le reliquat charge tout le reste dû ou
qu'un nouveau reliquat reprend son manque, elle l'est quand ce manque est
abandonné. Une copie du bon, ou un reliquat hors société 3PL, n'est pas comparé
(décision du 17 novembre 2026).

Sur une sortie armée d'une société 3PL, le bouton « + N » d'une carte de
mouvement en attente ne compte que les lignes de la palette de l'écran : s'il
n'a rien à compter (pas de palette lue, palette déjà comptée), il refuse et ne
compte rien ; une palette réservée ne sort plus sans avoir été lue (sonde du
29 octobre 2026). Il compte toute la palette lue, même quand la réservation
n'en mettait qu'une partie sur la sortie : une palette entière part entière
(règle de Rachid du 2 novembre 2026 ; test
``test_plus_n_counts_only_the_scanned_pallet`` de
``tests/test_plus_n_pallet_scan.py`` : 40 cartons comptés sur une palette où la
réservation n'en mettait que 20). Ailleurs, il compte comme dans
``stock_barcodes``.

Sur la même sortie, une palette ne sort que lue d'un code, comme au rangement
(décision du 30 octobre 2026) : choisie à la main en saisie manuelle, la
confirmation la refuse, « + N » ne la compte pas, et rien n'est écrit. Un scan
fait en saisie manuelle ne vaut pas lecture. L'écran d'un lot de transferts
(``stock_barcodes_picking_batch``) suit les sorties de son lot.

L'écran lit une palette par le nom de son colis ou par son code-barres
(``wms.pallet.barcode``), quand le code lu ne nomme aucun colis, comme colis
pris et, au rangement d'une réception, comme colis de destination : un
code-barres tapé à la création ou un colis renommé ensuite n'empêchent plus le
scan. La palette se cherche dans les sociétés de l'utilisateur, et les règles
qui suivent sont celles du nom du colis (tâche 444, 4 novembre 2026).

À la sortie d'un client (le client du bon, sinon son destinataire, par son
entité commerciale), la palette d'un autre client est refusée dès le scan,
puis à la confirmation, quel que soit le motif saisi ; le message nomme les
deux clients. Une autre palette du même client que celle réservée demande
toujours un motif.

La quantité d'une palette scannée est proposée, jamais prise : l'écran attend
la confirmation, et une quantité tapée la remplace (recette du 29 octobre
2026). À la sortie, une palette réservée par le bon est proposée entière quand
aucune part n'en est déjà scannée, qu'aucun de ses cartons n'est réservé par un
autre bon, et que les palettes réservées de l'article tiennent toutes entières
dans ce qui reste à prendre, des cartons en vrac réservés à côté ou non :
l'écran ouvert a remis la réservation à zéro, et une palette qui doit être
entamée ne se reconnaît plus ; elle se tape. Cette palette entière n'attend
pas « Enregistrer » : son scan la compte aussitôt, et l'écran passe à la
suivante (décision de Rachid du 2 novembre 2026, exception à la règle du
29 octobre pour la sortie seulement). Une palette entamée demande toujours sa
quantité, une palette choisie à la main est toujours refusée, « Valider » et sa
confirmation ne changent pas, et un groupe qui confirme seul ne reçoit toujours
aucune proposition. Une confirmation refusée laisse la palette proposée à
l'écran. Au rangement
d'une réception contrôlée (``wms_reception_control``), la palette lue remplit
l'article de sa ligne de fiche, et son lot quand la palette n'en a qu'un :
l'écran passe à l'emplacement, qui reste à scanner, jamais repris de la fiche
(décision de Rachid du 12 novembre 2026). À cette étape, le code de l'article
ou du lot déjà à l'écran est accepté sans rien changer ni sonner, l'habitude
du guide ; tout autre code est refusé comme avant. Une autre palette lue sans
enregistrer celle remplie efface l'article, le lot et la quantité remplis, et
l'écran suit la nouvelle palette comme avant. Une palette de plusieurs lots garde
l'étape du lot, une palette de plusieurs articles celle de l'article, une
palette sans ligne de fiche ne remplit rien. La palette, l'article et le lot à
l'écran, l'écran propose la quantité de la fiche de contrôle, celle que la
validation écrira ; sans fiche, hors fiche ou déjà scannée en partie, la
palette n'a pas de proposition. Sur cette quantité intacte, le scan de
l'emplacement que la fiche retient, ou que l'écran propose
(``wms_scan_suggestion``), enregistre la ligne sans « Enregistrer », preuve du
rangement comprise, et l'écran attend la palette suivante (décision de Rachid
du 12 novembre 2026, autre exception à la règle du 29 octobre). Un autre
emplacement, une quantité changée, la saisie manuelle, un emplacement choisi
dans la liste ou la proposition prise par son bouton attendent toujours
« Enregistrer ». Cet enregistrement suit le chemin d'« Enregistrer » : un refus
(niveau du plan plein, position prise) s'affiche et sonne de même, une seule
erreur, et la ligne n'est pas enregistrée. Une proposition ne survit pas à sa
palette : la
palette, l'article ou le lot de l'écran changés (scan, champ vidé, saisie
manuelle), la quantité encore proposée devient celle que l'écran propose pour
ce qu'il montre, 0 s'il n'en propose pas ; une quantité tapée reste, sauf au
scan d'une palette qui a sa propre proposition. À la sortie, un lot vidé ou un
autre lot que celui de la palette n'a pas de proposition. À la réception, un
lot tapé à la main remplace le lot lu : celui de ce nom pour l'article, sinon
un nouveau, créé à la confirmation.

Au rangement, le même « Scan bloquant », coché à la main sur un type
d'opération interne, refuse la validation tant que chaque ligne n'a pas sa
palette scannée puis son emplacement de destination scanné sur l'écran de scan
(groupe d'options « INT » de ``stock_barcodes``). Une ligne sans palette, ou
dont l'emplacement ou la palette a changé depuis le scan, est refusée. Avec
``wms_scan_suggestion``, un libellé de niveau scanné, la position que la
confirmation choisit à nouveau dans ce niveau, ou la proposition prise valent
le scan de la position retenue (crochet ``_wms_note_scanned_destination`` de
l'écran, appelé par ce module, qui dépend de celui-ci).

La même règle vaut sur un type de réception armé à la main : en réception en
une étape, la palette est rangée sur la réception même. La palette y est le
colis de destination de la ligne (elle n'a pas encore de stock), lu par
l'option « colis de destination » (``result_package_id``) de l'écran ;
l'emplacement de destination doit aussi y être scanné.

Le rangement est jugé sur les lignes finales, après toutes les surcharges de
la validation (``_pre_action_done_hook``) : avec ``wms_reception_control``, la
ligne de chaque palette prend l'emplacement validé sur la fiche de contrôle, et
c'est là que la palette doit avoir été scannée. Une réception sans listing n'a
de colis qu'à la validation : sa palette, qui ne peut pas être scannée avant,
est exemptée. Seule l'est la ligne dont le colis, celui d'une palette, n'existait
pas quand la validation a commencé ; la note des colis existants est gardée côté
serveur, jamais lue dans le contexte. Une réception annoncée, dont les palettes
ont leur colis dès la confirmation du listing, reste soumise au scan. À la
réception, un mouvement sans ligne ne reçoit rien et n'est pas refusé.

Le module dépend de ``wms_reception_control`` (03/11/2026, scan de cohabitation
d'l10n_ma) : il étend avec ``super()`` ``_wms_scanned_destination`` et
``_wms_align_expected_moves_on_control``, que ``wms_reception_control`` définit
sans ``super()``. Sans cette dépendance, ``wms_reception_control`` installé après
posait ses définitions au-dessus : le refus d'une palette non prouvée à
l'emplacement de sa fiche sautait, et l'emplacement scanné n'était plus lu
(``tests/test_reception_control_chain.py``).

Sur une réception avec listing, une palette annoncée n'est jamais exemptée.
Une palette en plus du listing, dont le colis naît à la validation, l'est aussi
(décision du 17 octobre 2026), mais seulement si aucune palette annoncée du
même article n'est comptée en deçà de son annonce, à zéro compris (décision du
18 octobre 2026, « Dispense limitée ») : ses marchandises ont pu passer sur la
palette en plus. Annonce et comptage se lisent comme l'écart de la fiche de
contrôle : cartons du listing contre cartons comptés, palette par palette.
Sinon, la validation sans le scan de la palette en plus est refusée au
magasinier, en nommant l'article et la palette annoncée comptée en deçà ; un
responsable de stock valide comme avant. Le même jour, seul un responsable de
stock peut mettre les marchandises d'une palette annoncée sur une autre palette
(``wms_reception_control``). Une réception sans listing est inchangée.

Une réception sans listing comptée en moins se valide en deux temps (assistant de
reliquat) : au second, le colis de la palette existe déjà et n'est plus exempté.
L'opérateur scanne alors la palette à l'emplacement de la fiche, puis valide.

Un bon dont le type exige le scan (sortie, rangement ou réception) ne passe pas
sur un type d'opération qui ne l'exige pas : seul un responsable du stock, qui
peut déjà décocher « Scan bloquant » sur le type, le peut. Entre deux types
armés, ou vers un type armé, le changement reste libre.

Dans l'application Code-barres, l'écran de scan ne s'ouvre que sur un bon
(recette client du 29 octobre 2026). Sur un type armé d'une société 3PL, l'icône
code-barres de la carte du type ouvre la liste des opérations prêtes de ce type
(celle de ``stock_barcodes``, filtre « Prêt »), dont chaque carte ouvre l'écran
de scan de son bon ; l'icône du bandeau de cette liste, qui ouvrait un écran
rattaché à aucun bon, affiche « Ouvrez une opération de la liste pour la
scanner. ». Un type interne ou de réception d'une société 3PL dont le groupe
d'options est guidé (« Mode » : « Guidé ») fait de même, armé ou non, et le
bouton « Nouveau » de sa carte est caché. Sur un autre type non armé, hors
société 3PL, et pour l'inventaire, l'écran d'OCA reste.

Sur un écran armé, le code-barres d'un emplacement interne lu à une étape qui ne
lit pas d'emplacement (signalement du 13 novembre 2026) ne reçoit plus le
« Barcode not found » d'OCA : l'emplacement de prise, celui de l'écran ou de la
palette à l'écran, est confirmé avec le son du succès sans rien changer
(« Emplacement … confirmé : scannez … »), un autre est refusé en nommant
l'emplacement de prise et ce que l'étape lit ; une étape qui lit un emplacement,
un écran non armé et le nom d'un emplacement gardent leur réponse.

La marque « scannée » d'une ligne de mouvement (``barcode_scanned``, ou l'état
« Done forced ») ne se pose que par l'écran de scan (4 novembre 2026) : un
utilisateur, responsable du stock compris, qui l'écrit ou crée une ligne
marquée par le serveur est refusé, sinon la règle « une palette ne sort que
scannée » se contournerait. Le code en sudo la pose comme avant ; retirer la
marque reste libre. Sur une sortie armée, « terminée » sur une ligne non
scannée, ou sur une carte sans ligne, et « Forcer » quand il finirait une ligne
non scannée, sont refusés à l'utilisateur du stock, qui scanne ; le responsable
du stock les garde, en validation forcée notée au bon (qui, article, lot,
palette, quantité). Une ligne déjà finie par un responsable compte comme
scannée. Une carte montée sur les lignes ou mouvements d'un autre bon que ceux
de son écran est refusée à tous.

Une marque ne vaut un scan, à la validation d'une sortie armée, que prise sur ce
bon pendant qu'il était armé, ou sur le bon dont il est le reliquat d'Odoo, armé
lui aussi (tâche 462) : la ligne garde le bon de sa marque (« Marque de scan
prise sur »). Une ligne ou un mouvement déplacé hors de l'écran vers un autre
bon, ou une marque prise sur un bon armé seulement ensuite, n'est pas refusé à
l'écriture : la ligne reste à scanner, et la validation la refuse. « terminée »
sur une telle ligne suit la règle du responsable ci-dessus, et une ligne dont
la palette, le lot, l'article ou la quantité prélevée change pendant que son
bon n'est pas armé garde sa marque, mais plus le bon de sa marque.

« Scanner indisponible » (6 novembre 2026) se déclare, avec un motif, sur un
rangement ou une réception en une étape armés d'une société 3PL : la palette et
l'emplacement saisis à la main y comptent alors comme scannés, et le motif, son
auteur et l'heure restent sur le bon. Sur une sortie, le bouton n'apparaît pas
et la déclaration est refusée, même à un responsable du stock : le scan de
sortie reste exigé, et seul un responsable du stock force les lignes non
scannées, comme ci-dessus.

Au téléphone, l'écran de scan des transferts tient dans la largeur (recette du
29 octobre 2026) : la photo de l'article ne s'affiche que s'il en a une ; une
petite corbeille vide le colis, l'article ou le lot, celles de l'article et du
lot au bout de la ligne de leur champ, et remet à zéro la carte « à faire » ;
les quantités perdent leurs zéros de fin (10, et non 10,00 ; une fraction
garde ses décimales), l'unité restant séparée du nombre (« 0 / 60 Uni ») ;
chaque bouton du
bas porte un libellé court, « Valider » pour le transfert, « Enregistrer »
pour la ligne lue. La carte des mouvements en attente lit « 0 / 60 Uni » sur
une ligne, le bouton de la carte « à faire » « Remettre en attente », et le
bouton de création de lot reste au bout du champ du lot. Affichage seul : ni
quantité, ni précision, ni action ne change.

L'écran est dense au téléphone (revue mobile du 2 novembre 2026, décision de
Rachid « tout, bandeau compris ») : à 360 et 412 px, le lot, la quantité et la
barre du bas se voient sans défiler. Marges de 8 px au bord et de 6 px entre
les blocs, l'icône d'un champ à gauche de sa valeur, aucune commande (bouton, champ,
scan) sous 48 px, chaque texte à 4,5:1 au moins. La barre du bas reste collée en bas de
l'écran sans couvrir la case de quantité : les trois boutons de la ligne à faire
(reliquat, attente) tiennent sur une rangée. La bande violette passe d'environ 200 px à une centaine : retour,
transfert, bouton caméra (l'icône seule) et cadenas sur une ligne, le client
sur la suivante, l'étape ou le refus sur une seule ligne, tronquée ; un
toucher l'affiche en entier, un second le replie, et un nouveau message repart
replié. Ce message est une aide de lecture, pas une commande : sa zone de
toucher fait au moins 24 px de haut (WCAG 2.5.8, niveau AA), sans changer la
mise en page. Le colis
pris a sa propre ligne et son nom entier, à la ligne s'il est long ; la
destination et ses boutons suivent. Le transfert, le client et le colis pris
restent des liens qui ouvrent leur fiche, de 48 px au moins au téléphone, même
pour un nom court ; en saisie manuelle, le bouton qui ouvre le colis choisi fait
aussi 48 px de large (24 px avant, rejeu du 3 novembre 2026). Le volet de scan
ne défile pas sur le côté, avant tout article, avec un article posé et sa
quantité à saisir, et en saisie manuelle (7 px avant, rejeu du 3 novembre 2026).
Au-dessus de 768 px, seules la bande, le bloc colis et la barre collée
changent. Héritage de vue et feuille de style de ce module :
``stock_barcodes`` n'est pas modifié.

Le colis pris perd la classe ``h5`` de ``stock_barcodes`` (rejeu du 3 novembre
2026, PAL-00008) : sous 768 px, le cœur défait tout titre d'une case de
formulaire (``all: unset``), ce qui battait la règle de la ligne du colis et
laissait un nom court à côté des boutons. Le colis de destination la perd
aussi : en saisie manuelle, il prenait la largeur de sa case de saisie, ses
boutons passaient sur une troisième rangée et la quantité sous la barre du bas
à 360 px (3 novembre 2026). Au PC, les classes ``wms_scan_pack_source`` et
``wms_scan_pack_result`` leur rendent l'allure du titre. Un nom long de l'un ou de
l'autre passe à la ligne au lieu de finir en points. La largeur du colis compte
la marge de 1 % que ``stock_barcodes`` pose devant lui : son icône reste à sa
gauche au téléphone.

L'en-tête de l'écran dit en français ce qu'il reste à faire : les options de
scan des sorties, des entrées et des transferts internes de ``stock_barcodes``
portent le vocabulaire du groupe « Réception rangée » (« Scanner Palette »),
et une étape où rien ne se scanne, comme la quantité, demande « Saisir
Quantité » au lieu d'un « Scanner » sans suite. Une base installée reçoit ces
noms par la migration 20.0.2.4.0, qui garde un nom changé à la main.

Les autres groupes de ``stock_barcodes`` suivent (recette client du 29 octobre
2026, où l'en-tête disait « Scanner Location ») : inventaire, opération
(l'écran d'un bon dont le type n'a pas de groupe) et relocation, avec
« Origine » et « Destination », « Emplacement » pour un écran à un seul
emplacement, et « Palette de destination » pour le colis de destination de la
relocation, dont l'écran lit aussi la palette. Aucune option de
``stock_barcodes`` ne garde un nom anglais d'OCA ; « Lot » reste « Lot ». Une
base installée reçoit ces noms par la migration 20.0.2.5.0, qui garde aussi un
nom changé à la main.

Au transfert interne (transfert correctif, réorganisation, levée de
quarantaine), une palette à plusieurs lots se déplace entière : palette, puis
destination, puis confirmation, chaque lot sur sa ligne réservée, la palette
dans son colis (ligne 134 de la liste client). Sans cadenas, son scan la pose
comme colis de destination quand elle part entière.

Une palette se déplace aussi sans transfert prévu (tâche 546, décision de
Rachid du 12 novembre 2026 : chambre de préparation, palette entamée, zone
relais). L'entrée « Déplacer une palette » du menu de l'application
Code-barres, après « Picking INTERNAL », ouvre l'écran de scan des transferts
sans bon, au groupe d'options « Déplacement de palette » : palette, puis
destination (un emplacement interne de l'entrepôt de la palette, ou
l'étiquette d'un niveau du plan, résolue comme au rangement), puis
« Enregistrer ». L'enregistrement crée un transfert interne de la palette
entière, colis qu'elle contient compris (refus et réservation jugés sur eux
aussi), chaque lot et son propriétaire sur sa ligne, sur le type interne de
l'entrepôt, comme « Ajouter des colis entiers » au bureau, et le valide : les
gardes d'un transfert du bureau le jugent (zones sanitaires, quarantaine, zone
réservée à un client, palier d'approbation, scan bloquant du type interne). Un
refus annule le transfert et s'affiche sur l'écran ; une palette réservée sur
un autre transfert est refusée en nommant ce transfert, une palette vide ou
d'une autre société aussi. Sur un type interne à « Scan bloquant », la palette
et la destination doivent être scannées, pas tapées. L'entrée n'ouvre l'écran
qu'à qui peut créer un transfert ; les transferts internes prévus ne changent
pas.

Sur un transfert interne, armé ou non, une palette que le transfert prévoit
entière s'enregistre dès le scan de sa destination (emplacement, ou libellé de
niveau avec ``wms_scan_suggestion``), sans « Enregistrer », comme la sortie
compte une palette entière à son scan (décision du 12 novembre 2026) : sur un
type armé, la palette et la destination scannées sont notées sur ses lignes ;
l'écran attend la palette suivante. Le scan d'un libellé de niveau est un scan
de la destination : il enregistre la palette de la même façon. Un seul son part : la cloche, ou l'erreur d'un refus.
L'enregistrement passe par le chemin d'« Enregistrer » : une garde qui
refuserait « Enregistrer » refuse de même, avec le même message, et rien n'est
pris. Attendent « Enregistrer » : une palette que le transfert ne prend qu'en
partie, qui tient moins que ce qu'il prévoit ou qu'un autre bon réserve aussi,
une quantité changée, une destination tapée, choisie dans la liste ou
reprise de la proposition, un scan en saisie manuelle, et la même destination
scannée de nouveau après un refus. Ici comme à la réception contrôlée, une
destination que ``wms_scan_suggestion`` signale au-delà de sa capacité attend
aussi « Enregistrer » : l'avertissement s'affiche avant que la ligne ne parte,
le dépassement restant possible (décision du 11 octobre 2026). Sur un type
interne armé, la destination scannée qui est l'emplacement d'où l'on prend
(celui de la palette à l'écran, sinon celui de l'écran) est refusée : rien
n'est enregistré, la destination d'avant reste, l'écran reste à l'étape de la
destination, et l'erreur sonne.

Limites
-------

La palette ne se prend entière au transfert interne que si le scan correspond
exactement à ses lignes réservées : un seul mouvement, celui de la ligne
guidée, chaque ligne avec la palette pour colis de destination, et la
destination de l'écran vide ou la palette elle-même. Dans tout autre cas,
l'écran revient au comportement d'avant : ses lots se prennent un à un, le
lot saisi à la main. Deux cas en sont exclus par décision du pilote du
2 novembre 2026 :

- un transfert fait à la main avec un mouvement par lot (l'écran guidé ne
  traite qu'un mouvement à la fois) ; aucun flux de ce dépôt n'en crée ;
- dans une réorganisation de plusieurs palettes du même article, une palette
  scannée hors de la ligne guidée : scanner celle que l'écran guide.

Un autre colis de destination, verrouillé ou choisi, reconditionne la palette :
ses lots se prennent un à un. Une palette dont un lot n'est réservé qu'en
partie sur elle n'est prise entière ni au transfert interne ni à la sortie.

Configuration
-------------

Type d'opération, case « Scan bloquant » : armée d'office sur les types de
sortie ; sur le type de rangement (interne), à cocher par la couche du client,
avec le groupe d'options « INT » comme écran de scan. Sur un type de
réception, à cocher par la couche du client avec le groupe d'options
« Réception rangée » de ce module (palette, article et lot, emplacement,
quantité, confirmation par le magasinier), qu'aucun type ne reçoit d'office :
le groupe « IN » de ``stock_barcodes`` ne lit aucun colis, et son option
d'emplacement de destination, à l'étape 1 quand toutes ses options requises
sont à l'étape 0, n'est jamais proposée au scan.

Type de sortie, case « Contrôle de la sortie » (société 3PL, scan bloquant) :
un bon dont chaque ligne est scannée attend « Contrôlé », par un détenteur de
« Écart de chargement : accepter » qui n'en a scanné aucune ligne (champ
« Scanné par » du bon, jamais vidé) ; la validation le refuse sinon. Toute ligne créée,
modifiée ou supprimée après le contrôle l'annule. Filtre « À contrôler ».

Inventaire > Configuration > Paramètres, bloc « Opérations » :

``wms_scan_enforce.unscanned_recipient_ids``
    Destinataires du relevé quotidien des sorties bloquées faute de scan
    (tâche planifiée « Relevé des sorties bloquées faute de scan »).
    Paramètre système (``ir.config_parameter``) qui contient des ids
    ``res.partner`` séparés par des virgules ; la vérification de mise en
    service lit cette clé telle quelle.

    - Seuls les contacts d'utilisateurs internes actifs sont acceptés : un
      contact sans utilisateur, un contact du portail, ou un contact qu'un
      utilisateur du portail partage avec un utilisateur interne est refusé à
      l'enregistrement, et écarté, avec un avertissement au journal, s'il
      figure dans la valeur enregistrée.
    - Vide, ou sans contact valable : le relevé part aux membres du groupe
      « Coordinateur logistique » dotés d'une adresse, à défaut au contact de
      la société.
    - Aucune valeur par défaut : à renseigner à la mise en service.
