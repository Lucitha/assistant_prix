"""Convertit un relevé AgroFlux vers le modèle data/prix.csv.

AgroFlux donne les prix dans les mesures locales du marché :
    mais,blanc nouveau,Assena (Ketou),bassine (45 togolo),4000,gros,2026-12-11,AgroFlux
Notre moteur attend un prix dans une de nos unités (ici le kg) :
    mais,Assena (Ketou),kg,119,gros,2026-12-11,AgroFlux (blanc nouveau)

Règles :
1. le nombre de mesures est lu entre parenthèses : « bassine (45 togolo) » = 45 togolo ;
2. le poids d'une mesure vient de outils/agroflux_mesures.csv (par produit et
   variété, « * » = toutes les variétés). Ces poids sont des HYPOTHÈSES à faire
   valider sur le terrain : changer le fichier et relancer suffit ;
3. plusieurs variétés au même marché le même jour : on garde le prix médian au kg
   (une ligne par produit, marché et jour, sinon le moteur choisirait au hasard) ;
4. « demi-gros » devient « gros » (seuls detail, gros et bord_champ sont acceptés) ;
5. une ligne impossible à convertir est signalée et laissée de côté, jamais devinée.

Utilisation, depuis la racine du projet :
    python outils/convertir_agroflux.py chemin/du/releve_agroflux.csv
    python outils/convertir_agroflux.py releve.csv --sortie data/prix.csv
Puis : python -m src.verifier
"""

from __future__ import annotations

import argparse
import csv
import re
import statistics
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
MESURES = Path(__file__).resolve().parent / "agroflux_mesures.csv"
COLONNES = [
    "produit",
    "marche",
    "unite",
    "prix_fcfa",
    "type_prix",
    "date_releve",
    "source",
]
TYPES = {
    "detail": "detail",
    "gros": "gros",
    "demi-gros": "gros",
    "bord_champ": "bord_champ",
}
QUANTITE = re.compile(r"\((\d+(?:[.,]\d+)?)\s*([a-zA-Zéè]+)\)")


def lire(chemin: Path) -> list[dict[str, str]]:
    with open(chemin, encoding="utf-8-sig", newline="") as f:
        entete = f.readline()
        f.seek(0)
        separateur = ";" if entete.count(";") > entete.count(",") else ","
        return [
            {
                k.strip(): (v or "").strip()
                for k, v in ligne.items()
                if isinstance(k, str)
            }
            for ligne in csv.DictReader(f, delimiter=separateur)
        ]


def table_mesures(
    chemin: Path = MESURES,
) -> dict[tuple[str, str, str], tuple[float, bool]]:
    """(produit, variété, mesure) -> (kg par mesure, utiliser ?)."""
    return {
        (m["produit"], m["variete"], m["mesure"]): (
            float(m["kg_par_mesure"].replace(",", ".")),
            m["utiliser"].lower() == "oui",
        )
        for m in lire(chemin)
    }


def kg_par_mesure(table, produit: str, variete: str, mesure: str):  # type: ignore[no-untyped-def]
    return table.get((produit, variete, mesure)) or table.get((produit, "*", mesure))


def convertir(
    releves: list[dict[str, str]], table: dict[tuple[str, str, str], tuple[float, bool]]
) -> tuple[list[dict[str, str]], list[str]]:
    """Renvoie (lignes au modèle prix.csv, messages sur les lignes écartées)."""
    groupes: dict[tuple[str, str, str, str], list[tuple[float, str]]] = {}
    messages: list[str] = []
    for n, r in enumerate(releves, start=2):
        ou = f"ligne {n} ({r.get('produit')}, {r.get('marche')})"
        trouve = QUANTITE.search(r.get("unite", ""))
        if not trouve:
            messages.append(
                f"{ou} : mesure '{r.get('unite')}' sans quantité entre parenthèses"
            )
            continue
        nombre, mesure = (
            float(trouve.group(1).replace(",", ".")),
            trouve.group(2).lower(),
        )
        poids = kg_par_mesure(table, r["produit"], r.get("variete", ""), mesure)
        if poids is None:
            messages.append(
                f"{ou} : poids d'un(e) '{mesure}' inconnu dans agroflux_mesures.csv"
            )
            continue
        kg, utiliser = poids
        if not utiliser:
            messages.append(
                f"{ou} : variété '{r.get('variete')}' écartée (utiliser = non)"
            )
            continue
        type_prix = TYPES.get(r.get("type_prix", "").lower())
        if type_prix is None or not r.get("prix_fcfa", "").isdigit():
            messages.append(f"{ou} : type ou prix invalide")
            continue
        prix_kg = int(r["prix_fcfa"]) / (nombre * kg)
        cle = (r["produit"], r["marche"], r["date_releve"], type_prix)
        groupes.setdefault(cle, []).append((prix_kg, r.get("variete", "")))

    lignes = []
    for (produit, marche, jour, type_prix), valeurs in sorted(groupes.items()):
        varietes = ", ".join(sorted({v for _, v in valeurs if v}))
        lignes.append(
            {
                "produit": produit,
                "marche": marche,
                "unite": "kg",
                "prix_fcfa": str(
                    max(1, round(statistics.median(p for p, _ in valeurs)))
                ),
                "type_prix": type_prix,
                "date_releve": jour,
                "source": f"AgroFlux ({varietes})" if varietes else "AgroFlux",
            }
        )
    return lignes, messages


def main() -> int:
    analyse = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    analyse.add_argument("releve", type=Path, help="fichier CSV exporté d'AgroFlux")
    analyse.add_argument("--sortie", type=Path, default=RACINE / "data" / "prix.csv")
    options = analyse.parse_args()

    lignes, messages = convertir(lire(options.releve), table_mesures())
    with open(options.sortie, "w", encoding="utf-8", newline="") as f:
        ecrivain = csv.DictWriter(f, COLONNES, lineterminator="\n")
        ecrivain.writeheader()
        ecrivain.writerows(lignes)
    print(f"{len(lignes)} prix écrits dans {options.sortie}")
    for m in messages:
        print("  écarté :", m)
    return 0


if __name__ == "__main__":
    sys.exit(main())
