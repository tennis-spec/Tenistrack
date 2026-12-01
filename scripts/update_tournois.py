import json
import os
import re
import smtplib
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.request import Request, urlopen
from playwright.sync_api import sync_playwright

# --- PARAMÈTRES DE TA RECHERCHE TEN'UP ---
VILLE = "Clamart"
LAT = "48.796102"
LNG = "2.25475"
DISTANCE_KM = 30
CATEGORIES_AGE = "160"   # 15/16 ans
CLASSEMENTS = "120"      # Classement 30
JOURS_GLISSANTS = 180    # 6 mois glissants
MAX_PAGES = 10

FICHIER_TOURNOIS = "tournois.json"
FICHIER_MEMOIRE = "seen_tournois.json"

# Nettoyage automatique des espaces et retours à la ligne invisibles
GMAIL_USER = os.environ.get("GMAIL_USER", "").strip()
GMAIL_APP_PASSWORD = "".join(os.environ.get("GMAIL_APP_PASSWORD", "").split())
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()

MOIS_FR = [
    "janv.", "févr.", "mars", "avr.", "mai", "juin",
    "juil.", "août", "sept.", "oct.", "nov.", "déc."
]


def construire_url(page_num: int) -> str:
    aujourd_hui = datetime.now(timezone.utc)
    debut = aujourd_hui.strftime("%Y-%m-%d")
    fin = (aujourd_hui + timedelta(days=JOURS_GLISSANTS)).strftime("%Y-%m-%d")
    return (
        "https://tenup.fft.fr/recherche/tournois/resultats"
        f"?searchType=ville&pratique=TENNIS&ville={VILLE}&lat={LAT}&lng={LNG}"
        f"&distance={DISTANCE_KM}&dateDebut={debut}&dateFin={fin}"
        f"&utiliserMesDonnees=false&categoriesAge={CATEGORIES_AGE}"
        f"&classements={CLASSEMENTS}&sort=DISTANCE&page={page_num}"
    )


def convertir_date_fr(date_fr: str) -> str:
    jour, mois, annee = date_fr.split("/")
    return f"{annee}-{mois}-{jour}"


def estimer_minutes(distance_txt: str) -> tuple[int, float]:
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*(km|m)\b", distance_txt, re.IGNORECASE)
    if not match:
        return 25, 0.0
    valeur = float(match.group(1).replace(",", "."))
    unite = match.group(2).lower()
    dist_km = valeur / 1000.0 if unite == "m" else valeur
    mins = max(5, round(dist_km * 1.8 + 5))
    return mins, round(dist_km, 1)


def detecter_format(titre: str) -> str:
    t = titre.upper()
    if "TMC" in t:
        return "TMC"
    if "OPEN" in t:
        return "Open"
    if "GALAXIE" in t or "VERT" in t:
        return "Galaxie"
    return "Tournoi"


def scraper_tenup() -> list[dict]:
    tournois = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            locale="fr-FR",
            viewport={"width": 1280, "height": 900},
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()

        for num_page in range(1, MAX_PAGES + 1):
            url = construire_url(num_page)
            print(f"Chargement page {num_page}...")
            page.goto(url, wait_until="domcontentloaded", timeout=60000)

            try:
                page.wait_for_selector('a[href*="/tournoi/"]', timeout=45000)
            except Exception:
                print(f"Fin des résultats à la page {num_page}.")
                break

            page.wait_for_timeout(1500)
            cartes = page.locator('a[href*="/tournoi/"]').all()
            nouveaux_sur_page = 0

            for carte in cartes:
                href = carte.get_attribute("href") or ""
                match_id = re.search(r"/tournoi/(\d+)", href)
                if not match_id:
                    continue

                tid = f"tenup_{match_id.group(1)}"
                if tid in tournois:
                    continue

                lignes = [l.strip() for l in carte.inner_text().splitlines() if l.strip()]
                if not lignes:
                    continue

                titre = lignes[0]
                distance_txt = next(
                    (l for l in lignes if re.search(r"^\d+(?:[.,]\d+)?\s*(?:km|m)$", l, re.I)),
                    ""
                )
                dates_txt = next(
                    (l for l in lignes if re.search(r"\d{2}/\d{2}/\d{4}", l)),
                    ""
                )

                autres = [
                    l for l in lignes[1:]
                    if l not in {distance_txt, dates_txt} and len(l) > 1
                ]
                ville = autres[0].title() if len(autres) >= 1 else "Île-de-France"
                club = autres[1] if len(autres) >= 2 else ville

                dates_trouvees = re.findall(r"\d{2}/\d{2}/\d{4}", dates_txt)
                if dates_trouvees:
                    start = convertir_date_fr(dates_trouvees[0])
                    end = convertir_date_fr(dates_trouvees[-1])
                else:
                    start = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                    end = start

                mins, dist_km = estimer_minutes(distance_txt)
                lien_complet = href if href.startswith("http") else f"https://tenup.fft.fr{href}"

                tournois[tid] = {
                    "id": tid,
                    "name": titre,
                    "club": club,
                    "city": ville,
                    "mins": mins,
                    "start": start,
                    "end": end,
                    "month": start[:7],
                    "cat": "15/16",
                    "surface": "Dur / Terre",
                    "format": detecter_format(titre),
                    "url": lien_complet.split("?")[0],
                    "notes": f"{distance_txt or f'{dist_km} km'} • Ajouté automatiquement par le robot (Ten'Up)",
                    "dates_fr": dates_txt,
                    "distance_fr": distance_txt,
                }
                nouveaux_sur_page += 1

            print(f"Page {num_page} : {nouveaux_sur_page} tournoi(s) trouvé(s).")
            if nouveaux_sur_page == 0:
                break

        browser.close()

    return list(tournois.values())


def envoyer_email(nouveaux: list[dict]):
    if not GMAIL_USER or not GMAIL_APP_PASSWORD:
        print("Secrets Gmail manquants : e-mail ignoré.")
        return

    lignes_html = []
    for t in nouveaux:
        lignes_html.append(f"""
        <tr>
          <td style="padding:12px 8px;border-bottom:1px solid #e5e7eb;">
            <a href="{t['url']}" style="color:#1d4ed8;font-weight:bold;text-decoration:none;font-size:15px;">
              {t['name']}
            </a><br>
            <span style="color:#4b5563;font-size:12px;">
              {t['club']} — {t['city']} • <strong>{t.get('distance_fr') or f"{t['mins']} min"}</strong>
            </span>
          </td>
          <td style="padding:12px 8px;border-bottom:1px solid #e5e7eb;color:#111827;font-size:13px;white-space:nowrap;">
            {t.get('dates_fr') or t['start']}
          </td>
        </tr>
        """)

    html = f"""
    <div style="font-family:Arial,sans-serif;max-width:650px;margin:auto;color:#111827;">
      <h2 style="margin-bottom:4px;">{len(nouveaux)} nouveau(x) tournoi(s)</h2>
      <p style="color:#6b7280;font-size:13px;margin-top:0;">
        {VILLE} • {DISTANCE_KM} km • 6 mois glissants • Simple Messieurs • 15/16 ans (Classement 30)
      </p>
      <table style="width:100%;border-collapse:collapse;margin-top:16px;">
        {''.join(lignes_html)}
      </table>
      <p style="margin-top:18px;">
        <a href="{construire_url(1)}" style="color:#1d4ed8;font-size:13px;">Ouvrir Ten'Up</a>
      </p>
    </div>
    """

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Ten'Up — {len(nouveaux)} nouveau(x) tournoi(s)"
    msg["From"] = GMAIL_USER
    msg["To"] = GMAIL_USER
    msg.attach(MIMEText(html, "html", "utf-8"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server:
            server.login(GMAIL_USER, GMAIL_APP_PASSWORD)
            server.send_message(msg)
    except smtplib.SMTPServerDisconnected:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=20) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(GMAIL_USER, GMAIL_APP_PASSWORD)
            server.send_message(msg)

    print("E-mail de notification envoyé !")


def envoyer_push(nouveaux: list[dict]):
    if not NTFY_TOPIC:
        print("Secret NTFY_TOPIC absent : notification push ignorée.")
        return
    corps = "\n".join(
        f"• {t['name']} ({t.get('distance_fr', '')}) — {t.get('dates_fr', t['start'])}"
        for t in nouveaux[:5]
    )
    req = Request(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=corps.encode("utf-8"),
        headers={"Title": f"TennisTrack : {len(nouveaux)} nouveau(x) tournoi(s)".encode("utf-8")},
        method="POST",
    )
    urlopen(req, timeout=15)
    print("Notification Push ntfy envoyée !")


def main():
    tournois_tenup = scraper_tenup()
    print(f"Total Ten'Up récupéré : {len(tournois_tenup)} tournoi(s).")

    if not tournois_tenup:
        print("Aucun tournoi récupéré : arrêt sans écraser tournois.json.")
        return

    tournois_manuels = []
    if os.path.exists(FICHIER_TOURNOIS):
        try:
            with open(FICHIER_TOURNOIS, "r", encoding="utf-8") as f:
                ancien = json.load(f)
            for t in ancien.get("tournois", []):
                tid = str(t.get("id", ""))
                if not tid.startswith("auto_") and not tid.startswith("tenup_"):
                    tournois_manuels.append(t)
        except Exception as e:
            print(f"Lecture ancien tournois.json ignorée : {e}")

    tournois_propres = [
        {k: v for k, v in t.items() if k not in {"dates_fr", "distance_fr"}}
        for t in tournois_tenup
    ]

    now = datetime.now(timezone.utc)
    updated_label = f"{now.day:02d} {MOIS_FR[now.month - 1]} {now.year}"

    payload = {
        "updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "updated_label": updated_label,
        "source": "Base vérifiée + Robot automatique Ten'Up",
        "tournois": tournois_manuels + tournois_propres,
    }
    with open(FICHIER_TOURNOIS, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    premier_lancement = not os.path.exists(FICHIER_MEMOIRE)
    deja_vus = set()
    if not premier_lancement:
        with open(FICHIER_MEMOIRE, "r", encoding="utf-8") as f:
            deja_vus = set(json.load(f))

    nouveaux = [t for t in tournois_tenup if t["id"] not in deja_vus]

    tous_ids = sorted(deja_vus.union(t["id"] for t in tournois_tenup))
    with open(FICHIER_MEMOIRE, "w", encoding="utf-8") as f:
        json.dump(tous_ids, f, ensure_ascii=False, indent=2)

    if premier_lancement:
        print(f"Initialisation terminée : {len(tournois_tenup)} tournois enregistrés.")
    elif nouveaux:
        print(f"{len(nouveaux)} nouveau(x) tournoi(s) détecté(s) !")
        try:
            envoyer_email(nouveaux)
        except Exception as e:
            print(f"Erreur envoi e-mail (vérifie GMAIL_USER / GMAIL_APP_PASSWORD) : {e}")
        try:
            envoyer_push(nouveaux)
        except Exception as e:
            print(f"Erreur envoi push ntfy : {e}")
    else:
        print("Aucun nouveau tournoi depuis le dernier passage.")


if __name__ == "__main__":
    main()
