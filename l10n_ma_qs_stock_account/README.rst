==============================
Maroc - Stock valorisé au CGNC
==============================

Stock valorisé des sociétés au plan comptable marocain (``chart_template`` ``ma`` ; un plan
personnalisé n'est pas couvert) : comptes du CGNC par famille, méthode de coût, inventaire détaillé de
clôture (CGI 2026, article 145-II) et candidats à dépréciation. La valorisation périodique et la
clôture de stock restent celles d'Odoo (tâche 1 de ``tasks/FEAT-20-stock-valorise-ma.md``), à une
exception près : pour une société dont aucun article stocké, archivé compris, n'est valorisé en
permanent (valorisation de sa catégorie, sinon celle de la société), la clôture ne fait pas le
virement « continental » d'Odoo, qui porterait la variation de 6114 / 61241 vers le compte de charge
6111 / 61211 à partir de la deuxième clôture ; la variation reste en 6114 / 6124x (CGNC). Une
catégorie ou une valeur par défaut en permanent sans article n'y change rien. Une société mixte (au
moins un article en permanent) garde le comportement d'Odoo, hors de ce module.

L'écran de clôture d'Odoo n'a pas de menu en Community : le module pose, sur son action telle quelle,
Facturation > Comptabilité > Clôture > Clôture de stock, pour le comptable et le gestionnaire comptable.

Comptes
=======

À l'installation (sociétés déjà au plan ``ma``, archivées comprises) et au chargement du plan sur une
nouvelle société, chaque compte de stock reçoit son compte de charge et son compte de variation,
**seulement là où ils sont vides** (CGNC, tome II, plan 611/612 et fonctionnement p. 225) :

* 3111 → 6111, 6114 ; 3112 → 6112, 6114 ;
* 31211 → 61211, 61241 (déjà posé par le plan d'Odoo) ; 31212 → 61212, 61241 ;
* 31221 à 31227 → 61221 à 61227, 61242 ; 31231 à 31233 → 61231 à 61233, 61243.

Une liaison différente déjà en place est gardée et signalée dans le journal du serveur. Le passage est
rejouable. Aucune catégorie n'est créée : l'affectation des familles aux comptes (une marchandise en
3111, non au 31211 du compte de stock de la société) est un paramétrage, à vérifier en recette.

Méthode de coût
===============

* **Société vierge** (aucun mouvement de stock fait, aucun solde, même en brouillon, sur la classe 31) :
  elle passe au coût moyen pondéré, ses catégories au coût standard comprises. Une **société active**
  garde ses méthodes : rien n'est converti, le comptable choisit CMUP ou FIFO par l'assistant.
* **Coût standard refusé** sur une famille de biens valorisés (une catégorie ayant un article stocké de
  la société), par la catégorie (méthode), par la société (familles sans méthode propre) comme par
  l'article (création, catégorie, caractère stocké ou société). Ailleurs, il reste permis. L'inventaire
  détaillé est refusé tant qu'une telle famille reste au standard. Les articles archivés comptent, ici
  comme pour le verrou ; un article partagé entre sociétés est vérifié dans chaque société ``ma`` où il
  a été mouvementé, et un mouvement valorisé d'un article au coût standard dans sa société ``ma`` est
  refusé à sa validation (le premier mouvement d'un article partagé dans une autre société).
* **Verrou** (loi 9-88, article 13) : une fois un mouvement de stock fait dans la société, la méthode
  d'une catégorie, celle de la société, ou la catégorie d'un article vers une autre méthode (l'article
  fût-il passé non stocké entre-temps) ne se changent plus que par l'assistant **Changer la méthode de
  coût** (bouton du formulaire de catégorie,
  onglet Comptabilité ; responsable comptable seulement). Il demande une date d'effet postérieure à la
  dernière clôture de stock et au plus aujourd'hui, l'inventaire détaillé de cette clôture déjà archivé
  (Odoo valoriserait une date passée avec la nouvelle méthode), un article de la société ou partagé,
  calcule l'incidence (valeur avant, après, écart,
  sorties revalorisées : la valorisation est annulée et rejouée depuis la date d'effet), la fait
  valider, exige une justification, puis applique et poste le tout sur la catégorie, l'article ou le
  partenaire de la société. Un article partagé mouvementé dans une autre société ``ma``, où sa méthode
  changerait aussi, se change par la catégorie, société par société. Le comptable reporte nature, justification et incidence dans l'état des
  changements de méthodes de l'ETIC (tableau A3, ``l10n_ma_reports_edi``).
* **Correction de valeur après un changement** : la société garde la date d'effet de son dernier
  changement de méthode (la plus récente). Odoo rejouerait la correction de valeur d'un mouvement fait
  avant cette date avec la méthode actuelle : elle est refusée, toutes familles confondues, et passe par
  une écriture manuelle.
* **Date d'un mouvement fait** : un mouvement fait garde sa date contre une date postérieure (un ordre
  de fabrication achevé redate tous ses mouvements faits) ; une date antérieure reste permise
  (inventaire antidaté). Une modification de la date d'un transfert fait vers plus tard ne redate donc
  plus ses mouvements.

Inventaire permanent
====================

Un écart d'inventaire va au compte de l'emplacement d'inventaire (Odoo), à régler sous 658. Avec un
**compte des excédents** (Inventaire > Configuration > Paramètres, bloc Valorisation : compte sous 758),
l'excédent est crédité à ce compte, pour une société au plan ``ma`` seulement (le réglage n'apparaît
qu'à elle). Sans réglage, Odoo fait comme d'habitude.

Inventaire détaillé et candidats à dépréciation
===============================================

Comptabilité > Rapports > Inventaire détaillé du stock (comptables) : société permise et date.

* Quantités reconstituées à la fin du jour depuis les mouvements faits (jamais les quants courants),
  dans les emplacements valorisés de la société seule (internes et de transit, hors entrepôt compris),
  stock d'un tiers exclu ; valeur d'Odoo à cette date (celle que la clôture comptabilise, un lot lu
  comme elle le lit), répartie entre emplacements selon les quantités.
* Par compte de stock de la famille, celui que la clôture valorise (un emplacement interne ou de transit
  n'a pas de compte propre dans Odoo 20) : article, lot si l'article est valorisé par lot,
  emplacement, unité, quantité, coût unitaire, valeur. Les lignes viennent de
  ``res.company._l10n_ma_closing_inventory_lines(date)``, que la production étend.
* Une fois la clôture de stock de ce jour comptabilisée : solde comptable et écart par compte, tous les
  comptes 31… de la société ayant un solde compris, même un ancien compte de stock. Sans écart, PDF
  joint à l'écriture de clôture à son premier rendu, puis rendu tel quel, par le bouton comme par
  l'adresse du rapport (``/report/pdf/…``) ; son rendu HTML est alors refusé, comme une famille au coût
  standard ; un inventaire à la fois. Avec un écart, ou avant la clôture : « provisoire », écart
  affiché, rien de conservé.
* **Candidats à dépréciation** : lot périmé, lot bloqué à la date (dernière décision de blocage de
  ``qs_lot_hold`` jusqu'à elle), article sans entrée ni sortie du stock valorisé pendant le seuil de
  dormance (365 jours par défaut, seuil de gestion et non légal ; 0 coupe ce seul critère). Article,
  lot, motif, quantité, valeur au coût ; la valeur actuelle et la provision restent à chiffrer par le
  comptable (loi 9-88, articles 14 à 16 ; CGI, article 10-I-F-2°).

TVA des manquants
=================

Facturation > Comptabilité > Clôture > TVA des manquants (gestionnaire comptable) : société permise,
période et journal d'opérations diverses ; la TVA déduite sur les marchandises manquantes se reverse à
la période du constat (CGI 2026, articles 101-1°, 101-3° et 104-I ; MA-2 (c), D-3 ;
``tasks/FEAT-20-stock-valorise-ma-2.md``).

* **Manquant** : mouvement fait de la société, d'un emplacement valorisé vers un emplacement
  d'inventaire (perte, rebut, écart de campagne), d'un article stocké. Un excédent n'a pas d'effet.
* **Période**, au fuseau de la société (UTC s'il est vide), quel que soit celui de l'utilisateur : du
  premier jour à 00:00 au dernier jour à 23:59:59 locaux. La clôture du stock et l'inventaire détaillé
  restent, comme Odoo, arrêtés en fin de jour UTC.
* **Justification**, lue quand l'assistant tourne : un rebut (natif, ou destruction d'un lot bloqué de
  ``qs_lot_hold``) est justifié s'il porte au moins une pièce jointe dans son champ **Procès-verbal de
  destruction**, au formulaire du rebut ; une pièce jointe au lot ne justifie rien. Un autre manquant
  l'est par le motif de son écart de campagne, sinon de son transfert, quand ce motif justifie le
  manquant (``justifies_shortage`` de ``qs_stock_inventory_variance``) ; sans motif, il ne l'est pas.
* **Traçage**, à la date du manquant moins une seconde, stock de la société seule (stock d'un tiers
  exclu) : article suivi par lot, entrées de son lot, plus anciennes d'abord ; sinon pile FIFO d'Odoo,
  plus anciennes d'abord, ou au coût moyen chaque entrée au prorata de sa quantité restante. Les
  manquants d'un même instant ne reprennent pas ce que les précédents ont pris. Une quantité non
  couverte va sans entrée, à 0, signalée.
* **Montant** : TVA réellement déduite, jamais coût × taux. Par entrée, les lignes de facture
  fournisseur comptabilisées de sa ligne d'achat, datées au plus tard en fin de période, avoirs en
  moins ; pour chaque taxe, la part de la ligne au prorata des bases ; une taxe sur les paiements est
  déduite à chaque pièce de TVA sur encaissement datée au plus tard en fin de période, pour sa part,
  au prorata (« Valeurs manuelles » de la déclaration ADC080B) de l'année de cette pièce ; une autre,
  en entier à la date de la facture. Par unité : Σ déduite ÷ Σ quantités facturées, × quantité tracée,
  arrondi à la devise. Prorata absent : 100 %, signalé, comme la déclaration. Entrée sans facture
  d'achat (excédent, retour) : 0, signalée. Entrée fabriquée : les achats que le produit incorpore,
  par les composants de son ordre (``l10n_ma_qs_mrp_accounting``).
* **Pièce** : brouillon daté du dernier jour, débit du compte de charge de la catégorie de l'article
  de la ligne de facture, celui qui a porté la taxe (sinon celui de la société, 6111), une ligne par
  compte, crédit 4455 ; sa note rappelle la ligne 120
  de la déclaration, saisie à la main, le prorata par défaut et les entrées non chiffrées. Le comptable
  la vérifie et la comptabilise.
* **Trace** : une ligne ``l10n_ma.stock.vat.shortage`` par manquant × entrée × ligne de facture
  (mouvement, motif, quantité, taxe par unité, montant), lue depuis la pièce par son menu Action,
  « Lignes de TVA des manquants ». Relancé, l'assistant ne reprend pas un manquant lié à une pièce non
  annulée ; ajouter ou retirer un procès-verbal après coup n'y change rien. Les lignes d'une pièce
  annulée ou supprimée sont recalculées. Un seul calcul à la fois par société (verrou sur la société) ;
  quand rien n'est chiffré, l'assistant ouvre les lignes signalées du passage, « Manquants à vérifier ».
* **Restent à la main** (partie 2) : les paiements et avoirs postérieurs à la période, les quittances
  d'importation, la reprise par la liquidation de la TVA, les succursales déclarant par leur mère.
* **Limite** : pour un article acheté, les sorties à la même seconde qu'un manquant se départagent
  par ordre de création parmi les seuls manquants de la fenêtre de l'assistant ; une autre sortie
  du même instant (livraison, consommation d'un ordre) n'y est pas comptée, et le manquant peut être
  rattaché au stock qu'elle a pris. Lancer l'assistant depuis la date de la dernière
  régularisation, pour que le résultat ne dépende pas de la fenêtre choisie. Les composants d'un
  produit fabriqué n'ont pas cette limite (``l10n_ma_qs_mrp_accounting``).

Traitement manuel jusqu'à la tâche 2
====================================

* **Campagne d'inventaire figée** (MA-7) : le gel des mouvements pendant le comptage n'est pas livré ;
  il s'organise hors Odoo, l'inventaire détaillé se tirant à la date du comptage.
* Hors de ce module : provisions (Finance), familles produites, en-cours et composants prélevés non
  faits (``l10n_ma_qs_mrp_accounting``).

Droits
======

* Inventaire détaillé et candidats : ``account.group_account_user`` ; la société est vérifiée avant tout
  calcul, qui se fait pour elle seule.
* Changement de méthode et TVA des manquants : ``account.group_account_manager`` ; la société est
  vérifiée avant le calcul, qui se fait en superutilisateur pour elle seule.
* Lignes de TVA des manquants : lecture par ``account.group_account_user`` et
  ``account.group_account_manager``, dans leurs sociétés ; écrites par l'assistant seul.
* Trois champs stockés sur la société (compte des excédents, seuil de dormance, date d'effet du dernier
  changement de méthode, écrite par l'assistant seul) ; le champ « Procès-verbal de destruction » sur le
  mouvement de stock ; le modèle stocké ``l10n_ma.stock.vat.shortage``.
