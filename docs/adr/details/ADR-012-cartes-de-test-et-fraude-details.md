# ADR-012 — Paiement par numéro de carte (cartes de test) et règles de fraude

> Version détaillée de l'ADR-012 (historique, mesures, incidents). La fiche d'une page est dans le dossier parent.

**Statut** : acceptée · **Volet** : 3 (plateforme) et 4 (temps réel) · **Date** : 16/12/2026 · **Remplace** le plafond de paiement de la démo Saga (ADR-006)

## Contexte
- Le paiement simulé refusait **toute commande au-dessus de 200 €** (`PAYMENT_LIMIT_CENTS`).
  - Ce n'est pas réaliste : une commande de 500 € est normale.
  - Une banque refuse une **carte** (fonds insuffisants, carte volée…), pas un montant fixe.
- L'alerte « fraude » se déclenchait à **5 refus dans la même minute, tous clients confondus**.
  - Ce signal indique plutôt une panne du prestataire ou de la banque.
  - Il ne dit rien sur un fraudeur.
- Un paiement refusé **vidait le panier** : le client devait tout remettre pour réessayer.

## Décision
### Paiement : le client tape son numéro de carte, la base connaît des cartes de test
- **Le panier a un seul champ, « Numéro de carte »**.
  - Le navigateur vérifie la clé de Luhn (faute de frappe) avant l'envoi.
  - Les services Commandes et Paiement la revérifient (400 sinon).
- **Cartes de test dans `payments.test_cards`** (migration 017). Ce sont les numéros publics du mode test de Stripe, pas de vraies cartes :

  | Numéro | Résultat | Motif (`failure_reason`) |
  |---|---|---|
  | `4242 4242 4242 4242` | payé | — |
  | `4000 0000 0000 9995` | refusé, commande annulée, stock rendu | `CARD_DECLINED_INSUFFICIENT_FUNDS` |
  | `4000 0000 0000 9979` | refusé, et fraude immédiate | `CARD_REPORTED_STOLEN` |
  | tout autre numéro valide | refusé | `CARD_UNKNOWN` |

- **Le montant ne décide plus jamais du refus.** `PAYMENT_LIMIT_CENTS` est supprimé.
- **Le numéro de carte est une donnée sensible (PCI DSS)** :
  - Même pour les cartes de test, la base ne garde que l'**empreinte SHA-256** du numéro, ses 4 derniers chiffres et le résultat prévu. Le service Paiement n'a que le droit de lecture sur cette table.
  - Le numéro tapé n'est **jamais enregistré** : ni sur la commande, ni sur le paiement (seulement `card_last4`), ni dans les journaux, ni dans Kafka, ni dans les réponses (y compris les erreurs).
  - Le service Paiement le compare par son empreinte.
  - Le job de réconciliation ne repaie jamais : il relit le paiement par sa clé d'idempotence, donc il n'a pas besoin du numéro.
  - En production, le numéro ne passerait même pas par nos serveurs : le formulaire du prestataire renvoie un jeton.
- **Qui doit fournir un numéro** :
  - un **client** : obligatoire (400 `CARD_REQUIRED`) ;
  - les comptes techniques (simulateur, tests, admin) : facultatif. Sans numéro, le paiement est accepté.
- **Un paiement refusé garde le panier**, comme dans toute boutique. La commande refusée est close et son stock est rendu (compensation Saga). Le nouvel essai est une nouvelle commande, avec une nouvelle clé.

### Fraude : lue client par client
- **Carte signalée volée** : un seul paiement refusé avec le motif `CARD_REPORTED_STOLEN` déclenche une alerte **« Fraude suspectée »** (critique), immédiate, et **seulement celle-là** : pas d’alerte « Paiement refusé » en plus pour le même paiement (même information affichée deux fois). Elle est calculée dans l’écriture des paiements refusés (`write_payment_failures`), sans état Spark.
- **Test de cartes (card testing)** : un même client a **3 refus ou plus en 5 minutes**.
  - C'est le comportement d'un fraudeur qui essaie des cartes jusqu'à ce qu'une passe.
  - Nouvelle requête Spark `card_testing` : refus groupés par `customer_id`, sur des fenêtres glissantes de 5 min avec un pas d'1 min, watermark et dédoublonnage par `event_id`.
  - Seuils réglables : `FRAUD_CARD_TESTING_MIN_FAILURES` et `FRAUD_CARD_TESTING_WINDOW_MIN`.
  - Une même rafale apparaît dans plusieurs fenêtres glissantes. L'écriture ne crée donc **qu'une alerte par client et par période de 5 min** (`INSERT … WHERE NOT EXISTS`). Un batch rejoué retrouve l'alerte déjà écrite : aucun doublon.
  - **Premier démarrage en `latest`** : la requête, ajoutée après coup, ne relit pas l'historique de `order-events`. Sinon, elle signalerait comme fraudes des refus anciens. Ensuite, son checkpoint décide.
- **L'ancienne règle est gardée, mais renommée** : « Échecs de paiement en série : n en une minute, tous clients (prestataire en panne ?) ». Type `payment_failure_spike`. C'est une alerte d'exploitation, pas de fraude.

## Conséquences
- Toutes les alertes de paiement se provoquent à la main depuis la boutique, connecté en client :
  - **refus** : `4000 0000 0000 9995` ;
  - **fraude immédiate** : `4000 0000 0000 9979` ;
  - **test de cartes** : 3 essais refusés en moins de 5 min, le panier restant rempli.
- Le simulateur suit la même logique :
  - `--declined-cards` : des refus en série, sur des clients différents ;
  - `--card-testing` : chaque client essaie 3 fois une carte refusée.
- Les tests e2e provoquent les refus par le numéro de carte. Ils vérifient aussi :
  - qu'une commande de plus de 200 € est payée avec une carte valide ;
  - qu'une clé de Luhn fausse donne 400 sans renvoyer le numéro ;
  - qu'une carte inconnue est refusée ;
  - qu'un client sans carte reçoit 400.
- **Limite** : le « client » de la règle est le compte client.
  - Un fraudeur qui change de compte à chaque essai échappe à la règle.
  - En production, on regrouperait aussi par appareil, adresse IP ou empreinte de carte, ce que fournit le prestataire.
