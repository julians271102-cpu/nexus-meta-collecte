#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Nexus Meta : trouve les joueurs candidats d'un ou plusieurs champions SANS LeagueOfGraphs, avec l'API de Riot seule.

Méthode :
1. Liste des joueurs Challenger et Grandmaster (classée solo) de chaque serveur (League-V4, 2 requêtes par serveur).
2. Pour chacun, ses 5 champions les plus joués à vie (Champion-Mastery-V4, 1 requête par joueur, gardée 7 jours).
3. Candidats d'un champion = les joueurs qui l'ont dans leurs 5 champions principaux. Leur nom (Riot ID) est lu
   avec Account-V1 (1 requête par candidat).
Résultat, pour chaque champion : candidats_<id>.json et rangs_<id>.json (le rang vient directement de la liste
Challenger ou Grandmaster), prêts pour relever.py. La règle « au moins 50 % des parties sur le champion »
est appliquée ensuite, sur les parties réellement lues.

Utilisation : python chercher_candidats.py alistar ambessa amumu anivia
Option --jours N : ignore les candidats qui n'ont pas joué le champion depuis N jours (30 par défaut, 0 = jamais),
d'après la date de dernière partie donnée par Champion-Mastery-V4.
Option --master N : ajoute les N meilleurs joueurs Master (par LP) de chaque serveur, les plus proches du rang
Grandmaster (seulement quand l'utilisateur l'a accepté pour un champion).
(les noms sont ceux de Riot, sans espace ni apostrophe : aurelionsol, belveth, kaisa, monkeyking...)
"""
import json, os, sys, threading, time, urllib.request
import riot_commun as rc
from riot_commun import say, LOCK, STOP, KeyRefused

PLATEFORMES = ['euw1', 'eun1', 'tr1', 'ru', 'me1', 'kr', 'jp1', 'na1', 'br1', 'la1', 'la2', 'oc1', 'sg2', 'tw2', 'vn2']
NOM_SERVEUR = {v: k for k, v in rc.PLATEFORME.items() if k not in ('eun',)}
TOP = 5
SEMAINE = time.strftime('%Y%W')


def champions_ddragon():
    """{'alistar': ('Alistar', 12), ...} d'après Data Dragon (clé en minuscules = identifiant de Riot)."""
    if rc.TEST_BASE:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'champions_test.json'), encoding='utf-8') as h:
            data = json.load(h)
    else:
        v = json.load(urllib.request.urlopen('https://ddragon.leagueoflegends.com/api/versions.json', timeout=30))[0]
        data = json.load(urllib.request.urlopen(
            'https://ddragon.leagueoflegends.com/cdn/%s/data/en_US/champion.json' % v, timeout=30))['data']
    return {cid.lower(): (cid, int(c['key'])) for cid, c in data.items()}


def ligue(plat, nom):
    return rc.cached('ligue_%s_%s_%s' % (nom, plat, rc.JOUR),
                     lambda: rc.appel(plat, '/lol/league/v4/%sleagues/by-queue/RANKED_SOLO_5x5' % nom))


def maitrises(plat, puuid):
    return rc.cached('maitrise_%s_%s' % (SEMAINE, rc.court(puuid)),
                     lambda: rc.appel(plat, '/lol/champion-mastery/v4/champion-masteries/by-puuid/%s/top' % rc.q(puuid),
                                      {'count': TOP}))


def nom_du_compte(plat, puuid):
    cl = rc.CLUSTER_COMPTE.get(rc.CLUSTER.get(plat, 'europe'), 'europe')
    return rc.cached('nom_' + rc.court(puuid),
                     lambda: rc.appel(cl, '/riot/account/v1/accounts/by-puuid/' + rc.q(puuid)))


def main():
    master = 0
    if '--master' in sys.argv:
        i = sys.argv.index('--master')
        master = int(sys.argv[i + 1])
        del sys.argv[i:i + 2]
    jours = 30
    if '--jours' in sys.argv:
        i = sys.argv.index('--jours')
        jours = int(sys.argv[i + 1])
        del sys.argv[i:i + 2]
    limite = (time.time() - jours * 86400) * 1000 if jours else 0
    ignores = {}
    noms = [a.lower().replace(' ', '').replace("'", '').replace('’', '') for a in sys.argv[1:] if not a.startswith('-')]
    if not noms:
        print(__doc__)
        return 2
    rc.verifier_cle()
    champs = champions_ddragon()
    inconnus = [n for n in noms if n not in champs]
    if inconnus:
        say('Champion inconnu : %s (écrire le nom de Riot, par exemple aurelionsol, belveth, monkeyking).' % ', '.join(inconnus))
        return 2
    cibles = {champs[n][1]: n for n in noms}
    trouves = {n: {} for n in noms}   # nom -> puuid -> infos
    compteur = {'n': 0, 'total': 0}

    def travail(plat):
        try:
            joueurs = []
            for nom in ('challenger', 'grandmaster') + (('master',) if master else ()):
                lg = ligue(plat, nom) or {}
                ent = lg.get('entries', [])
                if nom == 'master':
                    ent = sorted(ent, key=lambda e: -(e.get('leaguePoints') or 0))[:master]
                for e in ent:
                    if e.get('puuid'):
                        joueurs.append((e['puuid'], lg.get('tier', nom.upper()), e.get('leaguePoints', 0),
                                        e.get('wins', 0), e.get('losses', 0)))
            with LOCK:
                compteur['total'] += len(joueurs)
            say('%s : %d joueurs Challenger ou Grandmaster' % (plat, len(joueurs)))
            for i, (puuid, tier, lp, w, l) in enumerate(joueurs):
                if STOP.is_set():
                    return
                m = maitrises(plat, puuid) or []
                for pos, x in enumerate(m):
                    n = cibles.get(x.get('championId'))
                    if n and limite and (x.get('lastPlayTime') or 0) < limite:
                        with LOCK:
                            ignores[n] = ignores.get(n, 0) + 1
                        continue
                    if n:
                        with LOCK:
                            trouves[n][puuid] = {'plat': plat, 'tier': tier, 'lp': lp, 'victoires': w, 'defaites': l,
                                                 'maitrise_rang': pos + 1, 'maitrise_points': x.get('championPoints', 0),
                                                 'derniere_partie': x.get('lastPlayTime', 0)}
                with LOCK:
                    compteur['n'] += 1
                    if compteur['n'] % 250 == 0:
                        say('  ... %d joueurs lus sur %d (%s)' % (compteur['n'], compteur['total'],
                                                                  ', '.join('%s %d' % (k, len(v)) for k, v in trouves.items())))
        except KeyRefused:
            STOP.set()
            say('La clé est refusée (expirée ou mal recopiée). Générez-en une nouvelle sur developer.riotgames.com.')

    threads = [threading.Thread(target=travail, args=(p,), daemon=True) for p in PLATEFORMES]
    for t in threads:
        t.start()
    for t in threads:
        while t.is_alive():
            t.join(0.5)
    if STOP.is_set():
        return 1

    # noms des candidats, puis fichiers candidats_ et rangs_
    for n in noms:
        cid = champs[n][0]
        cand, rangs = [], {}
        par_cluster = {}
        for puuid, v in trouves[n].items():
            par_cluster.setdefault(rc.CLUSTER_COMPTE.get(rc.CLUSTER.get(v['plat'], 'europe'), 'europe'), []).append((puuid, v))
        res_lock = threading.Lock()

        def noms_de(items):
            for puuid, v in items:
                if STOP.is_set():
                    return
                try:
                    acc = nom_du_compte(v['plat'], puuid)
                except KeyRefused:
                    STOP.set()
                    return
                if not acc or not acc.get('gameName'):
                    continue
                rid = '%s#%s' % (acc['gameName'], acc.get('tagLine', ''))
                with res_lock:
                    cand.append({'riotId': rid, 'region': NOM_SERVEUR.get(v['plat'], v['plat'])})
                    rangs[puuid] = {'riotId': rid, 'region': v['plat'], 'liste': 'auto', 'tier': v['tier'], 'rang': 'I',
                                    'lp': v['lp'], 'victoires': v['victoires'], 'defaites': v['defaites'],
                                    'maitrise_rang': v.get('maitrise_rang', 5), 'maitrise_points': v.get('maitrise_points', 0),
                                    'derniere_partie': v.get('derniere_partie', 0)}

        ts = [threading.Thread(target=noms_de, args=(it,), daemon=True) for it in par_cluster.values()]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        if STOP.is_set():
            say('Clé refusée pendant la lecture des noms.')
            return 1
        source = "API de Riot : joueurs Challenger et Grandmaster ayant %s dans leurs %d champions principaux (maîtrise), %s" % (
            cid, TOP, time.strftime('%Y-%m-%d'))
        with open('candidats_%s.json' % n, 'w', encoding='utf-8') as h:
            json.dump({'champion': cid, 'voie': 'auto', 'source': source, 'joueurs': cand}, h, ensure_ascii=False, indent=0)
        with open('rangs_%s.json' % n, 'w', encoding='utf-8') as h:
            json.dump({'genere': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'champion': cid, 'voie': 'auto',
                       'joueurs': rangs, 'introuvables': []}, h, ensure_ascii=False, indent=1)
        say('%s : %d candidats Challenger ou Grandmaster -> candidats_%s.json et rangs_%s.json%s' % (
            cid, len(cand), n, n, (' (%d ignorés : pas joué depuis %d jours)' % (ignores.get(n, 0), jours)) if ignores.get(n) else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
