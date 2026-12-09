#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Nexus Meta : lit le VRAI rang (Master, Grandmaster, Challenger...) de chaque joueur candidat d'un champion.

Pourquoi : LeagueOfGraphs écrit « Master » pour les Master ET les Grandmaster ; seul Riot donne le rang exact.
Le rang se vérifie AVANT de lire les parties : on ne lit ensuite que les joueurs au rang voulu.

Utilisation (PowerShell, dans le dossier des scripts, avec candidats_<champion>.json à côté) :
    $env:RIOT_API_KEY = "RGAPI-votre-clé"
    py verifier_rangs.py renekton
(on peut donner plusieurs champions : py verifier_rangs.py renekton nami milio)

Résultat : rangs_<champion>.json. Environ 2 requêtes par joueur (compte puis rang), soit 2 à 5 minutes
pour 100 candidats. Si le travail s'arrête, relancer la même commande : ce qui est lu est gardé.
"""
import json, os, sys, threading, time
import riot_commun as rc
from riot_commun import say, LOCK, STOP, KeyRefused


def rang_du_joueur(plat, puuid):
    """Classements du joueur sur son serveur. Renvoie la liste, ou None si Riot ne répond pas."""
    ent = rc.cached('rang_%s_%s' % (rc.JOUR, rc.court(puuid)),
                    lambda: rc.appel(plat, '/lol/league/v4/entries/by-puuid/' + rc.q(puuid)))
    return ent


def traiter(nom_fichier):
    chemin = 'candidats_%s.json' % nom_fichier.lower()
    if not os.path.exists(chemin):
        say("Le fichier %s n'est pas dans ce dossier." % chemin)
        return 1
    champion, voie, joueurs = rc.charger_candidats(chemin)
    sortie = os.path.join(os.getcwd(), 'rangs_%s.json' % nom_fichier.lower())
    res = {}
    if os.path.exists(sortie):
        try:
            with open(sortie, encoding='utf-8') as h:
                res = json.load(h).get('joueurs', {})
        except Exception:
            res = {}
    introuvables = []
    deja = {v.get('riotId') for v in res.values()}
    todo = [j for j in joueurs if j['riotId'] not in deja]
    say('\n=== %s (%s) : %d candidats, %d déjà lus, %d à lire ===' % (champion, voie, len(joueurs), len(joueurs) - len(todo), len(todo)))
    groupes = {}
    for j in todo:
        cl = rc.CLUSTER.get(rc.plateforme_de(j['region']), 'europe')
        groupes.setdefault(cl, []).append(j)

    def sauver():
        with LOCK:
            tmp = sortie + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as h:
                json.dump({'genere': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'champion': champion, 'voie': voie,
                           'joueurs': res, 'introuvables': introuvables}, h, ensure_ascii=False, indent=1)
            os.replace(tmp, sortie)

    compteur = {'n': 0}

    def travail(items):
        for j in items:
            if STOP.is_set():
                return
            try:
                puuid, plat = rc.resoudre(j['riotId'], j['region'])
                if not puuid:
                    with LOCK:
                        introuvables.append(j['riotId'])
                        compteur['n'] += 1
                    say('  [%d/%d] %-28s compte introuvable (renommé ou effacé), on passe' % (compteur['n'], len(todo), j['riotId'][:28]))
                    continue
                ent = rang_du_joueur(plat, puuid)
                if ent is not None and not ent and rc.plateforme_de(j['region']):
                    # rien trouvé : le serveur indiqué par LeagueOfGraphs est peut-être faux, on demande à Riot
                    reg = rc.cached('region_' + rc.court(puuid), lambda: rc.trouver_region(puuid))
                    p2 = ((reg or {}).get('region', '') or '').lower()
                    if p2 and p2 != plat:
                        plat = p2
                        ent = rc.appel(plat, '/lol/league/v4/entries/by-puuid/' + rc.q(puuid))
            except KeyRefused:
                STOP.set()
                say('La clé est refusée (expirée ou mal recopiée). Générez-en une nouvelle sur developer.riotgames.com.')
                return
            if ent is None:
                continue
            solo = [e for e in ent if e.get('queueType') == 'RANKED_SOLO_5x5']
            e = solo[0] if solo else None
            with LOCK:
                res[puuid] = {'riotId': j['riotId'], 'region': plat, 'liste': voie,
                              'tier': (e or {}).get('tier', 'UNRANKED'), 'rang': (e or {}).get('rank', ''),
                              'lp': (e or {}).get('leaguePoints', 0), 'victoires': (e or {}).get('wins', 0),
                              'defaites': (e or {}).get('losses', 0)}
                compteur['n'] += 1
                say('  [%d/%d] %-28s %-5s %s %s (%d LP)' % (compteur['n'], len(todo), j['riotId'][:28], plat, res[puuid]['tier'], res[puuid]['rang'], res[puuid]['lp']))
            sauver()

    threads = [threading.Thread(target=travail, args=(it,), daemon=True) for it in groupes.values()]
    try:
        for t in threads:
            t.start()
        for t in threads:
            while t.is_alive():
                t.join(0.5)
    except KeyboardInterrupt:
        STOP.set()
        say('Arrêt demandé : ce qui est lu est gardé. Relancez la même commande pour continuer.')
    sauver()
    cnt = {}
    for v in res.values():
        cnt[v['tier']] = cnt.get(v['tier'], 0) + 1
    say('\nRésumé %s : ' % champion + ', '.join('%s %d' % (k, n) for k, n in sorted(cnt.items(), key=lambda x: -x[1])))
    bons = [v for v in res.values() if v['tier'] in rc.ORDRE_RANGS and rc.ORDRE_RANGS.index(v['tier']) >= rc.ORDRE_RANGS.index('GRANDMASTER')]
    par_cluster = {}
    for v in bons:
        cl = rc.CLUSTER.get(v['region'], 'europe')
        par_cluster[cl] = par_cluster.get(cl, 0) + 1
    say('%d joueurs sont Grandmaster ou Challenger (%s), %d comptes introuvables.' % (
        len(bons), ', '.join('%s %d' % kv for kv in sorted(par_cluster.items())) or 'aucun', len(introuvables)))
    if par_cluster:
        plus = max(par_cluster.values())
        say('Lecture des parties (60 par joueur) : environ %d à %d minutes avec relever.py.' % (round(plus * 75 / 47.0), round(plus * 95 / 47.0)))
    say('Fichier écrit : %s' % sortie)
    return 0 if not STOP.is_set() else 1


def main():
    noms = [a for a in sys.argv[1:] if not a.startswith('-')]
    if not noms:
        print(__doc__)
        return 2
    rc.verifier_cle()
    code = 0
    for n in noms:
        code = max(code, traiter(n))
        if STOP.is_set():
            break
    return code


if __name__ == '__main__':
    sys.exit(main())
