"""Génère l'audio du numéro vert (fongbè ou yoruba) avec l'API Ayoka.

À lancer sur ton PC, depuis la racine du projet, environnement virtuel activé :

    $env:AYOKA_API_KEY = "ta-clé"                              # PowerShell, une fois par fenêtre
    $env:AYOKA_API_URL = "https://…"                           # URL de base de ton espace Ayoka
    python outils/generer_audio_ayoka.py --langues              # 1. la clé marche ? langues ?
    python outils/generer_audio_ayoka.py --test                 # 2. 3 phrases fon à écouter
    python outils/generer_audio_ayoka.py --test --langue yo     #    3 phrases yoruba
    python outils/generer_audio_ayoka.py                        # 3. tout le menu fon -> audio/fon/
    python outils/generer_audio_ayoka.py --langue yo            #    tout le menu yoruba -> audio/yo/
    python outils/generer_audio_ayoka.py --remplacer            #    (refaire tous les fichiers)

Les fichiers portent exactement les noms attendus par le numéro vert
(src/appel.py) : il les utilise dès qu'ils sont dans audio/fon/ ou audio/yo/.
Chaque fichier doit être écouté et validé par un locuteur de la langue.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

import httpx  # noqa: E402

from src import appel, ayoka, ussd  # noqa: E402

NOMS_TEST = {
    "fon": "Gbàdé. Takin. Adɔ́kpo. Glazoué.",
    "yo": "Àgbàdo. Ata. Àpò. Glazoué.",
}


def dossier_test(langue: str) -> Path:
    return RACINE / "audio" / f"test_ayoka_{langue}"


def phrases_de_test(langue: str) -> list[tuple[str, str]]:
    """3 phrases pour juger la voix : une phrase du menu, des noms, un résultat.

    Le fon n'accepte pas les chiffres : son 3e test reprend une phrase de
    résultat sans montant (les montants en fon restent à écrire en lettres).
    """
    if langue == "fon":
        resultat = ussd.t("titre_zone", "fon")
    else:
        resultat = ussd.t(
            "pied_sous", langue, offre="15000 F", ecart="8700 F", marche="Glazoué"
        )
    return [
        ("test_1_menu", ussd.t("titre_produit", langue)),
        ("test_2_noms", NOMS_TEST[langue]),
        ("test_3_resultat", resultat),
    ]


def main() -> int:
    analyse = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    analyse.add_argument("--langue", choices=appel.LANGUES_AUDIO, default="fon",
                         help="fon (par défaut) ou yo (yoruba)")  # fmt: skip
    analyse.add_argument(
        "--langues", action="store_true", help="vérifier la clé et lister les langues"
    )
    analyse.add_argument(
        "--test", action="store_true", help="générer 3 phrases de test"
    )
    analyse.add_argument(
        "--remplacer", action="store_true", help="refaire les fichiers existants"
    )
    options = analyse.parse_args()
    langue = options.langue

    with httpx.Client(timeout=30) as client:
        try:
            if options.langues:
                reponse = client.get(
                    f"{ayoka.url_api()}/tts/languages", headers=ayoka.entetes()
                )
                print(reponse.status_code, reponse.text[:500])
                return 0 if reponse.status_code < 400 else 1

            if options.test:
                fragments, dossier = phrases_de_test(langue), dossier_test(langue)
            else:
                fragments, dossier = (
                    appel.fragments(langue),
                    appel.DOSSIER_AUDIO / langue,
                )
        except (ayoka.ErreurAyoka, httpx.HTTPError) as erreur:
            print("✗", erreur)
            return 1

        print(
            f"{len(fragments)} fichier(s) {langue} à préparer dans {dossier.relative_to(RACINE)}\n"
        )
        bilan = ayoka.generer_fichiers(
            fragments, dossier, langue, client, options.remplacer
        )

    if not options.test:
        with open(
            dossier / "inventaire_ayoka.csv", "w", encoding="utf-8", newline=""
        ) as f:
            ecrivain = csv.writer(f)
            ecrivain.writerow(["fichier", f"texte_{langue}", "avis_locuteur"])
            for nom, texte in fragments:
                ecrivain.writerow([f"{nom}.mp3", texte, ""])

    print(
        f"\nCréés : {len(bilan['crees'])} · déjà présents : {len(bilan['gardes'])}"
        f" · erreurs : {len(bilan['erreurs'])}"
    )
    if options.test and bilan["crees"]:
        print(f"Écoute-les dans {dossier.relative_to(RACINE)} avec un locuteur.")
    return 1 if bilan["erreurs"] else 0


if __name__ == "__main__":
    sys.exit(main())
