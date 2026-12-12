"""Numéro vert, parcours « dites votre demande ».

Au lieu d'écouter la liste des produits, le producteur dit en une phrase :
« Maïs, quinze mille le sac, je suis à Savalou ». Le serveur :
1. comprend ce qu'il peut (src/comprehension.py) ;
2. redemande seulement ce qui manque (deux essais par élément, puis menu clavier) ;
3. fait confirmer au clavier (1 = juste, 2 = recommencer) : un montant mal
   compris donnerait un mauvais conseil ;
4. donne le même résultat que le menu clavier (appel.etape).

Comme le reste du projet, le serveur ne garde rien entre deux échanges : le
téléphone (ici le simulateur) renvoie l'état reçu à chaque fois. La parole est
transcrite avant d'arriver ici (navigateur pour la démo, Ayoka plus tard) ;
un montant peut aussi être tapé au clavier.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from src import appel, comprehension, prix, ussd

ESSAIS_PAR_ELEMENT = 2


def _phrase(cle: str, langue: str, **valeurs: str) -> list[dict[str, str]]:
    return appel.parties_texte(cle, langue, valeurs)


def _nom_produit(code: str, langue: str) -> str:
    produit = next(p for p in prix.produits() if p["code"] == code)
    return ussd.nom_produit(produit, langue)


def _question(element: str, langue: str) -> list[dict[str, str]]:
    """Question pour l'élément manquant ; la localité donne la liste des choix."""
    if element == "localite":
        noms = prix.localites()
        liste = ", ".join(noms[:-1]) + f" {ussd.t('ou', langue)} {noms[-1]}"
        return _phrase("ivr_manque_localite", langue, liste=liste)
    return _phrase(f"ivr_manque_{element}", langue)


def _saisies_clavier(langue: str, demande: comprehension.Demande) -> str:
    """Même résultat que le menu clavier : on rejoue les touches équivalentes."""
    codes = [p["code"] for p in prix.produits()]
    return "*".join(
        str(n)
        for n in (
            ussd.LANGUES.index(langue) + 1,
            codes.index(str(demande.produit)) + 1,
            prix.UNITES.index(str(demande.unite)) + 1,
            prix.localites().index(str(demande.localite)) + 1,
            demande.offre,
        )
    )


def _etat(demande: comprehension.Demande, **autres: Any) -> dict[str, Any]:
    return {
        "produit": demande.produit,
        "offre": demande.offre,
        "unite": demande.unite,
        "localite": demande.localite,
        "quantite": demande.quantite,
        **autres,
    }


def _reponse(
    parties: list[dict[str, str]],
    attente: str,
    langue: str,
    etat: dict[str, Any],
    fin: bool = False,
    transcription: str = "",
) -> dict[str, Any]:
    return {
        "parties": parties,
        "attente": attente,  # parole | confirmation | clavier | aucune
        "langue": langue,
        "etat": etat,
        "fin": fin,
        "transcription": transcription,
    }


def etape(
    langue: str,
    etat: dict[str, Any] | None = None,
    parole: str | None = None,
    touche: str | None = None,
    aujourd_hui: date | None = None,
) -> dict[str, Any]:
    """Un échange du parcours libre.

    - sans parole ni touche : on invite à dire la demande ;
    - `parole` : phrase transcrite (ou montant tapé au clavier) ;
    - `touche` : réponse à la confirmation (1 = juste, 2 = recommencer).
    """
    langue = langue if langue in ussd.LANGUES else "fr"
    etat = dict(etat or {})

    # Confirmation
    if etat.get("phase") == "confirmation" and touche:
        if touche == "1":
            demande = comprehension.Demande(
                **{k: etat.get(k) for k in comprehension.ORDRE_ELEMENTS}
            )
            resultat = appel.etape(_saisies_clavier(langue, demande), aujourd_hui)
            return _reponse(
                resultat["parties"],
                "aucune",
                langue,
                {},
                fin=True,
                transcription=resultat["transcription"],
            )
        if touche == "2":
            return _reponse(_phrase("ivr_dites_demande", langue), "parole", langue, {})
        return _reponse(
            _phrase("ivr_confirmer", langue, **etat["valeurs"]),
            "confirmation",
            langue,
            etat,
        )

    # Début : invitation
    if parole is None:
        return _reponse(_phrase("ivr_dites_demande", langue), "parole", langue, {})

    # Ce qui vient d'être dit complète ce qui était déjà compris
    demande = comprehension.Demande(
        **{k: etat.get(k) for k in (*comprehension.ORDRE_ELEMENTS, "quantite")}
    )
    demande.completer(comprehension.comprendre(parole))
    manquants = demande.elements_manquants()

    if manquants:
        element = manquants[0]
        essais = etat.get("essais", 0) + 1 if etat.get("question") == element else 1
        parties: list[dict[str, str]] = []
        if essais > 1 or not any(
            getattr(demande, e) is not None for e in comprehension.ORDRE_ELEMENTS
        ):
            parties += _phrase("ivr_pas_compris", langue)
        if essais > ESSAIS_PAR_ELEMENT:
            parties += _phrase("ivr_vers_clavier", langue)
            return _reponse(parties, "clavier", langue, {})
        parties += _question(element, langue)
        return _reponse(
            parties, "parole", langue, _etat(demande, question=element, essais=essais)
        )

    valeurs = {
        "produit": _nom_produit(str(demande.produit), langue),
        "offre": ussd.formater_fcfa(int(demande.offre or 0)),
        "unite": ussd.nom_unite(str(demande.unite), langue),
        "localite": str(demande.localite),
    }
    return _reponse(
        _phrase("ivr_confirmer", langue, **valeurs),
        "confirmation",
        langue,
        _etat(demande, phase="confirmation", valeurs=valeurs),
        transcription=ussd.t("ivr_confirmer", langue, **valeurs),
    )
