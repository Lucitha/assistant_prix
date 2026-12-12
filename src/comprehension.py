"""Comprendre une demande dite ou écrite librement, en français, fongbè ou yoruba.

Exemple : « maïs, quinze mille le sac, je suis à Savalou »
       -> produit mais, offre 15 000 F, unité sac, localité Savalou.

Le vocabulaire n'est pas écrit dans le code : il est lu dans les fichiers de
data/ (produits.csv, textes_ussd.csv pour les noms fr / fon / yo, zones.csv et
marches.csv pour les lieux). Ajouter un produit et sa traduction dans ces
fichiers suffit pour qu'il soit reconnu partout (appel, Telegram, WhatsApp).

Sert au parcours vocal « dites le produit, le prix et votre localité » : ce
qui manque est redemandé ensuite (voir elements_manquants).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src import prix, ussd

# Mots en plus des noms du fichier : pluriels courants et façons de dire.
SYNONYMES_UNITES = {
    "sacs": "sac",
    "bassines": "bassine",
    "bols": "bol",
    "kilo": "kg",
    "kilos": "kg",
    "kilogramme": "kg",
    "kilogrammes": "kg",
}
MOTS_MONNAIE = {"f", "fr", "francs", "franc", "fcfa", "cfa"}
OFFRE_MINIMALE = 50  # en dessous, un nombre est une quantité, pas un prix

ORDRE_ELEMENTS = ("produit", "offre", "unite", "localite")


@dataclass
class Demande:
    """Ce qui a été compris ; None = pas encore trouvé."""

    produit: str | None = None
    offre: int | None = None
    unite: str | None = None
    localite: str | None = None
    quantite: float | None = None
    texte: str = ""
    mots_reconnus: list[str] = field(default_factory=list)

    def elements_manquants(self) -> list[str]:
        """Éléments à redemander, dans l'ordre où on les pose."""
        return [nom for nom in ORDRE_ELEMENTS if getattr(self, nom) is None]

    def completer(self, autre: Demande) -> Demande:
        """Ajoute ce qu'une réponse suivante apporte, sans écraser l'existant."""
        for nom in ORDRE_ELEMENTS + ("quantite",):
            if getattr(self, nom) is None:
                setattr(self, nom, getattr(autre, nom))
        self.texte = f"{self.texte} | {autre.texte}".strip(" |")
        self.mots_reconnus += autre.mots_reconnus
        return self


# ---------- Normalisation ----------


def normaliser(texte: str) -> str:
    """Minuscules, sans accents ni lettres spéciales, ponctuation retirée.

    'Ọ̀pẹ̀ òyìnbó, 15.000 F !' -> 'ope oyinbo 15000 f'
    """
    texte = ussd.sans_accents(texte).lower()
    texte = re.sub(r"(?<=\d)[ .  ](?=\d{3}\b)", "", texte)  # 15 000 -> 15000
    texte = texte.replace("-", " ").replace("'", " ").replace("’", " ")
    texte = re.sub(r"[^a-z0-9 ]+", " ", texte)
    return " ".join(texte.split())


# ---------- Vocabulaire lu dans data/ ----------


def _ajouter(lexique: dict[str, str], nom: str, code: str) -> None:
    cle = normaliser(nom)
    if cle:
        lexique.setdefault(cle, code)


def lexique_produits() -> dict[str, str]:
    """Nom normalisé (fr, fon, yo) -> code produit. Ex. 'agbado' -> 'mais'."""
    lexique: dict[str, str] = {}
    textes = ussd.textes()
    for produit in prix.produits():
        code = produit["code"]
        _ajouter(lexique, produit["nom"], code)
        _ajouter(lexique, code, code)
        for traduction in textes.get(f"produit_{code}", {}).values():
            _ajouter(lexique, traduction, code)
    return lexique


def lexique_unites() -> dict[str, str]:
    """Nom normalisé -> unité de prix.UNITES. Ex. 'adokpo' -> 'sac'."""
    lexique: dict[str, str] = {}
    textes = ussd.textes()
    for unite in prix.UNITES:
        _ajouter(lexique, unite, unite)
        for traduction in textes.get(f"unite_{unite}", {}).values():
            _ajouter(lexique, traduction, unite)
    for mot, unite in SYNONYMES_UNITES.items():
        _ajouter(lexique, mot, unite)
    return lexique


def lexique_localites() -> dict[str, str]:
    """Nom normalisé -> localité de zones.csv (seules les localités servent au calcul)."""
    lexique: dict[str, str] = {}
    for localite in prix.localites():
        _ajouter(lexique, localite, localite)
        # « Kpedekpo (Zagnanado) » : on reconnaît aussi « Kpédékpo » et « Zagnanado »
        nom, _, commune = localite.partition("(")
        _ajouter(lexique, nom, localite)
        _ajouter(lexique, commune.rstrip(")"), localite)
    return lexique


def _chercher(mots: list[str], lexique: dict[str, str]) -> tuple[str, str] | None:
    """Premier nom du lexique trouvé dans la phrase ; les noms longs passent
    d'abord (« ope oyinbo » avant « ope »)."""
    phrase = f" {' '.join(mots)} "
    trouves = [
        (phrase.index(f" {nom} "), -len(nom), nom)
        for nom in lexique
        if f" {nom} " in phrase
    ]
    if not trouves:
        return None
    _, _, nom = min(trouves)
    return nom, lexique[nom]


# ---------- Nombres ----------

UNITES_FR = {
    "zero": 0, "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5,
    "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10, "onze": 11, "douze": 12,
    "treize": 13, "quatorze": 14, "quinze": 15, "seize": 16, "vingt": 20,
    "vingts": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60,
}  # fmt: skip
MULTIPLICATEURS_FR = {"cent": 100, "cents": 100, "mille": 1000, "million": 1_000_000}


def _nombres(mots: list[str]) -> list[tuple[int, int, int]]:
    """Nombres de la phrase : (valeur, position du premier mot, position après).

    Chiffres (15000) et nombres français en lettres (quinze mille,
    quatre vingt dix, deux cent cinquante mille).
    """
    resultat: list[tuple[int, int, int]] = []
    i = 0
    while i < len(mots):
        if mots[i].isdigit():
            resultat.append((int(mots[i]), i, i + 1))
            i += 1
            continue
        debut, total, courant = i, 0, 0
        while i < len(mots) and (
            mots[i] in UNITES_FR or mots[i] in MULTIPLICATEURS_FR or mots[i] == "et"
        ):
            mot = mots[i]
            if mot == "et":
                pass
            elif mot in UNITES_FR:
                valeur = UNITES_FR[mot]
                # quatre vingt(s) = 80, soixante dix = 70
                if valeur == 20 and courant % 100 == 4:
                    courant = courant - 4 + 80
                else:
                    courant += valeur
            elif MULTIPLICATEURS_FR[mot] == 100:
                courant = max(courant, 1) * 100
            else:
                total += max(courant, 1) * MULTIPLICATEURS_FR[mot]
                courant = 0
            i += 1
        if i > debut and not (i - debut == 1 and mots[debut] == "et"):
            resultat.append((total + courant, debut, i))
        else:
            i += 1
    return resultat


def _offre_et_quantite(
    mots: list[str], unites: dict[str, str]
) -> tuple[int | None, float | None]:
    """L'offre : nombre suivi de « francs », sinon le plus grand nombre ≥ 50.
    La quantité : petit nombre suivi d'une unité (« 2 sacs »)."""
    offre: int | None = None
    quantite: float | None = None
    candidats = []
    for valeur, _debut, fin in _nombres(mots):
        suivant = mots[fin] if fin < len(mots) else ""
        if suivant in MOTS_MONNAIE:
            offre = valeur
        elif suivant in unites and valeur < OFFRE_MINIMALE:
            quantite = float(valeur)
        elif valeur >= OFFRE_MINIMALE:
            candidats.append(valeur)
    if offre is None and candidats:
        offre = max(candidats)
    return offre, quantite


# ---------- Point d'entrée ----------


def comprendre(texte: str) -> Demande:
    """Extrait produit, offre, unité, localité (et quantité) d'une phrase libre."""
    mots = normaliser(texte).split()
    demande = Demande(texte=texte)
    for nom_element, lexique in (
        ("produit", lexique_produits()),
        ("unite", lexique_unites()),
        ("localite", lexique_localites()),
    ):
        trouve = _chercher(mots, lexique)
        if trouve:
            setattr(demande, nom_element, trouve[1])
            demande.mots_reconnus.append(trouve[0])
    demande.offre, demande.quantite = _offre_et_quantite(mots, lexique_unites())
    if demande.offre == 0:  # « zéro » / « pas d'offre » n'est pas un prix
        demande.offre = None
    return demande
