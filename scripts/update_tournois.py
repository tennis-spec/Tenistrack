import json
import os
import re
import smtplib
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE = "https://www.123tennis.fr"
DEPS = os.getenv("DEPARTEMENTS", "92,91,78,75,94").split(",")
MAX_PAGES = 15
FILTRE = os.getenv("FILTRE", "")
FICHIER = Path("alertes_tournois.json")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
UA += "AppleWebKit/537.36 (KHTML, like Gecko) "
UA += "Chrome/124.0 Safari/537.36"


def log(msg):
    print(msg, flush=True)


def telecharger(session, url):
    for essai in range(3):
        try:
            r = session.get(url, timeout=20)
            r.raise_for_status()
            return r.text
        except Exception as e:
            log("Erreur " + url + " : " + str(e)[:150])
            time.sleep(3 * (essai + 1))
    return None


def extraire(html, url_page):
    soup = BeautifulSoup(html, "html.parser")
    trouves = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        bas = href.lower()
        if "tournoi" not in bas:
            continue
        if "departement" in bas or "page=" in bas:
            continue
        if not re.search(r"\d{3,}", href):
            continue
        url = urljoin(url_page, href).split("#")[0]
        noeud = a
        for _ in range(4):
            p = noeud.parent
            if p is None:
                break
            if len(p.get_text(" ", strip=True)) > 500:
                break
            noeud = p
        texte = " ".join(noeud.get_text(" ", strip=True).split())
        titre = " ".join(a.get_text(" ", strip=True).split())
        if FILTRE and not re.search(FILTRE, texte, re.I):
            continue
        trouves[url] = {
            "titre": titre or texte[:100],
            "texte": texte[:300],
            "url": url,
        }
    return trouves


def envoyer_mail(sujet, corps):
    user = os.getenv("GMAIL_USER")
    mdp = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "")
    if not user or not mdp:
        log("Secrets Gmail manquants")
        return False
    try:
        msg = EmailMessage()
        msg["Subject"] = sujet
        msg["From"] = user
        msg["To"] = user
        msg.set_content(corps)
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
            s.login(user, mdp)
            s.send_message(msg)
        log("Email envoye : " + sujet)
        return True
    except Exception as e:
        log("Email impossible : " + str(e))
        return False


def charger():
    if FICHIER.exists():
        try:
            return json.loads(FICHIER.read_text(encoding="utf-8"))
        except Exception:
            log("Fichier illisible, base vide")
    return {"tournois": {}, "echecs": 0}


def sauver(etat):
    etat["maj"] = datetime.now().isoformat(timespec="seconds")
    texte = json.dumps(etat, ensure_ascii=False, indent=2)
    FICHIER.write_text(texte, encoding="utf-8")


def main():
    log("Debut du script")
    premier = not FICHIER.exists()
    etat = charger()
    session = requests.Session()
    session.headers["User-Agent"] = UA
    session.headers["Accept-Language"] = "fr-FR,fr;q=0.9"

    trouves = {}
    pages_ok = 0
    for dep in DEPS:
        for page in range(1, MAX_PAGES + 1):
            url = BASE + "/tournois-tennis-departement-" + dep.strip() + ".html"
            if page > 1:
                url += "?page=" + str(page)
            html = telecharger(session, url)
            if html is None:
                break
            pages_ok += 1
            sur_page = extraire(html, url)
            if not any(u not in trouves for u in sur_page):
                break
            trouves.update(sur_page)
            time.sleep(1.5)

    log(str(pages_ok) + " page(s) lue(s), " + str(len(trouves)) + " tournoi(s)")

    if not trouves:
        etat["echecs"] = etat.get("echecs", 0) + 1
        log("Rien recupere (site bloque ou change). Donnees conservees.")
        if etat["echecs"] == 3:
            envoyer_mail("Suivi tournois : probleme", "3 echecs de suite.")
        sauver(etat)
        return

    etat["echecs"] = 0
    connus = etat["tournois"]
    nouveaux = [t for u, t in trouves.items() if u not in connus]
    date = datetime.now().strftime("%Y-%m-%d")

    if premier:
        for t in trouves.values():
            t["vu_le"] = date
        connus.update(trouves)
        n = str(len(trouves))
        envoyer_mail("Suivi des tournois active", n + " tournois en base.")
    elif nouveaux:
        blocs = []
        for t in nouveaux:
            blocs.append(t["titre"] + "\n" + t["texte"] + "\n" + t["url"])
        sujet = str(len(nouveaux)) + " nouveau(x) tournoi(s)"
        if envoyer_mail(sujet, "\n\n".join(blocs)):
            for t in nouveaux:
                t["vu_le"] = date
                connus[t["url"]] = t
    else:
        log("Aucun nouveau tournoi")
    sauver(etat)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log("Erreur inattendue : " + str(e))
