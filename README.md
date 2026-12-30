# Gestion lingerie GHNE — première version

Application Flask + PostgreSQL prévue pour Render. Les 261 associations code-barres / service / article et les dotations lundi-dimanche de `Base Dotation` sont préchargées depuis le classeur fourni.

## Mise en route sur Render
1. Créer un dépôt GitHub et y déposer tous les fichiers de ce dossier.
2. Sur Render, choisir **New > Blueprint**, puis connecter le dépôt contenant `render.yaml`.
3. Lors de la création, renseigner `ADMIN_PASSWORD` avec un mot de passe fort (10 caractères minimum). Render génère `SECRET_KEY` et crée la base PostgreSQL déclarée dans le Blueprint.
4. Déployer. Se connecter avec identifiant `admin` et le mot de passe choisi.

## Ce qui fonctionne dans cette version
- Connexion et profils administrateur / préparateur.
- Reconnaissance d'un code-barres par douchette USB/Bluetooth (saisie clavier) et saisie manuelle.
- Dotation automatique selon le jour de la semaine, relevé du restant et calcul du complément.
- Liste des quantités à préparer, livraison urgente distincte et validation de livraison.
- PDF global de préparation.
- Création simple de services et comptes administrateurs/préparateurs.

## À compléter / valider avant exploitation
- Le scan caméra mobile, les fiches PDF individuelles par service et l'export Excel/CSV.
- Écrans complets de modification des dotations, articles et codes-barres, imports avec prévisualisation, sauvegarde et journal d'audit consultable.
- Règle Excel du seuil de 50 % : cette version calcule le complément complet, sans appliquer le seuil. Le seuil devra être paramétrable après validation de la règle métier.
- Les macros VBA du classeur n'ont pas encore été rétro-ingéniérées. Les formules visibles des feuilles ont servi à établir le calcul initial ; les cas particuliers doivent être vérifiés avec les utilisateurs avant mise en production.

**Important :** cette version est une base de démarrage et de test, pas encore une version validée pour remplacer le classeur en production. Conserver le fichier Excel original et effectuer les essais avec des données de test.
