"""Numéro vert simulé : serveur vocal interactif (menu lu à voix haute + touches).

Même parcours et mêmes chiffres que l'USSD (src/ussd.py) : seule la façon de
présenter change. Chaque étape renvoie une liste de « parties » à dire, dans l'ordre :
- {"audio": "/audio/fon/titre_produit_0.mp3"} : fichier fon (ou yo pour le yoruba)
  préparé à l'avance (script outils/generer_audio_ayoka.py, puis validation par
  un locuteur) ;
- {"texte": "...", "langue": "fr"} : lu par la synthèse vocale du navigateur.

En fongbè ou en yoruba, si un fichier audio manque (ou n'a pas encore de
traduction), le passage est lu en français : l'appel ne reste jamais muet. Les
montants sont toujours lus en français, faute de règle validée pour compter en
fon ou en yoruba.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

from src import prix, ussd

DOSSIER_AUDIO = Path(__file__).resolve().parent.parent / "audio"  # audio/fon, audio/yo
LANGUES_AUDIO = ("fon", "yo")  # langues lues avec des enregistrements
NOM_FICHIER_AUDIO = re.compile(r"^[a-z0-9_]{1,60}\.mp3$")

MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
        "septembre", "octobre", "novembre", "décembre"]  # fmt: skip
_OPTION = re.compile(r"^(\d+)\. (.+)$")
_LIGNE_MARCHE = re.compile(r"^(.+?) (\d[\d ]*)F \((\d{2})/(\d{2})\)$")
_VARIABLE = re.compile(r"\{(\w+)\}")
_LETTRE = re.compile(r"[^\W\d_]")
CLES_D_OPTIONS = ("produit_", "unite_", "retour")
VARIABLES_MONTANT = {"offre", "ecart", "cout"}


# ---------- Mise en forme pour l'oreille ----------


def montant_parlable(montant: str) -> str:
    """'23 700F' -> '23700 francs' (sinon la voix lit « vingt-trois, sept cents »)."""
    chiffres = re.sub(r"[^\d]", "", montant)
    return f"{chiffres} francs" if chiffres else montant


def francais_parlable(texte: str) -> str:
    """Texte d'écran -> phrase à dire : montants, dates, retours à la ligne."""
    texte = re.sub(
        r"\s*\((\d{2})/(\d{2})\)",
        lambda m: f", relevé du {int(m.group(1))} {MOIS[int(m.group(2)) - 1]}",
        texte,
    )
    texte = re.sub(r"(\d[\d ]*)F\b", lambda m: montant_parlable(m.group(1)), texte)
    texte = texte.replace("(FCFA)", "en francs").replace("/", " au ")
    texte = re.sub(r"([.?!:])\s*\n", r"\1 ", texte)  # pas de « ?. »
    return " ".join(texte.replace("\n", ". ").split())


def _fr(texte: str) -> dict[str, str]:
    return {"texte": francais_parlable(texte), "langue": "fr"}


def _audio(nom: str, langue: str) -> dict[str, str]:
    return {"audio": f"/audio/{langue}/{nom}.mp3"}


def _audio_ou(nom: str, langue: str, secours: str) -> dict[str, str]:
    """Le fichier audio s'il est présent, sinon le texte `secours` lu en français."""
    return _audio(nom, langue) if chemin_audio(langue, f"{nom}.mp3") else _fr(secours)


def nom_lieu(nom: str) -> str:
    """'Glazoué' -> 'lieu_glazoue' (nom des fichiers audio)."""
    return "lieu_" + ussd.sans_accents(nom).lower().replace(" ", "_").replace("-", "_")


# ---------- Parties enregistrées (fon, yoruba) ----------


def _variable_audio(variable: str, valeur: str, langue: str) -> dict[str, str]:
    """Une {variable} d'une phrase traduite : fichier audio si on le connaît, sinon français."""
    if variable in VARIABLES_MONTANT:
        return _fr(montant_parlable(valeur))
    if variable in {"marche", "localite"}:
        return _audio_ou(nom_lieu(valeur), langue, valeur)
    if variable == "option":  # « Pour {option}, tapez {numero} »
        return _partie_libelle(valeur, langue)
    if variable == "numero":
        return _fr(valeur)
    textes = ussd.textes()
    if variable == "produit":
        for cle, versions in textes.items():
            if cle.startswith("produit_") and valeur in versions.values():
                return _audio_ou(f"{cle}_0", langue, valeur)
    if variable == "unite":
        for code in prix.UNITES:
            versions = textes.get(f"unite_{code}", {})
            if valeur in {v.lower() for v in versions.values() if v}:
                return _audio_ou(f"unite_{code}_0", langue, valeur)
    return _fr(valeur)


def parties_audio(
    cle: str, valeurs: dict[str, str], langue: str
) -> list[dict[str, str]]:
    """Découpe la phrase `cle` traduite : un fichier par morceau fixe (voir fragments)."""
    traduction = ussd.textes().get(cle, {}).get(langue, "")
    if not traduction:  # pas encore traduite : en français
        return [_fr(ussd.t(cle, "fr", **valeurs))]
    parties: list[dict[str, str]] = []
    numero = 0
    for i, morceau in enumerate(_VARIABLE.split(traduction)):
        if i % 2 == 1:  # une variable
            parties.append(_variable_audio(morceau, valeurs.get(morceau, ""), langue))
        elif _LETTRE.search(morceau):  # un morceau fixe qui se prononce
            if not chemin_audio(langue, f"{cle}_{numero}.mp3"):
                # Un enregistrement manque : toute la phrase en français
                return [_fr(ussd.t(cle, "fr", **valeurs))]
            parties.append(_audio(f"{cle}_{numero}", langue))
            numero += 1
    return parties


def parties_texte(
    cle: str, langue: str, valeurs: dict[str, str]
) -> list[dict[str, str]]:
    """Ce qu'il faut dire pour le texte `cle`, dans la langue choisie."""
    if langue in LANGUES_AUDIO:
        return parties_audio(cle, valeurs, langue)
    return [_fr(ussd.t(cle, langue, **valeurs))]


def _partie_libelle(libelle: str, langue: str) -> dict[str, str]:
    """Libellé d'une option (Maïs, Savalou, Retour…) en audio si possible."""
    if langue not in LANGUES_AUDIO:
        return _fr(libelle)
    for cle, versions in ussd.textes().items():
        if cle.startswith(CLES_D_OPTIONS) and versions.get(langue) == libelle:
            return _audio_ou(f"{cle}_0", langue, libelle)
    lieux = set(prix.localites()) | {m["nom"] for m in prix.lire_csv("marches.csv")}
    if libelle in lieux:
        return _audio_ou(nom_lieu(libelle), langue, libelle)
    return _fr(libelle)


def parties_option(numero: str, libelle: str, langue: str) -> list[dict[str, str]]:
    """« Pour Maïs, tapez 1. » ; traduit : phrase traduite, sinon libellé + touche."""
    if langue in LANGUES_AUDIO and ussd.textes().get("touche", {}).get(langue):
        return parties_audio("touche", {"option": libelle, "numero": numero}, langue)
    if langue in LANGUES_AUDIO:
        return [_partie_libelle(libelle, langue), _fr(f"tapez {numero}.")]
    return [_fr(ussd.t("touche", "fr", option=libelle, numero=numero))]


# ---------- Une étape de l'appel ----------


def etape(saisies: str, aujourd_hui: date | None = None) -> dict[str, Any]:
    """Ce que le serveur vocal dit après les touches `saisies` (« 1*1*1 »).

    Renvoie : parties à dire, ce qu'on attend (« choix », « montant » ou « aucune »),
    la langue, et la transcription (texte de l'écran USSD équivalent).
    """
    with ussd.capturer_textes() as utilises:
        ecran = ussd.ecran_avec_accents(saisies, aujourd_hui)
    langue = ussd.langue_de(saisies) if saisies else "fr"
    fin = ecran.startswith("END ")
    lignes = ecran[4:].split("\n")
    options = [m.groups() for m in map(_OPTION.match, lignes) if m]
    attente = "aucune" if fin else ("choix" if options else "montant")

    parties: list[dict[str, str]] = []
    if not saisies:
        parties += parties_texte("ivr_bienvenue", "fr", {})

    # Phrases du titre ou du résultat (les noms d'options sont dits avec les touches)
    for cle, langue_texte, valeurs in utilises:
        if cle.startswith(CLES_D_OPTIONS):
            continue
        parties += parties_texte(cle, langue_texte, valeurs)
        if cle == "entete_resultat":  # les marchés viennent juste après l'en-tête
            for ligne in lignes:
                marche = _LIGNE_MARCHE.match(ligne)
                if marche:
                    nom, montant, jour, mois = marche.groups()
                    parties.append(_partie_libelle(nom, langue))
                    parties.append(
                        _fr(f"{montant_parlable(montant)}, relevé du "
                            f"{int(jour)} {MOIS[int(mois) - 1]}.")  # fmt: skip
                    )

    for numero, libelle in options:
        parties += parties_option(numero, libelle, langue)
    if attente == "montant":
        parties += parties_texte("ivr_montant", langue, {})
    if attente == "choix":
        parties += parties_texte("ivr_repeter", langue, {})
    if fin:
        parties += parties_texte("ivr_au_revoir", langue, {})

    return {
        "parties": parties,
        "attente": attente,
        "langue": langue,
        "fin": fin,
        "transcription": ecran[4:],
    }


def morceaux_fixes(texte: str) -> list[str]:
    """Morceaux prononçables d'une phrase, entre ses {variables}, dans l'ordre.

    C'est LA règle de nommage des fichiers : le n-ième morceau de la clé `cle`
    est enregistré sous `cle_n.mp3` (parties_audio la relit de la même façon).
    """
    return [
        " ".join(morceau.split())
        for i, morceau in enumerate(_VARIABLE.split(texte))
        if i % 2 == 0 and _LETTRE.search(morceau)
    ]


def fragments(langue: str) -> list[tuple[str, str]]:
    """Tous les fichiers audio attendus par le numéro vert dans `langue` : (nom, texte)."""
    resultat: list[tuple[str, str]] = []
    for cle, versions in ussd.textes().items():
        for numero, morceau in enumerate(morceaux_fixes(versions.get(langue, ""))):
            resultat.append((f"{cle}_{numero}", morceau))
    lieux = list(prix.localites()) + [m["nom"] for m in prix.lire_csv("marches.csv")]
    for lieu in dict.fromkeys(lieux):  # sans doublon, dans l'ordre
        resultat.append((nom_lieu(lieu), lieu))
    return resultat


def chemin_audio(langue: str, nom: str) -> Path | None:
    """Chemin d'un fichier audio s'il existe (langue et nom contrôlés : pas de « ../ »)."""
    if langue not in LANGUES_AUDIO or not NOM_FICHIER_AUDIO.match(nom):
        return None
    chemin = DOSSIER_AUDIO / langue / nom
    return chemin if chemin.is_file() else None
