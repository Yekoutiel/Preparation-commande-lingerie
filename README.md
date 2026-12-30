# GHNE – Préparation commande lingerie

Application Flask/PostgreSQL pour la préparation lingerie.

## Données de départ

`data/base_dotation.json` contient les 261 associations code-barres / service / article / dotations extraites de `New organisation lingerie.xlsm` (onglet `Base Dotation`). Le serveur les importe automatiquement uniquement si la table `mappings` est vide. L'import initial ne supprime pas les données existantes.

## Render

- Build : `pip install -r requirements.txt`
- Start : `gunicorn server:app`
- Health check : `/api/health`
- Variables : `DATABASE_URL`, `ADMIN_USERNAME` (facultatif, identifiant admin créé par défaut `admin`), `ADMIN_PASSWORD`, `SECRET_KEY`, `BREVO_API_KEY`, `BREVO_SENDER_EMAIL` (ou `MAIL_FROM`), `ADMIN_EMAIL`.

Le compte administrateur initial est créé uniquement si `ADMIN_PASSWORD` est défini au premier démarrage et si le compte `admin` n'existe pas déjà. Le code de mot de passe oublié est envoyé via l'API Brevo et expire après 15 minutes. Renseigner une adresse mail sur le compte utilisateur est nécessaire.

## Fonctions

- Scan douchette et caméra téléphone (API BarcodeDetector des navigateurs compatibles).
- Relevé du restant et calcul automatique du complément.
- Commandes urgentes.
- Préparation PDF par service, récapitulatif général par article et total général.
- Statistiques, historique, import/export Excel/CSV et comptes utilisateurs.
