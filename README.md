# Veille hebdomadaire – Intelligence artificielle, données et géomatique

## Présentation

Ce projet Python automatise la collecte et la sélection d'informations sur l'intelligence artificielle, la data et la géomatique.

Il rassemble des actualités de sources françaises et internationales ainsi que les nouveautés de projets open source. Les articles sont classés par thématique, notés selon leur importance, résumés, puis intégrés dans une newsletter HTML envoyée par courrier électronique.

L'objectif est de disposer d'une veille régulière, ciblée et dédoublonnée, sans service d'IA payant.

## Fonctionnalités

### Collecte multi-sources

- Flux RSS et Atom : Geotribu, SIGMAG, DécryptaGéo, IGN, Cerema, GéoRezo, Esri France, Esri Blog, QGIS Blog, Planet QGIS et Lutra Consulting.
- Versions publiées sur GitHub : QGIS, GDAL et PROJ.
- Période de collecte : 30 jours par défaut.

### Extraction et résumés

- Extraction automatique du contenu des articles avec `trafilatura`.
- Résumés de 5 phrases au maximum, dans la langue d'origine.
- Résumés extractifs calculés localement : les phrases sont tirées de l'article, parfois raccourcies, sans reformulation.
- Repli sur le texte du flux RSS si la page ne peut pas être lue.

### Sélection et classement

- Classement par mots-clés dans cinq rubriques :
  - IA, GeoAI et usages appliqués ;
  - Géomatique, SIG et retours d'expérience ;
  - Data, numérique et géodonnées ;
  - Outils logiciels et nouveautés SIG ;
  - Projets, territoires et innovations.
- Score d'importance sur 100 : mots-clés (45), fraîcheur (30), source (15), richesse du contenu (10).
- Trois niveaux : « Essentiel » (70 et plus), « Important » (50 et plus), « À suivre ».
- Nombre d'articles limité par rubrique, en alternant les sources.

### Newsletter

- Newsletter HTML, accompagnée d'une version texte brut.
- Chiffres clés et trois points à retenir.
- Source, date, langue, score et résumé pour chaque article.
- Lien de traduction pour les articles qui ne sont pas en français.
- Statistiques par thématique, source et langue.
- Événements annoncés dans les sources et liens vers des agendas permanents.
- Masquage des rubriques sans article.

### Historique et dédoublonnage

- Base SQLite `veille_history.db`, conservée sans limite de durée.
- Articles et événements déjà envoyés écartés d'après leur URL ou leur titre.
- Enregistrement uniquement après un envoi réussi.
- Résumés mémorisés pour éviter de les recalculer.

## Prérequis

- Python 3.10 ou version ultérieure.
- Une connexion Internet.
- Un compte de messagerie compatible avec l'envoi SMTP (STARTTLS).

## Installation

```bash
git clone https://github.com/mathildevallot/veille_ia.git
cd veille_ia
python -m venv .venv
```

## Configuration

Créer un fichier `.env` à partir du modèle :

```powershell
Copy-Item .env.example .env
```

| Variable | Description |
|---|---|
| `SMTP_HOST` | Adresse du serveur SMTP |
| `SMTP_PORT` | Port SMTP (587 par défaut) |
| `SMTP_USER` | Identifiant de connexion |
| `SMTP_PASS` | Mot de passe ou mot de passe d'application |
| `MAIL_TO` | Destinataires, séparés par des virgules (par défaut : `SMTP_USER`) |

Le fichier `.env` contient des informations confidentielles : il ne doit jamais être publié sur GitHub.

## Automatisation avec GitHub Actions

Le workflow `.github/workflows/digest.yml` permet d'exécuter la veille chaque semaine (objectif : le lundi à 8h, heure de Paris).

Les paramètres SMTP doivent être définis dans les secrets du dépôt. Pour éviter les doublons, `veille_history.db` doit être conservée d'une exécution à l'autre.

## Structure du projet

```text
veille_ia/
├── .github/
│   └── workflows/
│       └── digest.yml
├── weekly_digest.py
├── README.md
├── requirements.txt
├── .env.example
└── .gitignore
```

`veille_history.db` et `apercu_veille.html` sont générés à l'exécution.
