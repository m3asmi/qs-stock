Initial Stock Import
====================

.. |badge1| image:: https://img.shields.io/badge/maturity-Beta-yellow.png
    :target: https://odoo-community.org/page/development-status
    :alt: Beta
.. |badge2| image:: https://img.shields.io/badge/licence-LGPL--3-blue.svg
    :target: http://www.gnu.org/licenses/lgpl-3.0-standalone.html
    :alt: License: LGPL-3

|badge1| |badge2|

Reprise du stock à la mise en service (décision de Rachid du 9 octobre 2026) :
les palettes déjà présentes dans l'entrepôt sont chargées depuis un fichier, une
ligne par palette, et naissent rangées à leur emplacement avec leur date d'entrée
réelle. Aucun module n'en dépend, mais il reste installé après la mise en
service : le désinstaller supprimerait les imports confirmés, qui sont la trace
du stock d'ouverture (qui l'a chargé, quand, le fichier d'origine, les palettes
créées).

Menu : Inventaire > Opérations > Ajustements > Stock initial (responsables de
stock seulement).

Le fichier
----------

Excel (.xlsx) ou CSV, lu par le lecteur du listing de réception
(``wms_reception_listing``) : mêmes bornes de taille, de lignes, de colonnes, de
cellule et d'archive, mêmes conversions de nombres et de dates, colonnes dans
n'importe quel ordre, en-têtes reconnus sans tenir compte de la casse ni des
séparateurs.

- Obligatoires : Client (code client, sinon nom exact), Article (référence
  interne ou code-barres), Emplacement (code-barres, sinon nom complet, sinon
  nom), Cartons, Quantité (dans l'unité de l'article), Date d'entrée.
- Facultatives : Lot, DLC, Valeur déclarée, Référence palette du client, Format
  palette.
- Format palette : le nom d'un format de palette actif, sans tenir compte de la
  casse, des accents ni des espaces, dans la langue de l'utilisateur ou en
  anglais. La ligne est qualifiée avec ce format (capacité, places libres, refus
  du format par la catégorie de stockage de l'emplacement) et sa palette est
  créée avec lui. Un format inconnu ou ambigu rejette la ligne, qui se corrige
  dans l'onglet « Lignes à corriger ». Colonne absente ou cellule vide : palette
  Euro.

Le contrôle
-----------

Chaque ligne est qualifiée avant toute création, dans l'ordre du fichier. Les
motifs portent les préfixes du listing (``missing:``, ``duplicate:``,
``unknown_product:``, ``inconsistent:``), que l'écran montre comme le listing,
traduits (« Donnée manquante : », « Doublon : », « Article inconnu : »,
« Incohérence : ») :

- valeur obligatoire absente ou invalide ; cellule illisible (nombre ou date),
  même facultative : la ligne reste rejetée tant que la valeur n'a pas été
  récrite, jamais remplacée par un zéro ou un vide ; lot absent pour un article
  suivi par lot, DLC absente pour un article à date d'expiration ; plus d'une
  unité pour un article suivi par numéro de série ;
- client, article ou emplacement inconnu ou ambigu ; emplacement qui n'est pas
  une alvéole de stockage interne (celles que propose le moteur
  d'emplacement) ; article non stockable ;
- article sans catégorie sanitaire active : la règle de zone ne peut pas être
  vérifiée, la ligne est refusée (avec ``wms_onssa_ma``, cela ne concerne qu'un
  article dont la catégorie a été vidée ou archivée après sa création) ;
- quantité différente du nombre de cartons : une palette compte son stock en
  cartons, une unité par carton (en dessous elle naîtrait entamée, au-dessus son
  reste serait faux dès la première sortie) ;
- date d'entrée future, ou postérieure à la date de l'import ;
- numéro de série déjà porté par une ligne précédente du fichier, ou déjà en
  stock (quant positif de cet article et de ce numéro dans un emplacement
  interne de la société) ;
- doublon : même référence palette du client dans le fichier ou sur une palette
  existante, comparée sans les espaces qui l'entourent ni la casse (elle est
  gardée sans ces espaces, sur la ligne corrigée comme sur la palette) ; sans
  référence, même client, article, lot, emplacement et date
  d'entrée qu'une ligne précédente du fichier, ou qu'une palette en stock entrée
  à n'importe quelle heure de ce jour-là, jour compté dans le fuseau horaire de
  l'utilisateur qui importe (deux palettes réelles identiques reçoivent chacune
  leur référence) ;
- emplacement interdit à l'article par la règle de zone (``wms_zone_constraint``,
  sur l'emplacement et sur sa zone) ; emplacement dont la catégorie de stockage
  refuse le format de palette, ou plein, selon les règles de capacité du moteur
  d'emplacement, en comptant les lignes du fichier déjà acceptées : leurs
  palettes, leur quantité et leur poids.

Une ligne dont la DLC diffère de celle du lot existant qu'elle nomme est
acceptée avec un avertissement, dans la colonne « Avertissement » : le lot garde sa DLC,
et la palette la porte aussi (la sortie FEFO lit celle du lot) ; la date du
fichier n'est pas appliquée. Un lot existant sans DLC n'est pas modifié, et la
palette porte la date du fichier.

Les lignes rejetées se corrigent dans l'onglet « Lignes à corriger », puis
« Requalifier les lignes corrigées » requalifie tout le fichier. Rien n'est créé
tant qu'une ligne est rejetée.

La confirmation
---------------

La confirmation requalifie tout le fichier (le stock a pu changer), puis crée,
par ligne : une palette numérotée par sa séquence, propriétaire et article posés
à la création, date de réception = date d'entrée (à midi UTC, pour rester le
même jour en UTC et dans le fuseau de clôture) ; son colis, au nom de la
palette ; son stock dans ce colis, avec propriétaire et, pour un article suivi,
lot, par un mouvement d'inventaire terminé dont la référence est celle de
l'import. Le stock porte aussi la date d'entrée (date d'entrée du quant, lue par
le FIFO et le plan d'entrepôt). La palette est rangée à la fin. Tout ou rien :
une erreur annule toutes les créations.

Droits : responsables de stock seulement. L'import garde qui l'a chargé et
confirmé, quand, le fichier d'origine et les palettes créées ; confirmé, il ne
se supprime plus. Son état et sa trace, comme l'import, le rang, l'état, la
qualification et la palette de ses lignes, ne s'écrivent que par ses propres
étapes, ni directement ni par une valeur par défaut du contexte ; seules les
valeurs du fichier d'une ligne rejetée se corrigent, et une ligne importée ne
change plus. Aucune valeur par défaut du contexte de l'appelant n'atteint ce que
la confirmation crée.

Aucune réception, aucun transfert, aucune étiquette à la confirmation. Le bouton
« Imprimer les étiquettes des palettes » les imprime à la demande, dans l'ordre
de rangement (la plus profonde d'abord) : chaque palette porte son étiquette avant
sa première sortie.

L'entreposage est facturé selon les règles normales à partir de la date
d'entrée. La couverture du risque n'est jamais facturée pour une palette
importée : elle l'a été par l'ancien système (décision de Rachid du 9 octobre
2026), et la palette naît avec sa couverture marquée comme déjà facturée, sans
ligne de facture Odoo (capacité de reprise de ``wms_3pl_billing``). Conséquence :
comme toute palette dont la couverture est facturée, une palette importée ne se
supprime plus, et sa valeur ne se corrige que par un profil habilité aux tarifs.
