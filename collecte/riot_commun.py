#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Nexus Meta : outils communs aux scripts de collecte (verifier_rangs.py et relever.py).
Ce fichier ne se lance pas tout seul : gardez-le dans le même dossier que les deux autres.

La clé de Riot se lit dans la variable RIOT_API_KEY (tapée par vous dans PowerShell).
Elle n'est jamais écrite dans un fichier, jamais affichée, et n'est envoyée qu'à api.riotgames.com.
"""
import os, sys, json, time, hashlib, threading, urllib.request, urllib.parse, urllib.error
from collections import deque
from datetime import datetime

try:
    sys.stdout.reconfigure(errors='replace')  # la console Windows n'affiche pas tous les noms
    sys.stderr.reconfigure(errors='replace')
except Exception:
    pass

# --- serveurs de jeu (plateformes) et régions de Riot (routage) ---
CLUSTER = {'br1': 'americas', 'na1': 'americas', 'la1': 'americas', 'la2': 'americas',
           'kr': 'asia', 'jp1': 'asia',
           'eun1': 'europe', 'euw1': 'europe', 'me1': 'europe', 'tr1': 'europe', 'ru': 'europe',
           'oc1': 'sea', 'sg2': 'sea', 'tw2': 'sea', 'vn2': 'sea', 'ph2': 'sea', 'th2': 'sea'}
# noms de serveur de LeagueOfGraphs -> plateforme de Riot
PLATEFORME = {'euw': 'euw1', 'eune': 'eun1', 'eun': 'eun1', 'na': 'na1', 'kr': 'kr', 'br': 'br1', 'lan': 'la1',
              'las': 'la2', 'oce': 'oc1', 'tr': 'tr1', 'ru': 'ru', 'jp': 'jp1', 'me': 'me1', 'vn': 'vn2',
              'tw': 'tw2', 'sg': 'sg2', 'ph': 'ph2', 'th': 'th2'}
# l'API des comptes n'existe que pour trois régions (la région « sea » passe par « asia »)
CLUSTER_COMPTE = {'europe': 'europe', 'americas': 'americas', 'asia': 'asia', 'sea': 'asia'}
ORDRE_RANGS = ['IRON', 'BRONZE', 'SILVER', 'GOLD', 'PLATINUM', 'EMERALD', 'DIAMOND', 'MASTER', 'GRANDMASTER', 'CHALLENGER']
QUEUE_SOLO = 420

KEY = os.environ.get('RIOT_API_KEY', '').strip()
TEST_BASE = os.environ.get('NEXUS_TEST_BASE', '').strip()  # sert seulement aux essais sans connexion
CACHE = os.path.join(os.getcwd(), 'cache_riot')
JOUR = datetime.now().strftime('%Y%m%d')   # les listes de parties et les rangs sont relus chaque jour

LOCK = threading.RLock()   # protège les résultats partagés et l'affichage
STOP = threading.Event()   # demande d'arrêt (Ctrl+C ou clé refusée)
_stamps = {}               # une file d'horodatages par région ou serveur
_tlock = threading.Lock()


class KeyRefused(Exception):
    pass


def say(msg):
    with LOCK:
        print(msg)
        sys.stdout.flush()


def verifier_cle():
    """Arrête le programme avec un message clair si la clé n'est pas là."""
    if not KEY.startswith('RGAPI-') and not TEST_BASE:
        print("La clé de Riot n'est pas trouvée. Dans cette fenêtre PowerShell, tapez d'abord :")
        print('    $env:RIOT_API_KEY = "RGAPI-votre-clé"')
        print('puis relancez la même commande.')
        sys.exit(1)


def plateforme_de(region_texte):
    """'EUW', 'euw1', 'Kr'... -> 'euw1', 'kr'. Vide si inconnu."""
    r = (region_texte or '').strip().lower()
    if r in CLUSTER:
        return r
    return PLATEFORME.get(r, '')


def throttle(seau):
    """Reste sous 18 requêtes par seconde et 95 toutes les 2 minutes pour CHAQUE région (limites de la clé)."""
    if TEST_BASE:
        return
    while True:
        with _tlock:
            dq = _stamps.setdefault(seau, deque())
            now = time.time()
            while dq and now - dq[0] > 121:
                dq.popleft()
            recent_1s = sum(1 for t in dq if now - t < 1.05)
            if len(dq) >= 95:
                wait = dq[0] + 121 - now
            elif recent_1s >= 18:
                wait = 0.3
            else:
                dq.append(now)
                return
        time.sleep(max(wait, 0.05))


def appel(hote, path, params=None, seau=None):
    """Un appel à l'API (hote = région ou serveur, par exemple 'europe' ou 'euw1').
    Renvoie le JSON, ou None si la page n'existe pas (404). Attend et recommence si Riot demande de patienter."""
    qs = ('?' + urllib.parse.urlencode(params)) if params else ''
    url = (TEST_BASE if TEST_BASE else 'https://%s.api.riotgames.com' % hote) + path + qs
    for attempt in range(6):
        if STOP.is_set():
            return None
        throttle(seau or hote)
        req = urllib.request.Request(url, headers={'X-Riot-Token': KEY, 'User-Agent': 'nexus-meta-releve/3.0',
                                                   'Accept': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (401, 403):
                raise KeyRefused()
            if e.code == 429:
                wait = int(e.headers.get('Retry-After', '10') or 10) + 1
                say('   (%s) Riot demande de patienter %d s ...' % (hote, wait))
                time.sleep(wait)
                continue
            if e.code >= 500:
                time.sleep(3 * (attempt + 1))
                continue
            say('   Réponse inattendue %d pour %s' % (e.code, path.split('?')[0][:70]))
            return None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            say('   Problème de connexion (%s), nouvel essai ...' % getattr(e, 'reason', e))
            time.sleep(5 * (attempt + 1))
    return None


def cached(name, producer):
    """Garde le résultat dans le dossier cache_riot : si on relance, ce qui est déjà lu n'est pas relu."""
    os.makedirs(CACHE, exist_ok=True)
    f = os.path.join(CACHE, name + '.json')
    if os.path.exists(f):
        try:
            with open(f, encoding='utf-8') as h:
                return json.load(h)
        except Exception:
            pass
    val = producer()
    if val is not None:
        tmp = '%s.%d.tmp' % (f, threading.get_ident())
        with open(tmp, 'w', encoding='utf-8') as h:
            json.dump(val, h, ensure_ascii=False)
        os.replace(tmp, f)
    return val


def court(s):
    return hashlib.md5(s.encode('utf-8')).hexdigest()[:12]


def q(s):
    return urllib.parse.quote(s, safe='')


# --- comptes ---
def trouver_compte(riot_id, cluster):
    """PUUID d'un joueur à partir de « Nom#Tag ». Les comptes sont les mêmes dans toutes les régions."""
    nom, tag = riot_id.split('#', 1)
    path = '/riot/account/v1/accounts/by-riot-id/%s/%s' % (q(nom), q(tag))
    acc = appel(CLUSTER_COMPTE.get(cluster, 'europe'), path)
    if acc is None and CLUSTER_COMPTE.get(cluster, 'europe') != 'europe':
        acc = appel('europe', path)   # deuxième essai par l'Europe
    return acc


def trouver_region(puuid):
    return appel('europe', '/riot/account/v1/region/by-game/lol/by-puuid/%s' % q(puuid))


def resoudre(riot_id, region_texte=''):
    """Compte d'un joueur : (puuid, plateforme). La plateforme vient de LeagueOfGraphs si elle est connue
    (une requête de moins), sinon de Riot. Tout est gardé dans le cache."""
    if '#' not in riot_id:
        return None, ''
    plat = plateforme_de(region_texte)
    cl = CLUSTER.get(plat, 'europe')
    acc = cached('compte_' + court(riot_id), lambda: trouver_compte(riot_id, cl))
    if not acc or 'puuid' not in acc:
        return None, ''
    puuid = acc['puuid']
    if not plat:
        reg = cached('region_' + court(puuid), lambda: trouver_region(puuid))
        plat = ((reg or {}).get('region', '') or '').lower()
    return puuid, plat


def charger_candidats(chemin):
    """Lit candidats_<champion>.json : {'champion': 'Renekton', 'voie': 'top', 'joueurs': [{'riotId': 'Nom#TAG', 'region': 'euw'}, ...]}"""
    with open(chemin, encoding='utf-8') as h:
        d = json.load(h)
    joueurs, vus = [], set()
    for j in d.get('joueurs', []):
        if isinstance(j, str):
            j = {'riotId': j}
        rid = (j.get('riotId') or '').strip()
        if '#' not in rid or rid in vus:
            continue
        vus.add(rid)
        joueurs.append({'riotId': rid, 'region': (j.get('region') or '').strip()})
    return d.get('champion', ''), d.get('voie', ''), joueurs
