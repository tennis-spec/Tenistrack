#!/usr/bin/env python3
"""Alerte email à chaque nouveau tournoi sur 123tennis.fr."""
import json
import os
import re
import smtplib
import time
import traceback
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE = "https://www.123tennis.fr"
DEPARTEMENTS = [d.strip() for d in os.getenv("DEPARTEMENTS", "92,91,78,75,94").split(",") if d.strip()]
MAX_PAGES = int(os.getenv("MAX_PAGES", "15"))
FILTRE = os.getenv("FILTRE", "").strip()
PAUSE = 1.5
FICHIER = Path("alertes_tournois.json")


def avertir(msg):
    print(f"::warning::{msg}")


def creer_session():
    s = requests.Session()
    retry = Retry(total=3, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504), allowed_methods=("GET",))
    s.mount("https://", HTTPAdapter(max_retries=retry))
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9",        "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.5",
    })
