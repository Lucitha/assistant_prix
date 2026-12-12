"""Client de l'API Ayoka (synthèse vocale en fongbé et en yoruba).

Référence : page « Documentation API » de l'espace Ayoka (ecole-ayoka.aida.bj).
Fonctionnement asynchrone :
1. POST {URL}/v1/tts/synthesize -> 202 + job_id + poll_url, statut PENDING ;
2. GET  {URL}{poll_url}?wait=N  -> PENDING / PROCESSING / RETRY, puis
   COMPLETED (download_url : lien temporaire vers l'audio)
   ou FAILED / DEAD_LETTER (error_code, last_error) ;
3. on télécharge l'audio.

Réglages, jamais dans le code : variables d'environnement
- AYOKA_API_KEY : clé d'API, envoyée en « Authorization: Bearer <clé> » ;
- AYOKA_API_URL : URL de base de l'espace (sans /v1), comme dans la documentation ;
- AYOKA_VOICE_FON / AYOKA_VOICE_YO : facultatif, autre voix
  (par défaut : aida_fon pour le fon, eniola_v1 pour le yoruba) ;
- AYOKA_KEY_HEADER : facultatif, « X-API-KEY » pour l'ancienne API publique ;
- AYOKA_DEBUG=1 : affiche les réponses d'Ayoka (diagnostic).

Particularité du fon : pas de chiffres ni de symboles, les nombres s'écrivent
en toutes lettres (sinon erreur 422).
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

URL_PUBLIQUE = "https://api.ayoka.ai"
VOIX = {"fon": "aida_fon", "yo": "eniola_v1"}
ATTENTE_SERVEUR = 20  # ?wait=N : le serveur répond dès que le job se termine (max 20 s)
PAUSE_ENTRE_VERIFICATIONS = 2.0
DELAI_MAX = 180.0  # au-delà, on abandonne cette phrase
STATUTS_ECHEC = {"FAILED", "DEAD_LETTER"}
CHIFFRES_OU_SYMBOLES = re.compile(r"[0-9#*%/@&$€+=<>]")

MESSAGES_ERREUR = {
    400: "langue non prise en charge",
    401: "clé absente, invalide ou révoquée (vérifie AYOKA_API_KEY)",
    402: "crédits Ayoka insuffisants",
    403: "accès refusé (droits de la clé ?)",
    404: "adresse ou tâche introuvable (vérifie AYOKA_API_URL)",
    413: "fichier trop gros",
    422: "texte, langue ou voix refusés",
    429: "quota mensuel atteint ou trop de requêtes",
}
ERREURS_BLOQUANTES = ("401", "402", "403", "429")


class ErreurAyoka(Exception):
    """Erreur renvoyée par Ayoka, avec un message en français."""


def racine() -> str:
    """URL de base sans /v1 (AYOKA_API_URL, sinon l'API publique)."""
    base = (os.getenv("AYOKA_API_URL") or URL_PUBLIQUE).strip().rstrip("/")
    if not re.fullmatch(
        r"https?://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._~/-]*)?", base
    ):
        raise ErreurAyoka(
            f"AYOKA_API_URL n'est pas une adresse valide : « {base} ». "
            "Remplace-la par l'adresse donnée par Ayoka (https://…)."
        )
    return base[: -len("/v1")] if base.endswith("/v1") else base


def url_api() -> str:
    """URL des routes /v1, relue à chaque appel (variable définie après l'import)."""
    return f"{racine()}/v1"


def entetes() -> dict[str, str]:
    """En-tête d'authentification à partir de AYOKA_API_KEY."""
    cle = os.getenv("AYOKA_API_KEY", "")
    if not cle:
        raise ErreurAyoka(
            "aucune clé : définis AYOKA_API_KEY avant de lancer le script"
        )
    nom = os.getenv("AYOKA_KEY_HEADER", "Authorization")
    return {nom: f"Bearer {cle}" if nom.lower() == "authorization" else cle}


def voix_par_defaut(langue: str) -> str | None:
    """Voix des variables d'environnement, sinon la voix connue pour la langue."""
    return os.getenv(f"AYOKA_VOICE_{langue.upper()}") or VOIX.get(langue)


def verifier_texte(texte: str, langue: str) -> None:
    """Le fon n'accepte ni chiffres ni symboles : on le signale avant l'envoi."""
    if langue == "fon" and CHIFFRES_OU_SYMBOLES.search(texte):
        raise ErreurAyoka(
            "le fon n'accepte pas les chiffres ni les symboles : écrire les nombres "
            f"en toutes lettres dans data/textes_ussd.csv (« {texte} »)"
        )


def _verifier(reponse: httpx.Response) -> dict[str, Any]:
    """Renvoie le JSON, ou lève ErreurAyoka avec un message clair.

    Avec AYOKA_DEBUG=1, affiche chaque réponse (jamais la clé) pour le diagnostic.
    """
    if os.getenv("AYOKA_DEBUG"):
        print(f"  [debug] {reponse.request.method} {reponse.request.url}")
        print(f"  [debug] {reponse.status_code} {reponse.text[:600]}")
    if reponse.status_code >= 400:
        raison = MESSAGES_ERREUR.get(reponse.status_code, "erreur inattendue")
        raise ErreurAyoka(f"{reponse.status_code} {raison} : {reponse.text[:300]}")
    donnees: dict[str, Any] = reponse.json()
    return donnees


def _chercher(donnees: dict[str, Any], *cles: str) -> Any:
    """Première valeur trouvée pour une des clés, au premier niveau ou dans
    data / result / job / meta_data (les formats varient selon les versions)."""
    niveaux = [donnees]
    for niveau in niveaux:
        for n in ("data", "result", "job", "meta_data"):
            if isinstance(niveau.get(n), dict) and niveau[n] not in niveaux:
                niveaux.append(niveau[n])
    for niveau in niveaux:
        for cle in cles:
            if niveau.get(cle):
                return niveau[cle]
    return None


def _absolu(lien: str) -> str:
    """Les liens relatifs (poll_url, download_url) partent de l'URL de base."""
    return lien if lien.startswith("http") else racine() + lien


def lancer_synthese(client: httpx.Client, texte: str, langue: str) -> dict[str, Any]:
    """Demande la synthèse ; renvoie la réponse (job_id, poll_url, statut)."""
    verifier_texte(texte, langue)
    corps: dict[str, Any] = {"text": texte, "language": langue}
    voix = voix_par_defaut(langue)
    if voix:
        corps["voice_id"] = voix
    return _verifier(
        client.post(f"{url_api()}/tts/synthesize", json=corps, headers=entetes())
    )


def _lien_si_termine(donnees: dict[str, Any]) -> str | None:
    """Lien audio d'un job terminé, None s'il est en cours ; ErreurAyoka si échec."""
    statut = str(_chercher(donnees, "status") or "").upper()
    if statut in STATUTS_ECHEC:
        code = _chercher(donnees, "error_code")
        raison = (
            _chercher(donnees, "last_error", "error", "message") or "raison inconnue"
        )
        raise ErreurAyoka(f"synthèse échouée ({code or statut}) : {raison}")
    if statut != "COMPLETED":
        return None
    lien = _chercher(donnees, "download_url", "audio_url", "output_uri")
    if not lien:
        raise ErreurAyoka(f"tâche terminée sans lien audio : {donnees}")
    return str(lien)


def attendre_resultat(
    client: httpx.Client,
    suivi: str,
    pause: float = PAUSE_ENTRE_VERIFICATIONS,
    delai_max: float = DELAI_MAX,
    dormir: Callable[[float], None] = time.sleep,
    horloge: Callable[[], float] = time.monotonic,
) -> str:
    """Suit le job (URL de suivi) jusqu'à la fin ; renvoie le lien de l'audio."""
    debut = horloge()
    dernier: dict[str, Any] = {}
    while horloge() - debut <= delai_max:
        donnees = _verifier(
            client.get(
                _absolu(suivi),
                params={"wait": ATTENTE_SERVEUR},
                headers=entetes(),
                timeout=ATTENTE_SERVEUR + 15,
            )
        )
        dernier = donnees
        lien = _lien_si_termine(donnees)
        if lien:
            return lien
        dormir(pause)
    statut = _chercher(dernier, "status") or "inconnu"
    tentatives = _chercher(dernier, "attempts")
    erreur = _chercher(dernier, "last_error")
    detail = f" (statut {statut}"
    detail += f", {tentatives} tentatives" if tentatives else ""
    detail += f", erreur Ayoka : {erreur})" if erreur else ")"
    raise ErreurAyoka(f"pas de résultat après {delai_max:.0f} s{detail}")


def synthetiser(
    client: httpx.Client,
    texte: str,
    langue: str,
    chemin: Path,
    dormir: Callable[[float], None] = time.sleep,
    horloge: Callable[[], float] = time.monotonic,
) -> Path:
    """Texte -> fichier audio enregistré à `chemin`."""
    reponse = lancer_synthese(client, texte, langue)
    lien = _lien_si_termine(reponse)
    if not lien:
        suivi = _chercher(reponse, "poll_url")
        if not suivi:
            identifiant = _chercher(reponse, "job_id", "id")
            if not identifiant:
                raise ErreurAyoka(f"réponse sans identifiant de tâche : {reponse}")
            suivi = f"/v1/jobs/{identifiant}"
        lien = attendre_resultat(client, str(suivi), dormir=dormir, horloge=horloge)
    audio = client.get(_absolu(lien), timeout=60)  # lien temporaire, sans clé
    if audio.status_code >= 400:
        raise ErreurAyoka(f"téléchargement impossible ({audio.status_code}) : {lien}")
    chemin.parent.mkdir(parents=True, exist_ok=True)
    chemin.write_bytes(audio.content)
    return chemin


def generer_fichiers(
    fragments: list[tuple[str, str]],
    dossier: Path,
    langue: str,
    client: httpx.Client,
    remplacer: bool = False,
    afficher: Callable[[str], None] = print,
    dormir: Callable[[float], None] = time.sleep,
) -> dict[str, list[str]]:
    """Génère un .mp3 par fragment (nom, texte). Les fichiers existants sont gardés.

    Renvoie {"crees": [...], "gardes": [...], "erreurs": ["nom : raison", ...]}.
    Une erreur sur une phrase n'arrête pas les autres, sauf clé refusée ou quota atteint.
    """
    bilan: dict[str, list[str]] = {"crees": [], "gardes": [], "erreurs": []}
    for nom, texte in fragments:
        chemin = dossier / f"{nom}.mp3"
        if chemin.exists() and not remplacer:
            bilan["gardes"].append(nom)
            continue
        try:
            synthetiser(client, texte, langue, chemin, dormir=dormir)
        except ErreurAyoka as erreur:
            bilan["erreurs"].append(f"{nom} : {erreur}")
            afficher(f"✗ {nom} : {erreur}")
            if str(erreur).startswith(ERREURS_BLOQUANTES):
                afficher("Arrêt : problème de clé ou de quota, inutile de continuer.")
                break
            continue
        bilan["crees"].append(nom)
        afficher(f"✓ {nom}.mp3  ← « {texte} »")
    return bilan
