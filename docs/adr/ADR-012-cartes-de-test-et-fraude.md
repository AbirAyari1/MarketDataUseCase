# ADR-012 — Paiement par numéro de carte (cartes de test) et règles de fraude

**Statut** : acceptée · **Volets** : 3 (plateforme) et 4 (temps réel) · **Date** : 16/12/2026 · **Remplace** le plafond de paiement de la démo Saga (ADR-006)
· Version détaillée (PCI DSS, requête Spark, tests) : [details/](details/ADR-012-cartes-de-test-et-fraude-details.md)

## Contexte
Le paiement simulé refusait **toute commande au-dessus de 200 €**, ce qui n'est pas réaliste : une banque refuse une
**carte**, pas un montant. L'alerte « fraude » se déclenchait à 5 refus dans la même minute, **tous clients
confondus** : c'est plutôt le signe d'une panne du prestataire que d'un fraudeur.

## Options
| Option | Pour | Contre |
|---|---|---|
| Garder le plafond de 200 € | Simple | Irréaliste, et la fraude n'y est pas représentée |
| Brancher le vrai mode test d'un prestataire | Réaliste | Compte externe, réseau, données envoyées hors du poste |
| **Cartes de test en base + règles par client** | Réaliste, local, chaque cas se provoque à la main | Simulation : pas de vrai réseau bancaire |

## Décision
- **Le client saisit un numéro de carte.** La clé de Luhn est vérifiée dans le navigateur, puis par les services.
- **Cartes de test dans `payments.test_cards`** (numéros publics du mode test de Stripe, pas de vraies cartes) :
  `4242 4242 4242 4242` payé ; `4000 0000 0000 9995` refusé (fonds insuffisants) ; `4000 0000 0000 9979` refusé et
  fraude immédiate (carte volée) ; tout autre numéro valide est refusé.
- **Le montant ne décide plus jamais du refus.**
- **Donnée sensible (PCI DSS)** : la base ne garde que l'empreinte SHA-256 et les 4 derniers chiffres. Le numéro
  saisi n'est jamais enregistré, ni journalisé, ni envoyé dans Kafka.
- **Fraude lue client par client** : carte volée → alerte critique immédiate ; **3 refus en 5 min pour un même
  client** → « test de cartes » (requête Spark à fenêtres glissantes, une seule alerte par client et par période).
- L'ancienne règle est gardée sous un nom juste : « échecs de paiement en série », une alerte d'exploitation.
- Un paiement refusé garde le panier, et le stock de la commande refusée est rendu.

**CAP/BASE** : le paiement choisit l'**exactitude** : un doute vaut un refus, jamais un débit en double. Les alertes
de fraude sont **cohérentes à terme**, à quelques secondes près.

## Conséquences
- Toutes les alertes de paiement se provoquent depuis la boutique : refus, fraude immédiate, test de cartes.
- Testé (`tests/e2e`) : une commande de plus de 200 € est payée avec une bonne carte ; une clé de Luhn fausse donne
  400 sans renvoyer le numéro.
- Risque : un fraudeur qui change de compte à chaque essai échappe à la règle par client.
- **Plan B** : en production, un prestataire réel (formulaire hébergé qui renvoie un jeton : le numéro ne passe plus
  par nos serveurs), et regroupement aussi par appareil, adresse IP ou empreinte de carte.
