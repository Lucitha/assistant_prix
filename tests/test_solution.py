"""Tests automatiques de la session 01-agriculture. Lancer : pytest -x"""

from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import src.app as appli
from src import prix, ussd, verifier
from src.channels import handle_voice_call, handle_whatsapp_message
from src.fon_assistant import parse_farmer_request

JOUR = date(2026, 11, 24)  # date fixe : les tests ne dépendent pas du jour réel
APRES = date(2027, 3, 1)  # date où tous les relevés de démo sont trop vieux

# Les tests utilisent leurs propres données figées (tests/donnees/) : on peut
# modifier les vrais prix de data/ (nouvelles dates, AgroFlux…) sans casser les tests.
DONNEES_REELLES = prix.DATA_DIR
DONNEES_TEST = Path(__file__).parent / "donnees"


@pytest.fixture(autouse=True)
def donnees_et_date_figees(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(prix, "DATA_DIR", DONNEES_TEST)
    monkeypatch.setattr(prix, "date_du_jour", lambda: JOUR)


# ---------- Moteur de calcul ----------


def test_net_apres_frais_glazoue() -> None:
    """Sac de maïs à Glazoué : 25 000 - 1 000 transport - 200 manutention - 100 taxe."""
    glazoue = prix.chercher_prix("mais", "sac", "Savalou", JOUR)["resultats"][0]
    assert glazoue.marche == "Glazoué"
    assert (glazoue.prix, glazoue.transport, glazoue.manutention, glazoue.taxe) == (
        25000,
        1000,
        200,
        100,
    )
    assert glazoue.frais == 1300
    assert glazoue.net == 23700


def test_conversion_sac_vers_bassine() -> None:
    """25 000 F le sac de 100 kg -> 6 250 F la bassine de 25 kg."""
    res = prix.chercher_prix("mais", "bassine", "Savalou", JOUR)["resultats"]
    assert [p for p in res if p.marche == "Glazoué"][0].prix == 6250


def test_prix_trop_vieux_jamais_annonce() -> None:
    """Le piment à Bantè date du 05/11 : plus de 7 jours, il ne sort pas."""
    res = prix.chercher_prix("piment", "kg", "Savalou", JOUR)
    assert "Bantè" not in [p.marche for p in res["resultats"]]
    assert "Bantè" in res["sans_prix_recent"]


def test_ne_devine_jamais_un_prix() -> None:
    """Sans relevé récent, aucun résultat."""
    assert prix.chercher_prix("mais", "sac", "Savalou", APRES)["resultats"] == []


def test_quantite_offre_et_cout_de_revient() -> None:
    """2 sacs, offre de 10 000 F par sac : écart et alerte sur le coût de revient."""
    res = prix.resultat_en_json("mais", "sac", "Savalou", 10000, 2, JOUR)
    glazoue = res["resultats"][0]
    assert glazoue["net_total"] == 47400
    assert glazoue["ecart_avec_offre_total"] == 27400
    assert res["cout_revient_unitaire"] == 12000
    assert res["offre_sous_cout_revient"] is True


def test_quantite_invalide() -> None:
    with pytest.raises(ValueError):
        prix.resultat_en_json("mais", "sac", "Savalou", quantite=0)


def test_valeurs_par_defaut_inconnues() -> None:
    assert prix.frais_par_kg("Inconnu") == (0.0, 0.0)
    assert prix.cout_revient("mais", "inconnue") is None
    assert prix.nom_produit("inconnu") == "inconnu"
    assert prix.nom_marche("Inconnu") == "Inconnu"


# ---------- Menu USSD ----------
# Saisies : langue * produit * unité * zone * offre (1 = français, 2 = fongbè)


def test_premier_ecran_choix_de_langue() -> None:
    r = ussd.repondre("", JOUR)
    assert r.startswith("CON Prix du marche")
    assert "1. Francais" in r and "2. Fongbe" in r


def test_parcours_complet() -> None:
    r = ussd.repondre("1*1*1*1*15000", JOUR)
    assert r.startswith("END")
    assert "Glazoue 23 700F" in r
    assert "8 700F sous Glazoue" in r
    assert len(r) <= ussd.LIMITE_CARACTERES


def test_alerte_cout_de_revient() -> None:
    r = ussd.repondre("1*1*1*1*10000", JOUR)
    assert "Attention: sous votre cout (12 000F)" in r
    assert len(r) <= ussd.LIMITE_CARACTERES


def test_offre_au_dessus_et_sans_offre() -> None:
    assert "egale ou au-dessus" in ussd.repondre("1*1*1*1*30000", JOUR)
    assert "A vous de decider" in ussd.repondre("1*2*4*1*0", JOUR)


@pytest.mark.parametrize(
    "saisies, attendu",
    [
        ("1", "CON Choisissez le produit"),
        ("1*1", "CON Mais: quelle unite"),
        ("1*1*1", "CON Vous etes pres de"),
        ("1*1*1*1", "CON Prix propose"),
        ("1*1*0*2", "CON Piment"),
        ("1*0", "CON Prix du marche"),
        ("9", "END Choix invalide"),
        ("1*9", "END Choix invalide"),
        ("1*1*9", "END Choix invalide"),
        ("1*1*1*9", "END Choix invalide"),
        ("1*1*1*1*abc", "END Montant invalide"),
    ],
)
def test_navigation(saisies: str, attendu: str) -> None:
    assert ussd.repondre(saisies, JOUR).startswith(attendu)


def test_aucun_prix_recent_ussd() -> None:
    assert "Aucun prix recent" in ussd.repondre("1*1*1*1*15000", APRES)


def test_ecran_avec_accents_pour_la_voix() -> None:
    assert "Maïs" in ussd.ecran_avec_accents("1", JOUR)


def test_fongbe_noms_fon_et_repli_en_francais() -> None:
    """En fongbè : noms de produits en fon ; textes sans traduction en français."""
    r = ussd.repondre("2", JOUR)
    assert "1. Gbade" in r and "2. Takin" in r
    assert "Choisissez le produit" in r  # pas encore traduit : repli en français
    assert ussd.langue_de("2*1") == "fon"
    assert ussd.langue_de("") == "fr"
    assert "23 700F" in ussd.repondre("2*1*1*1*15000", JOUR)


def test_fongbe_traduction_et_lettres_fon(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Une case fon remplie est affichée ; ɔ, ɛ, ɖ deviennent o, e, d pour l'USSD."""
    for f in prix.DATA_DIR.glob("*.csv"):
        (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    textes = (tmp_path / "textes_ussd.csv").read_text(encoding="utf-8")
    textes = textes.replace(
        "titre_produit,Choisissez le produit:,,",
        "titre_produit,Choisissez le produit:,Nǔ ɖé ɔ:,",
    )
    textes = textes.replace(
        "pied_decider,À vous de décider.,,",
        "pied_decider,À vous de décider.,{inconnue},",
    )
    (tmp_path / "textes_ussd.csv").write_text(textes, encoding="utf-8")
    monkeypatch.setattr(prix, "DATA_DIR", tmp_path)
    assert ussd.repondre("2", JOUR).startswith("CON Nu de o:")
    # Variable inconnue dans le texte fon : repli en français, et le vérificateur le signale
    assert "A vous de decider" in ussd.repondre("2*2*4*1*0", JOUR)
    assert any("pied_decider" in e for e in verifier.verifier_textes())


def test_texte_absent() -> None:
    assert ussd.t("cle_inconnue", "fon") == "cle_inconnue"


# ---------- Compréhension et canaux simulés ----------


def test_comprehension_fongbe_et_touches() -> None:
    d = parse_farmer_request("Gbadé bassine Savalou")
    assert (d.product, d.unit, d.localite) == ("mais", "bassine", "Savalou")
    assert parse_farmer_request("", dtmf_digit="2").product == "piment"
    assert parse_farmer_request("bonjour").needs_dtmf_fallback is True


def test_canal_whatsapp() -> None:
    r = handle_whatsapp_message("maïs sac", 15000, 1, JOUR)
    assert r["channel"] == "whatsapp"
    assert "Glazoué : 23 700 FCFA" in r["reply"]
    assert "8 700 FCFA" in r["reply"]


def test_canal_whatsapp_cas_limites() -> None:
    assert "Tapez 1" in handle_whatsapp_message("bonjour", aujourd_hui=JOUR)["reply"]
    assert "Aucun prix" in handle_whatsapp_message("maïs", aujourd_hui=APRES)["reply"]


def test_canal_appel() -> None:
    r = handle_voice_call("takin kg", offre_unitaire=400, aujourd_hui=JOUR)
    assert r["mode"] == "reponse"
    assert "Piment, au kg" in r["confirmation"]
    assert "Attention" in r["texte_a_lire"]
    assert "relevé du 21 novembre" in r["texte_a_lire"]


def test_canal_appel_cas_limites() -> None:
    assert handle_voice_call("rien")["mode"] == "menu_touches"
    r = handle_voice_call("", dtmf_digit="1", aujourd_hui=APRES)
    assert "jamais un prix deviné" in r["texte_a_lire"]
    sans_offre = handle_voice_call("maïs", aujourd_hui=JOUR)["texte_a_lire"]
    assert "Attention" not in sans_offre
    egale = handle_voice_call("maïs", offre_unitaire=30000, aujourd_hui=JOUR)
    assert "égale ou supérieure" in egale["texte_a_lire"]


# ---------- Données ----------


def test_donnees_de_test_valides() -> None:
    assert verifier.verifier() == []


def test_vraies_donnees_valides(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Les fichiers de data/ (ceux qui partent en ligne) restent valides."""
    monkeypatch.setattr(prix, "DATA_DIR", DONNEES_REELLES)
    assert verifier.verifier() == []
    assert verifier.resume_fraicheur()


def test_csv_excel_point_virgule(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Un CSV enregistré par Excel en français (BOM + « ; ») est lu pareil."""
    for f in prix.DATA_DIR.glob("*.csv"):
        (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    contenu = (prix.DATA_DIR / "prix.csv").read_text(encoding="utf-8")
    (tmp_path / "prix.csv").write_text(
        "﻿" + contenu.replace(",", ";"), encoding="utf-8"
    )
    monkeypatch.setattr(prix, "DATA_DIR", tmp_path)
    assert (
        prix.chercher_prix("mais", "sac", "Savalou", JOUR)["resultats"][0].net == 23700
    )


def test_verifier_signale_les_erreurs(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    for f in prix.DATA_DIR.glob("*.csv"):
        (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    with open(tmp_path / "prix.csv", "a", encoding="utf-8") as f:
        f.write("riz,Lune,tas,12F,promo,21/11/2026,X\n")
    (tmp_path / "zones.csv").write_text(
        "localite,marche,distance_km,transport_fcfa_par_kg\nSavalou,Lune,1,1\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(prix, "DATA_DIR", tmp_path)
    erreurs = " ".join(verifier.verifier())
    for mot in [
        "produit 'riz'",
        "marché 'Lune'",
        "unité 'tas'",
        "prix '12F'",
        "type_prix",
        "date",
    ]:
        assert mot in erreurs


# ---------- Routes web ----------


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(appli, "JOURNAL", tmp_path / "journal.csv")
    return TestClient(appli.app)


def test_routes(client: TestClient) -> None:
    assert client.get("/sante").json() == {"ok": True}
    assert client.get("/health").json()["status"] == "ok"
    assert "tester" in client.get("/").json()
    assert "Lecture vocale" in client.get("/simulateur").text
    r = client.post(
        "/ussd", data={"sessionId": "t1", "phoneNumber": "+254711000001", "text": ""}
    )
    assert r.text.startswith("CON")
    assert (appli.JOURNAL).read_text(encoding="utf-8").count("\n") == 2
    s = client.post("/simulateur/ussd", data={"text": "1*1"}).json()
    assert s["ecran"].startswith("CON Mais") and "Maïs" in s["a_lire"]
    assert s["langue"] == "fr"
    assert client.post("/simulateur/ussd", data={"text": "2"}).json()["langue"] == "fon"
    p = client.get(
        "/prix", params={"produit": "mais", "unite": "sac", "localite": "Savalou"}
    )
    assert p.status_code == 200
    w = client.post("/webhook/whatsapp", json={"query_text": "maïs sac"})
    assert w.json()["channel"] == "whatsapp"
    v = client.post("/webhook/voice", json={"query_text": "", "dtmf_digit": "1"})
    assert v.json()["channel"] == "appel"


def test_journal_ne_bloque_pas(monkeypatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(appli, "JOURNAL", tmp_path / "absent" / "journal.csv")
    appli.journaliser("s", "+254", "", "CON x")  # dossier absent : pas d'exception
    assert appli.masquer_numero("+254") != "+254"


# ---------- Bot WhatsApp (Twilio) ----------


@pytest.mark.parametrize(
    "texte, attendu",
    [
        ("maïs 2 sacs 15 000", (2, 15000)),
        ("gbadé sac 15000f", (1, 15000)),
        ("piment 3 kg", (3, None)),
        ("maïs sac", (1, None)),
    ],
)
def test_lire_quantite_et_offre(texte: str, attendu: tuple[float, int | None]) -> None:
    from src.whatsapp import lire_quantite_et_offre

    assert lire_quantite_et_offre(texte) == attendu


def test_reponses_whatsapp() -> None:
    from src.whatsapp import AIDE, repondre_whatsapp

    assert repondre_whatsapp("Bonjour") == AIDE
    assert repondre_whatsapp("riz").startswith("Je n'ai pas reconnu")
    r = repondre_whatsapp("maïs 2 sacs 15000", JOUR)
    assert "2 sacs" in r and "47 400 FCFA" in r and "17 400 FCFA" in r


def test_route_whatsapp(client: TestClient) -> None:
    r = client.post(
        "/whatsapp", data={"Body": "maïs sac 15000", "From": "whatsapp:+22901000000"}
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/xml")
    assert "<Response><Message>" in r.text and "Glazoué" in r.text
    assert "+22901000000" not in appli.JOURNAL.read_text(encoding="utf-8")


def test_signature_twilio(client: TestClient, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src.whatsapp import signature_twilio, signature_valide

    url = "https://exemple.azurewebsites.net/whatsapp"
    champs = {"Body": "aide", "From": "whatsapp:+229"}
    bonne = signature_twilio("secret", url, champs)
    assert signature_valide("secret", url, champs, bonne)
    assert not signature_valide("secret", url, champs, None)
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "secret")
    monkeypatch.setenv("WHATSAPP_WEBHOOK_URL", url)
    assert client.post("/whatsapp", data=champs).status_code == 403
    ok = client.post("/whatsapp", data=champs, headers={"X-Twilio-Signature": bonne})
    assert ok.status_code == 200


# ---------- Bot WhatsApp (Meta) ----------


def _notification_meta(texte: str | None) -> dict:  # type: ignore[type-arg]
    msg = {"from": "22901000000", "type": "text", "text": {"body": texte}}
    if texte is None:
        msg = {"from": "22901000000", "type": "audio"}
    return {"entry": [{"changes": [{"value": {"messages": [msg]}}]}]}


def test_verification_webhook_meta(client: TestClient, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    params = {
        "hub.mode": "subscribe",
        "hub.verify_token": "jeton",
        "hub.challenge": "123",
    }
    assert client.get("/whatsapp/meta", params=params).status_code == 403
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "jeton")
    r = client.get("/whatsapp/meta", params=params)
    assert r.status_code == 200 and r.text == "123"


def test_route_whatsapp_meta(client: TestClient, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import src.whatsapp as wa

    envoyes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        wa, "envoyer_message_meta", lambda n, t: envoyes.append((n, t)) or 200
    )
    r = client.post("/whatsapp/meta", json=_notification_meta("maïs sac 15000"))
    assert r.json() == {"traites": 1}
    assert envoyes[0][0] == "22901000000" and "Glazoué" in envoyes[0][1]
    client.post("/whatsapp/meta", json=_notification_meta(None))  # message vocal
    assert envoyes[1][1] == wa.AIDE
    statut = {"entry": [{"changes": [{"value": {"statuses": [{"status": "read"}]}}]}]}
    assert client.post("/whatsapp/meta", json=statut).json() == {"traites": 0}
    assert "22901000000" not in appli.JOURNAL.read_text(encoding="utf-8")


def test_signature_meta(client: TestClient, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import hashlib
    import hmac
    import json

    import src.whatsapp as wa

    monkeypatch.setattr(wa, "envoyer_message_meta", lambda n, t: 200)
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "secret")
    corps = json.dumps(_notification_meta("aide")).encode()
    assert client.post("/whatsapp/meta", content=corps).json() == {"traites": 0}
    sig = "sha256=" + hmac.new(b"secret", corps, hashlib.sha256).hexdigest()
    r = client.post(
        "/whatsapp/meta", content=corps, headers={"X-Hub-Signature-256": sig}
    )
    assert r.json() == {"traites": 1}


def test_envoyer_message_meta(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import src.whatsapp as wa

    appels: list[dict] = []  # type: ignore[type-arg]

    class Reponse:
        status_code = 200

    def faux_post(url: str, **kwargs) -> Reponse:  # type: ignore[no-untyped-def]
        appels.append({"url": url, **kwargs})
        return Reponse()

    monkeypatch.setattr(wa.httpx, "post", faux_post)
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "111")
    monkeypatch.setenv("WHATSAPP_TOKEN", "tok")
    assert wa.envoyer_message_meta("22901000000", "Bonjour") == 200
    assert appels[0]["url"].endswith("/111/messages")
    assert appels[0]["headers"]["Authorization"] == "Bearer tok"
    assert appels[0]["json"]["text"]["body"] == "Bonjour"


# ---------- Bot Telegram ----------


def _maj_telegram(texte: str | None, question: str | None = None) -> dict:  # type: ignore[type-arg]
    message: dict = {"message_id": 7, "chat": {"id": 123456789}}  # type: ignore[type-arg]
    if texte is not None:
        message["text"] = texte
    if question is not None:
        message["reply_to_message"] = {"text": question}
    return {"update_id": 1, "message": message}


def _bouton(donnees: str) -> dict:  # type: ignore[type-arg]
    return {
        "update_id": 2,
        "callback_query": {
            "id": "42",
            "data": donnees,
            "message": {"message_id": 9, "chat": {"id": 123456789}},
        },
    }


def _libelles(reponse: dict) -> list[str]:  # type: ignore[type-arg]
    return [ligne[0]["text"] for ligne in reponse["reply_markup"]["inline_keyboard"]]


def test_telegram_texte_libre() -> None:
    from src.telegram_bot import reponse_telegram, texte_telegram

    assert "/start" in texte_telegram("/aide")
    assert "/start" in texte_telegram("bonjour")
    r = texte_telegram("maïs 2 sacs 15000", JOUR)
    assert "47 400 FCFA" in r and "*" not in r and "_" not in r
    _, photo = reponse_telegram(_maj_telegram(None), JOUR)
    assert "Écrivez par exemple" in photo["text"]
    assert reponse_telegram({"update_id": 3, "edited_message": {}}) == ("", {})


def test_telegram_menu_langue_puis_produit() -> None:
    from src.telegram_bot import reponse_telegram

    _, accueil = reponse_telegram(_maj_telegram("/start"), JOUR)
    assert accueil["method"] == "sendMessage"
    assert _libelles(accueil) == ["Français", "Fongbè", "Yorùbá"]
    assert accueil["reply_markup"]["inline_keyboard"][1][0]["callback_data"] == "2"

    _, fon = reponse_telegram(_bouton("2"), JOUR)
    assert fon["method"] == "editMessageText" and fon["message_id"] == 9
    assert _libelles(fon)[:2] == ["Gbàdé", "Takin"]  # noms fon, avec leurs accents
    assert fon["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "2*1"
    assert _libelles(fon)[-1] == "↩ Retour"


def test_telegram_parcours_complet_avec_offre() -> None:
    from src.telegram_bot import reponse_telegram

    _, question = reponse_telegram(_bouton("1*1*1*1"), JOUR)
    assert question["reply_markup"] == {
        "force_reply": True,
        "input_field_placeholder": "15000",
    }
    assert question["text"].endswith("(réf. 1*1*1*1)")

    _, resultat = reponse_telegram(_maj_telegram("15 000", question["text"]), JOUR)
    assert "Glazoué 23 700F (21/11)" in resultat["text"]
    assert "8 700F sous Glazoué" in resultat["text"]
    assert _libelles(resultat) == ["🔁 Nouvelle recherche"]

    _, nouveau = reponse_telegram(_bouton("menu"), JOUR)
    assert _libelles(nouveau) == ["Français", "Fongbè", "Yorùbá"]


def test_telegram_boutons_invalides() -> None:
    from src.telegram_bot import reponse_telegram

    assert reponse_telegram(_bouton("1*1; rm -rf"), JOUR) == ("123456789", {})
    _, fin = reponse_telegram(_bouton("9"), JOUR)
    assert "Choix invalide" in fin["text"]
    assert reponse_telegram({"update_id": 4, "callback_query": {"data": "1"}}) == (
        "",
        {},
    )


def test_telegram_sablier(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import src.telegram_bot as tg

    appels: list[str] = []
    monkeypatch.setattr(tg.httpx, "post", lambda url, **kw: appels.append(url))
    tg.arreter_sablier("42")
    assert appels == []  # pas de jeton : rien n'est envoyé
    monkeypatch.setenv("TELEGRAM_TOKEN", "jeton")
    tg.arreter_sablier("42")
    assert appels[0].endswith("/botjeton/answerCallbackQuery")

    def panne(url: str, **kw: object) -> None:
        raise tg.httpx.ConnectError("hors ligne")

    monkeypatch.setattr(tg.httpx, "post", panne)
    tg.arreter_sablier("42")  # une panne réseau ne bloque pas la réponse


def test_route_telegram(client: TestClient, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    r = client.post("/telegram", json=_maj_telegram("maïs sac 15000"))
    corps = r.json()
    assert corps["method"] == "sendMessage" and corps["chat_id"] == "123456789"
    assert "Glazoué" in corps["text"]
    assert client.post("/telegram", json=_bouton("1")).json()["method"] == (
        "editMessageText"
    )
    journal = appli.JOURNAL.read_text(encoding="utf-8")
    assert "123456789" not in journal and "bouton:1" in journal
    assert client.post("/telegram", json={"update_id": 3}).json() == {}
    monkeypatch.setenv("TELEGRAM_SECRET", "motdepasse")
    assert client.post("/telegram", json=_maj_telegram("aide")).json() == {}
    ok = client.post(
        "/telegram",
        json=_maj_telegram("aide"),
        headers={"X-Telegram-Bot-Api-Secret-Token": "motdepasse"},
    )
    assert ok.json()["method"] == "sendMessage"


# ---------- Numéro vert simulé ----------


def _textes(parties: list[dict]) -> str:  # type: ignore[type-arg]
    return " | ".join(p.get("texte") or p.get("audio", "") for p in parties)


def test_appel_parcours_francais() -> None:
    from src import appel

    accueil = appel.etape("", JOUR)
    assert accueil["attente"] == "choix" and not accueil["fin"]
    assert "numéro vert" in _textes(accueil["parties"])
    assert "Pour Fongbè, tapez 2." in _textes(accueil["parties"])

    offre = appel.etape("1*1*1*1", JOUR)
    assert offre["attente"] == "montant"
    assert "Tapez le montant, puis la touche dièse." in _textes(offre["parties"])

    fin = appel.etape("1*1*1*1*15000", JOUR)
    texte = _textes(fin["parties"])
    assert fin["fin"] and fin["attente"] == "aucune"
    assert "Glazoué | 23700 francs, relevé du 21 novembre." in texte
    assert "8700 francs sous Glazoué" in texte and "Au revoir" in texte
    assert "Glazoué 23 700F (21/11)" in fin["transcription"]


def test_appel_mise_en_forme_orale() -> None:
    from src.appel import francais_parlable, montant_parlable, nom_lieu

    assert montant_parlable("23 700F") == "23700 francs"
    assert (
        francais_parlable("Maïs/sac (FCFA) ?\nTapez 0")
        == "Maïs au sac en francs ? Tapez 0"
    )
    assert francais_parlable("Dassa 20 900F (04/12)") == (
        "Dassa 20900 francs, relevé du 4 décembre"
    )
    assert nom_lieu("Bantè") == "lieu_bante"


def _donnees_fon(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Copie des données de test avec deux phrases traduites en fon."""
    for f in DONNEES_TEST.glob("*.csv"):
        (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    t = (tmp_path / "textes_ussd.csv").read_text(encoding="utf-8")
    t = t.replace(
        "titre_produit,Choisissez le produit:,,",
        "titre_produit,Choisissez le produit:,Sɔ́ nǔ:,",
    )
    t = t.replace(
        "pied_sous,Offre {offre}: {ecart} sous {marche}.,,",
        "pied_sous,Offre {offre}: {ecart} sous {marche}.,Nǔ {offre}: {ecart} ɖò {marche} glɔ́.,",
    )
    (tmp_path / "textes_ussd.csv").write_text(t, encoding="utf-8")


def test_appel_fon_sans_audio_reste_en_francais(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src import appel

    _donnees_fon(tmp_path)
    monkeypatch.setattr(prix, "DATA_DIR", tmp_path)
    monkeypatch.setattr(appel, "DOSSIER_AUDIO", tmp_path / "audio_absent")
    etape = appel.etape("2", JOUR)
    assert etape["langue"] == "fon"
    assert all("texte" in p for p in etape["parties"])  # jamais muet
    assert "Choisissez le produit" in _textes(etape["parties"])


def test_appel_fon_avec_audio(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src import appel

    _donnees_fon(tmp_path)
    audio = tmp_path / "audio" / "fon"
    audio.mkdir(parents=True)
    for nom in ["titre_produit_0", "produit_mais_0", "pied_sous_0", "pied_sous_1",
                "pied_sous_2", "lieu_glazoue"]:  # fmt: skip
        (audio / f"{nom}.mp3").write_bytes(b"ID3")
    monkeypatch.setattr(prix, "DATA_DIR", tmp_path)
    monkeypatch.setattr(appel, "DOSSIER_AUDIO", audio.parent)

    menu = _textes(appel.etape("2", JOUR)["parties"])
    assert (
        "/audio/fon/titre_produit_0.mp3 | /audio/fon/produit_mais_0.mp3 | tapez 1."
        in menu
    )
    assert "Takin | tapez 2." in menu  # pas d'enregistrement : libellé en français

    fin = _textes(appel.etape("2*1*1*1*15000", JOUR)["parties"])
    # pied_sous : morceaux fon + montants en français + nom du marché en fon
    assert (
        "/audio/fon/pied_sous_0.mp3 | 15000 francs | 8700 francs | "
        "/audio/fon/pied_sous_1.mp3 | /audio/fon/lieu_glazoue.mp3 | "
        "/audio/fon/pied_sous_2.mp3" in fin
    )

    (
        audio / "pied_sous_1.mp3"
    ).unlink()  # un morceau manque : phrase entière en français
    assert "8700 francs sous Glazoué" in _textes(
        appel.etape("2*1*1*1*15000", JOUR)["parties"]
    )


def test_appel_noms_de_fichiers_controles() -> None:
    from src.appel import chemin_audio

    assert chemin_audio("fon", "../../src/app.py") is None
    assert chemin_audio("fon", "../secret.mp3") is None
    assert chemin_audio("fon", "absent_0.mp3") is None
    assert chemin_audio("..", "app.py") is None  # seules fon et yo sont servies
    assert chemin_audio("fr", "titre_produit_0.mp3") is None


def test_routes_appel(client: TestClient, tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src import appel

    assert "Numéro vert" in client.get("/appel").text
    r = client.post("/appel/etape", data={"text": ""}).json()
    assert r["attente"] == "choix" and r["parties"]
    assert client.get("/audio/fon/absent_0.mp3").status_code == 404
    assert client.get("/audio/fon/..%2Fapp.py").status_code == 404
    for langue in ("fon", "yo"):
        (tmp_path / langue).mkdir()
        (tmp_path / langue / "titre_produit_0.mp3").write_bytes(b"ID3")
    monkeypatch.setattr(appel, "DOSSIER_AUDIO", tmp_path)
    for langue in ("fon", "yo"):
        ok = client.get(f"/audio/{langue}/titre_produit_0.mp3")
        assert ok.status_code == 200 and ok.headers["content-type"] == "audio/mpeg"
    assert client.get("/audio/src/app.py").status_code == 404
    assert "/appel" in client.get("/").json()["tester"]


# ---------- Ayoka (synthèse vocale fon et yoruba) ----------

BASE = "https://api-ecole.exemple"


def _faux_ayoka(etats: list[dict], synthese: dict | None = None, code: int = 202):  # type: ignore[no-untyped-def,type-arg]
    """Faux serveur Ayoka : POST synthèse, GET suivi (états successifs), GET audio."""
    import httpx

    appels: list[httpx.Request] = []
    suite = iter(etats)
    reponse_synthese = synthese or {
        "job_id": "j1",
        "poll_url": "/v1/jobs/j1",
        "status": "PENDING",
    }

    def repondre(requete: httpx.Request) -> httpx.Response:
        appels.append(requete)
        if requete.url.path.endswith("/tts/synthesize"):
            return httpx.Response(code, json=reponse_synthese)
        if "/jobs/" in requete.url.path:
            return httpx.Response(200, json=next(suite))
        return httpx.Response(200, content=b"ID3-audio")

    return httpx.Client(transport=httpx.MockTransport(repondre)), appels


TERMINE = {"status": "COMPLETED", "download_url": "https://stockage.exemple/a.mp3"}


@pytest.fixture
def cle_ayoka(monkeypatch):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("AYOKA_API_KEY", "ayoka_sk_test_x")
    monkeypatch.setenv("AYOKA_API_URL", BASE)
    for variable in ("AYOKA_KEY_HEADER", "AYOKA_VOICE_FON", "AYOKA_VOICE_YO"):
        monkeypatch.delenv(variable, raising=False)


def test_ayoka_identifiants_et_adresse(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src import ayoka

    monkeypatch.delenv("AYOKA_API_KEY", raising=False)
    monkeypatch.delenv("AYOKA_KEY_HEADER", raising=False)
    with pytest.raises(ayoka.ErreurAyoka, match="AYOKA_API_KEY"):
        ayoka.entetes()
    monkeypatch.setenv("AYOKA_API_KEY", "ayoka_sk_test_x")
    assert ayoka.entetes() == {"Authorization": "Bearer ayoka_sk_test_x"}
    monkeypatch.setenv("AYOKA_KEY_HEADER", "X-API-KEY")
    assert ayoka.entetes() == {"X-API-KEY": "ayoka_sk_test_x"}

    monkeypatch.delenv("AYOKA_API_URL", raising=False)
    assert ayoka.url_api() == "https://api.ayoka.ai/v1"
    monkeypatch.setenv("AYOKA_API_URL", "https://api-ecole.exemple/v1/")
    assert ayoka.url_api() == "https://api-ecole.exemple/v1"  # /v1 jamais doublé
    for mauvaise in ("https://…", "api-ecole.exemple", "https://a b"):
        monkeypatch.setenv("AYOKA_API_URL", mauvaise)
        with pytest.raises(ayoka.ErreurAyoka, match="pas une adresse valide"):
            ayoka.url_api()
    assert ayoka.voix_par_defaut("fon") == "aida_fon"
    assert ayoka.voix_par_defaut("yo") == "eniola_v1"


def test_ayoka_synthese_complete(tmp_path, cle_ayoka) -> None:  # type: ignore[no-untyped-def]
    import json

    from src import ayoka

    client, appels = _faux_ayoka([{"status": "PENDING"}, {"status": "RETRY"}, TERMINE])
    chemin = ayoka.synthetiser(
        client, "Sɔ́ nǔ", "fon", tmp_path / "a.mp3", dormir=lambda s: None
    )
    assert chemin.read_bytes() == b"ID3-audio"
    assert str(appels[0].url) == f"{BASE}/v1/tts/synthesize"
    assert json.loads(appels[0].content) == {
        "text": "Sɔ́ nǔ",
        "language": "fon",
        "voice_id": "aida_fon",
    }
    assert appels[0].headers["Authorization"] == "Bearer ayoka_sk_test_x"
    assert [str(a.url) for a in appels[1:4]] == [f"{BASE}/v1/jobs/j1?wait=20"] * 3
    assert str(appels[4].url) == "https://stockage.exemple/a.mp3"
    assert "Authorization" not in appels[4].headers  # lien temporaire : pas de clé


def test_ayoka_variantes_de_reponse(tmp_path, cle_ayoka, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import json

    from src import ayoka

    monkeypatch.setenv("AYOKA_DEBUG", "1")

    # Sans poll_url : suivi par job_id ; lien de téléchargement relatif ; autre voix
    monkeypatch.setenv("AYOKA_VOICE_YO", "autre_voix")
    client, appels = _faux_ayoka(
        [{"data": {"status": "COMPLETED", "result": {"download_url": "/media/b.mp3"}}}],
        synthese={"data": {"job_id": "j2"}},
    )
    ayoka.synthetiser(
        client, "Ẹ káàbọ̀", "yo", tmp_path / "b.mp3", dormir=lambda s: None
    )
    assert json.loads(appels[0].content)["voice_id"] == "autre_voix"
    assert str(appels[1].url) == f"{BASE}/v1/jobs/j2?wait=20"
    assert str(appels[2].url) == f"{BASE}/media/b.mp3"

    # Résultat déjà disponible dans la réponse de synthèse
    client, appels = _faux_ayoka([], synthese=TERMINE)
    ayoka.synthetiser(client, "Ata", "yo", tmp_path / "c.mp3")
    assert len(appels) == 2


def test_ayoka_erreurs(tmp_path, cle_ayoka) -> None:  # type: ignore[no-untyped-def]
    from src import ayoka

    rien = lambda s: None  # noqa: E731
    echec = {
        "status": "DEAD_LETTER",
        "error_code": "voice_unavailable",
        "last_error": "Voix indisponible",
    }
    client, _ = _faux_ayoka([echec])
    with pytest.raises(ayoka.ErreurAyoka, match="voice_unavailable.*Voix indisponible"):
        ayoka.synthetiser(client, "x", "fon", tmp_path / "a.mp3", dormir=rien)
    client, _ = _faux_ayoka(
        [], code=429, synthese={"detail": {"error": "quota_exceeded"}}
    )
    with pytest.raises(ayoka.ErreurAyoka, match="429 quota"):
        ayoka.synthetiser(client, "x", "fon", tmp_path / "a.mp3", dormir=rien)
    client, _ = _faux_ayoka([], synthese={"status": "PENDING"})
    with pytest.raises(ayoka.ErreurAyoka, match="sans identifiant"):
        ayoka.synthetiser(client, "x", "fon", tmp_path / "a.mp3", dormir=rien)
    client, _ = _faux_ayoka([{"status": "COMPLETED"}])
    with pytest.raises(ayoka.ErreurAyoka, match="sans lien audio"):
        ayoka.synthetiser(client, "x", "fon", tmp_path / "a.mp3", dormir=rien)
    temps = iter(range(0, 1000, 30))
    retry = {
        "status": "RETRY",
        "attempts": 6,
        "last_error": "The service is temporarily unavailable",
    }
    client, _ = _faux_ayoka([retry] * 20)
    with pytest.raises(
        ayoka.ErreurAyoka,
        match="statut RETRY, 6 tentatives, erreur Ayoka : The service",
    ):
        ayoka.synthetiser(
            client,
            "x",
            "fon",
            tmp_path / "a.mp3",
            dormir=rien,
            horloge=lambda: next(temps),
        )
    # Le fon refuse les chiffres : signalé avant tout envoi
    client, appels = _faux_ayoka([])
    with pytest.raises(ayoka.ErreurAyoka, match="toutes lettres"):
        ayoka.synthetiser(client, "nú 1 é", "fon", tmp_path / "a.mp3")
    assert appels == []
    ayoka.verifier_texte("Ẹ tẹ 0", "yo")  # le yoruba n'est pas concerné


def test_ayoka_telechargement_refuse(tmp_path, cle_ayoka) -> None:  # type: ignore[no-untyped-def]
    import httpx

    from src import ayoka

    def repondre(requete: httpx.Request) -> httpx.Response:
        if requete.url.path.endswith("/tts/synthesize"):
            return httpx.Response(202, json={"job_id": "j1"})
        if "/jobs/" in requete.url.path:
            return httpx.Response(200, json=TERMINE)
        return httpx.Response(403)

    client = httpx.Client(transport=httpx.MockTransport(repondre))
    with pytest.raises(ayoka.ErreurAyoka, match="téléchargement impossible"):
        ayoka.synthetiser(client, "x", "fon", tmp_path / "a.mp3", dormir=lambda s: None)


def test_ayoka_generer_fichiers(tmp_path, cle_ayoka) -> None:  # type: ignore[no-untyped-def]
    import httpx

    from src import ayoka

    (tmp_path / "deja.mp3").write_bytes(b"ancien")
    refus = {"mauvais": 422, "quota": 429}

    def repondre(requete: httpx.Request) -> httpx.Response:
        if requete.url.path.endswith("/tts/synthesize"):
            texte = requete.read().decode()
            for mot, code in refus.items():
                if mot in texte:
                    return httpx.Response(code, json={"detail": mot})
            return httpx.Response(202, json={"job_id": "j1"})
        if "/jobs/" in requete.url.path:
            return httpx.Response(200, json=TERMINE)
        return httpx.Response(200, content=b"ID3")

    client = httpx.Client(transport=httpx.MockTransport(repondre))
    messages: list[str] = []
    bilan = ayoka.generer_fichiers(
        [("deja", "a"), ("ok_1", "b"), ("chiffre", "nú 1"), ("ko", "mauvais"), ("stop", "quota"), ("jamais", "c")],
        tmp_path, "fon", client, afficher=messages.append, dormir=lambda s: None,
    )  # fmt: skip
    assert bilan["gardes"] == ["deja"] and bilan["crees"] == ["ok_1"]
    assert [e.split(" :")[0] for e in bilan["erreurs"]] == ["chiffre", "ko", "stop"]
    assert not (tmp_path / "jamais.mp3").exists()  # arrêt après « quota atteint »
    assert (tmp_path / "deja.mp3").read_bytes() == b"ancien"
    assert any("Arrêt" in m for m in messages)


def test_fragments_fon_memes_noms_que_le_numero_vert(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src import appel

    _donnees_fon(tmp_path)
    monkeypatch.setattr(prix, "DATA_DIR", tmp_path)
    fragments = dict(appel.fragments("fon"))
    assert fragments["titre_produit_0"] == "Sɔ́ nǔ:"
    assert fragments["produit_mais_0"] == "Gbàdé"
    assert [fragments[f"pied_sous_{i}"] for i in range(3)] == ["Nǔ", "ɖò", "glɔ́."]
    assert fragments["lieu_glazoue"] == "Glazoué" and "lieu_savalou" in fragments
    assert appel.morceaux_fixes("{a}/{b}, akwɛ gudo:") == [", akwɛ gudo:"]

    # Le numéro vert retrouve bien ces fichiers une fois générés
    audio = tmp_path / "audio" / "fon"
    audio.mkdir(parents=True)
    for nom in fragments:
        (audio / f"{nom}.mp3").write_bytes(b"ID3")
    monkeypatch.setattr(appel, "DOSSIER_AUDIO", audio.parent)
    parties = appel.etape("2*1*1*1*15000", JOUR)["parties"]
    assert "/audio/fon/pied_sous_2.mp3" in _textes(parties)


# ---------- Yoruba ----------


def test_yoruba_menu_ussd_et_repli() -> None:
    """3 = yoruba : noms traduits sans signes diacritiques, sinon repli en français."""
    assert "3. Yoruba" in ussd.repondre("", JOUR)
    assert "Yorùbá" in ussd.ecran_avec_accents("", JOUR)
    r = ussd.repondre("3", JOUR)
    assert r.startswith("CON E yan ire oko:")  # Ẹ yan irè oko
    assert "1. Agbado" in r and "2. Ata" in r
    assert ussd.langue_de("3*1") == "yo"
    assert "Vous etes pres de" in ussd.repondre("3*1*1", JOUR)  # pas traduit
    fin = ussd.repondre("3*1*1*1*15000", JOUR)
    assert "Ifilo 15 000F: o din ni 8 700F si Glazoue." in fin
    assert ussd.repondre("4", JOUR).startswith("END ")  # pas de 4e langue


def test_yoruba_verifier_variables(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    for f in DONNEES_TEST.glob("*.csv"):
        (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    fichier = tmp_path / "textes_ussd.csv"
    fichier.write_text(
        fichier.read_text(encoding="utf-8").replace("sí {marche}.", "sí ọjà."),
        encoding="utf-8",
    )
    monkeypatch.setattr(prix, "DATA_DIR", tmp_path)
    erreurs = verifier.verifier_textes()
    assert any("pied_sous" in e and "texte yo" in e for e in erreurs)
    # Un nom de marché oublié ne fait pas planter l'écran : c'est le vérificateur
    # (lancé par la GitHub Action) qui le signale avant la mise en ligne.


def test_appel_yoruba_avec_audio(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src import appel

    audio = tmp_path / "yo"
    audio.mkdir()
    for nom, _ in appel.fragments("yo"):
        (audio / f"{nom}.mp3").write_bytes(b"ID3")
    monkeypatch.setattr(appel, "DOSSIER_AUDIO", tmp_path)

    noms = dict(appel.fragments("yo"))
    assert noms["produit_mais_0"] == "Àgbàdo" and noms["touche_0"] == "Fún"
    assert [noms[f"pied_sous_{i}"] for i in range(3)] == ["Ìfilọ̀", ": ó dín ní", "sí"]

    menu = _textes(appel.etape("3", JOUR)["parties"])
    # « Fún Àgbàdo, ẹ tẹ 1 » : morceaux yo, libellé yo, touche en français
    assert "/audio/yo/titre_produit_0.mp3" in menu
    assert "/audio/yo/touche_0.mp3 | /audio/yo/produit_mais_0.mp3 | " in menu
    assert "/audio/fon/" not in menu
    fin = _textes(appel.etape("3*1*1*1*15000", JOUR)["parties"])
    assert "/audio/yo/pied_sous_1.mp3 | 8700 francs | /audio/yo/pied_sous_2.mp3 | " \
        "/audio/yo/lieu_glazoue.mp3" in fin  # fmt: skip
    # Sans enregistrement yoruba : lu en français, jamais muet
    monkeypatch.setattr(appel, "DOSSIER_AUDIO", tmp_path / "vide")
    sans_audio = appel.etape("3", JOUR)["parties"]
    assert all("texte" in p for p in sans_audio)
    assert "Choisissez le produit" in _textes(sans_audio)


def test_mots_yoruba_en_texte_libre() -> None:
    from src.fon_assistant import normalize_text

    assert normalize_text("Àgbàdo  ÀPÒ") == "agbado apo"
    assert "Maïs" in client_texte("agbado 2 apo 15000")


def client_texte(message: str) -> str:
    from src.telegram_bot import texte_telegram

    return texte_telegram(message, JOUR)


# ---------- Compréhension d'une demande libre (parcours vocal) ----------


@pytest.mark.parametrize(
    "phrase, attendu",
    [
        (
            "Maïs, quinze mille le sac, je suis à Savalou",
            ("mais", 15000, "sac", "Savalou", None),
        ),
        (
            "je vends 2 sacs de gbàdé à 15 000 F, Savalou",
            ("mais", 15000, "sac", "Savalou", 2.0),
        ),
        ("Àgbàdo àpò, Savalou, 15.000", ("mais", 15000, "sac", "Savalou", None)),
        ("takin quatre-vingt-dix mille le bol", ("piment", 90000, "bol", None, None)),
        ("Piment, mille cinq cents francs le kilo", ("piment", 1500, "kg", None, None)),
        (
            "deux cent cinquante mille pour une bassine",
            (None, 250000, "bassine", None, 1.0),
        ),
        ("soixante et onze mille àpò", (None, 71000, "sac", None, None)),
        ("Bonjour", (None, None, None, None, None)),
    ],
)
def test_comprendre_une_demande(phrase, attendu) -> None:  # type: ignore[no-untyped-def]
    from src import comprehension

    d = comprehension.comprendre(phrase)
    assert (d.produit, d.offre, d.unite, d.localite, d.quantite) == attendu


def test_comprendre_elements_manquants_et_complement() -> None:
    from src import comprehension

    d = comprehension.comprendre("takin, Savalou")
    assert d.elements_manquants() == ["offre", "unite"]
    # La réponse suivante ne contient que ce qui manquait : on complète
    d.completer(comprehension.comprendre("douze mille le sac"))
    assert (d.produit, d.offre, d.unite, d.localite) == (
        "piment",
        12000,
        "sac",
        "Savalou",
    )
    assert d.elements_manquants() == []
    assert d.texte == "takin, Savalou | douze mille le sac"
    # « zéro » n'est pas une offre : on la redemandera
    assert comprehension.comprendre("maïs zéro franc").offre is None


def test_comprendre_lit_le_vocabulaire_dans_les_fichiers(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Un produit ajouté dans les CSV est reconnu sans toucher au code."""
    from src import comprehension

    for f in DONNEES_TEST.glob("*.csv"):
        (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    with open(tmp_path / "produits.csv", "a", encoding="utf-8") as f:
        f.write("ananas,Ananas\n")
    with open(tmp_path / "textes_ussd.csv", "a", encoding="utf-8") as f:
        f.write("produit_ananas,Ananas,Anana,,Ọ̀pẹ̀ òyìnbó,\n")
    monkeypatch.setattr(prix, "DATA_DIR", tmp_path)
    assert comprehension.lexique_produits()["ope oyinbo"] == "ananas"
    d = comprehension.comprendre("Ọ̀pẹ̀ òyìnbó, 2500 F le kilo")
    assert (d.produit, d.offre, d.unite) == ("ananas", 2500, "kg")
    assert comprehension.comprendre("anana").produit == "ananas"  # fon
    assert "ope oyinbo" in comprehension.comprendre("ope oyinbo").mots_reconnus
    assert comprehension.normaliser("Porto-Novo, 15 000 F !") == "porto novo 15000 f"


# ---------- Numéro vert : parcours « dites votre demande » ----------


def test_appel_libre_parcours_complet() -> None:
    from src import appel_libre

    r = appel_libre.etape("fr")
    assert r["attente"] == "parole" and "Après le bip" in _textes(r["parties"])

    r = appel_libre.etape("fr", r["etat"], parole="takin, douze mille le sac")
    assert r["attente"] == "parole"
    assert r["etat"]["question"] == "localite"
    assert "Savalou" in _textes(r["parties"])  # la liste des localités est dite

    r = appel_libre.etape("fr", r["etat"], parole="Savalou", aujourd_hui=JOUR)
    assert r["attente"] == "confirmation"
    assert r["transcription"].startswith(
        "Vous avez dit : Piment, 12 000F le sac, à Savalou."
    )

    fin = appel_libre.etape("fr", r["etat"], touche="1", aujourd_hui=JOUR)
    from src import appel

    clavier = appel.etape("1*2*1*1*12000", JOUR)  # même demande au clavier
    assert fin["fin"] and fin["attente"] == "aucune"
    assert fin["transcription"] == clavier["transcription"]


def test_appel_libre_relances_confirmation_et_clavier() -> None:
    from src import appel_libre

    # Montant tapé au clavier en réponse à la question sur l'offre
    r = appel_libre.etape("fr", {}, parole="maïs au sac à Savalou")
    assert r["etat"]["question"] == "offre"
    r = appel_libre.etape("fr", r["etat"], parole="15000")
    assert r["attente"] == "confirmation" and r["etat"]["offre"] == 15000

    # 2 = recommencer ; une autre touche fait répéter la confirmation
    assert appel_libre.etape("fr", r["etat"], touche="2")["etat"] == {}
    repete = appel_libre.etape("fr", r["etat"], touche="7")
    assert repete["attente"] == "confirmation" and repete["etat"] == r["etat"]

    # Rien compris trois fois de suite : bascule sur le menu clavier
    etat: dict = {}  # type: ignore[type-arg]
    attentes = []
    for _ in range(3):
        r = appel_libre.etape("fr", etat, parole="euh")
        etat, attentes = r["etat"], attentes + [r["attente"]]
    assert attentes == ["parole", "parole", "clavier"]
    assert "Passons au menu du clavier" in _textes(r["parties"])
    assert appel_libre.etape("xx")["langue"] == "fr"


def test_appel_libre_yoruba_et_route(client: TestClient) -> None:
    from src import appel_libre

    r = appel_libre.etape("yo", {}, parole="Àgbàdo àpò 15000 Savalou")
    assert r["attente"] == "confirmation"
    assert r["transcription"].startswith(
        "Ẹ sọ pé: Àgbàdo, 15 000F fún àpò kan, ní Savalou."
    )

    reponse = client.post(
        "/appel/libre", json={"langue": "fr", "etat": {}, "parole": "piment"}
    )
    assert reponse.status_code == 200
    assert reponse.json()["etat"]["question"] == "offre"
    trop_long = client.post("/appel/libre", json={"parole": "x" * 600})
    assert trop_long.status_code == 422


def test_colonne_en_trop_ne_fait_pas_planter(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    for f in DONNEES_TEST.glob("*.csv"):
        (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    with open(tmp_path / "textes_ussd.csv", "a", encoding="utf-8") as f:
        f.write("retour,Retour,Lɛkɔ,,Padà,,colonne en trop\n")
    monkeypatch.setattr(prix, "DATA_DIR", tmp_path)
    assert ussd.repondre("1", JOUR).startswith("CON ")  # le service répond
    assert any(
        "textes_ussd.csv" in e and "colonnes" in e for e in verifier.verifier_textes()
    )


def test_localites_avec_commune_entre_parentheses(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src import comprehension

    for f in DONNEES_TEST.glob("*.csv"):
        (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    with open(tmp_path / "zones.csv", "a", encoding="utf-8") as f:
        f.write("Kpedekpo (Zagnanado),Glazoue,95,13\n")
    monkeypatch.setattr(prix, "DATA_DIR", tmp_path)
    for phrase in ("je suis à Kpédékpo", "Zagnanado", "kpedekpo zagnanado"):
        assert comprehension.comprendre(phrase).localite == "Kpedekpo (Zagnanado)"


def test_conversion_releve_agroflux() -> None:
    import importlib.util

    chemin = Path(__file__).resolve().parent.parent / "outils" / "convertir_agroflux.py"
    spec = importlib.util.spec_from_file_location("convertir_agroflux", chemin)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]

    def ligne(
        variete: str, unite: str, prix_: str, type_prix: str = "gros"
    ) -> dict[str, str]:
        return {"produit": "mais", "variete": variete, "marche": "Glazoue", "unite": unite,
                "prix_fcfa": prix_, "type_prix": type_prix, "date_releve": "2026-11-20"}  # fmt: skip

    table = {
        ("mais", "*", "togolo"): (0.75, True),
        ("mais", "vieux", "togolo"): (0.75, False),
    }
    lignes, messages = module.convertir(
        [
            ligne("blanc", "bassine (40 togolo)", "6000", "demi-gros"),  # 200 F/kg
            ligne("jaune", "bassine (40 togolo)", "7500"),  # 250 F/kg
            ligne("rouge", "bassine (40 togolo)", "9000"),  # 300 F/kg
            ligne("vieux", "bassine (40 togolo)", "1"),  # variété écartée
            ligne("blanc", "bassine", "5000"),  # pas de quantité
            ligne("blanc", "tas (3 boites)", "500"),  # mesure inconnue
        ],
        table,
    )
    assert lignes == [{"produit": "mais", "marche": "Glazoue", "unite": "kg", "prix_fcfa": "250",
                       "type_prix": "gros", "date_releve": "2026-11-20",
                       "source": "AgroFlux (blanc, jaune, rouge)"}]  # fmt: skip
    assert len(messages) == 3
