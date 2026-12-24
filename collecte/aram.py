#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Nexus Meta : relève les parties d'ARAM (file 450) des joueurs Challenger et Grandmaster de tous les serveurs.

Quand la liste est épuisée, on lit aussi les joueurs croisés dans leurs parties (parties marquées "n": 1).
Pour chaque partie, les 10 joueurs sont gardés, sans aucun nom : champion, victoire, runes, sorts,
objets finaux, objets de départ, ordre d'achat, ordre des compétences. Le classement et les builds
(au taux de victoire) sont calculés ensuite.

Utilisation : python aram.py <dossier de sortie> --minutes 330 [--parties 0]
  Le dossier de sortie garde les parties (parties_*.jsonl.gz, jamais relues deux fois) et la liste
  des joueurs déjà lus (joueurs.json, empreintes seulement ; relus après 2 jours).
  --parties N : arrêter après N parties (petit essai).
L'ARAM du chaos (file 2400) n'est pas donné par l'API de Riot.
"""
import argparse, glob, gzip, json, os, random, threading, time
import riot_commun as rc
from riot_commun import say, LOCK, STOP, KeyRefused
from chercher_candidats import PLATEFORMES, ligue
from relever import compacter_chrono

FILE_ARAM = 450
JOURS = 30            # parties des 30 derniers jours (le numéro de patch est gardé pour trier ensuite)
RELIRE = 2 * 86400    # un joueur déjà lu n'est relu qu'après 2 jours
PAR_FICHIER = 5000    # parties par fichier


def compacter(m, tl):
    """Une partie en quelques centaines d'octets, sans nom ni identifiant de joueur."""
    info = m['info']
    joueurs = []
    for i, p in enumerate(info['participants']):
        styles = (p.get('perks') or {}).get('styles') or []
        frag = (p.get('perks') or {}).get('statPerks') or {}
        c = compacter_chrono(tl, p.get('participantId', i + 1))
        joueurs.append({
            'c': p.get('championId'), 'w': int(bool(p.get('win'))), 'e': p.get('teamId'),
            'r': [s.get('perk') for st in styles for s in st.get('selections', [])],
            'st': [st.get('style') for st in styles],
            'f': [frag.get('offense'), frag.get('flex'), frag.get('defense')],
            's': [p.get('summoner1Id'), p.get('summoner2Id')],
            'i': [p.get('item%d' % n) for n in range(6)],
            'd': c['depart'], 'a': [a[1] for a in c['achats']],
            'k': ''.join(str(x) for x in c['competences']),
        })
    return {'m': m['metadata']['matchId'], 'v': '.'.join((info.get('gameVersion') or '').split('.')[:2]),
            't': int(info.get('gameCreation', 0)) // 1000, 'd': info.get('gameDuration'), 'p': joueurs}


class Sortie:
    def __init__(self, dossier, limite):
        self.dossier, self.limite = dossier, limite
        os.makedirs(dossier, exist_ok=True)
        self.vues, self.nouvelles, self.tampon = set(), 0, []
        self.graines = []   # parties des Challenger/GM déjà gardées : on y trouve les joueurs voisins
        for f in glob.glob(os.path.join(dossier, 'parties_*.jsonl.gz')):
            with gzip.open(f, 'rt', encoding='utf-8') as h:
                for l in h:
                    p = json.loads(l)
                    self.vues.add(p['m'])
                    if not p.get('n'):
                        self.graines.append(p['m'])
        self.f_joueurs = os.path.join(dossier, 'joueurs.json')
        self.joueurs = {}
        if os.path.exists(self.f_joueurs):
            with open(self.f_joueurs, encoding='utf-8') as h:
                self.joueurs = json.load(h)
        self.run = time.strftime('%Y%m%d-%H%M%S')
        self.n_fichier = 0

    def reserver(self, mid):
        with LOCK:
            if mid in self.vues:
                return False
            self.vues.add(mid)
            return True

    def ajouter(self, partie):
        with LOCK:
            self.tampon.append(partie)
            self.nouvelles += 1
            if len(self.tampon) >= PAR_FICHIER:
                self.ecrire()
            if self.nouvelles % 500 == 0:
                say('  ... %d nouvelles parties' % self.nouvelles)
            if self.limite and self.nouvelles >= self.limite:
                STOP.set()

    def ecrire(self):
        with LOCK:
            if self.tampon:
                self.n_fichier += 1
                f = os.path.join(self.dossier, 'parties_%s_%02d.jsonl.gz' % (self.run, self.n_fichier))
                with gzip.open(f, 'wt', encoding='utf-8') as h:
                    for p in self.tampon:
                        h.write(json.dumps(p, separators=(',', ':')) + '\n')
                self.tampon = []
            with open(self.f_joueurs, 'w', encoding='utf-8') as h:
                json.dump(self.joueurs, h, separators=(',', ':'))


def region(cluster, plats, sortie, fin):
    try:
        listes = []
        for plat in plats:
            ent = []
            for nom in ('challenger', 'grandmaster'):
                ent += (ligue(plat, nom) or {}).get('entries', [])
            ent.sort(key=lambda e: -(e.get('leaguePoints') or 0))
            listes.append([e['puuid'] for e in ent if e.get('puuid')])
        # à tour de rôle entre les serveurs, les mieux classés d'abord
        joueurs = [l[i] for i in range(max(map(len, listes), default=0)) for l in listes if i < len(l)]
        say('%s : %d joueurs Challenger ou Grandmaster' % (cluster, len(joueurs)))
        depuis = int(time.time() - JOURS * 86400)

        def lire(puuid, nombre, voisin):
            """Les parties d'un joueur. voisin : trouvé dans une partie d'un Challenger/GM, et non sur la liste."""
            cle = rc.court(puuid)
            if time.time() - sortie.joueurs.get(cle, 0) < RELIRE:
                return
            ids = rc.appel(cluster, '/lol/match/v5/matches/by-puuid/%s/ids' % rc.q(puuid),
                           {'queue': FILE_ARAM, 'start': 0, 'count': nombre, 'startTime': depuis})
            if ids is None:
                return
            for mid in ids:
                if STOP.is_set() or time.time() > fin:
                    return
                if not sortie.reserver(mid):
                    continue
                m = rc.appel(cluster, '/lol/match/v5/matches/%s' % rc.q(mid))
                info = (m or {}).get('info') or {}
                # parties refaites (moins de 5 minutes) : ignorées
                if info.get('queueId') != FILE_ARAM or (info.get('gameDuration') or 0) < 300:
                    continue
                tl = rc.appel(cluster, '/lol/match/v5/matches/%s/timeline' % rc.q(mid))
                if tl:
                    partie = compacter(m, tl)
                    if voisin:
                        partie['n'] = 1   # à part, pour pouvoir les écarter à l'analyse
                    sortie.ajouter(partie)
            with LOCK:
                sortie.joueurs[cle] = int(time.time())

        for puuid in joueurs:
            if STOP.is_set() or time.time() > fin:
                return
            lire(puuid, 100, False)
        # Liste épuisée (les Challenger/GM jouent peu en ARAM) : les joueurs croisés dans leurs parties.
        with LOCK:
            graines = [i for i in sortie.graines if rc.CLUSTER.get(i.split('_')[0].lower()) == cluster]
        random.shuffle(graines)
        connus, attente = set(joueurs), []
        for mid in graines:
            if STOP.is_set() or time.time() > fin:
                return
            if not attente:
                m = rc.appel(cluster, '/lol/match/v5/matches/%s' % rc.q(mid))
                attente = [p for p in ((m or {}).get('metadata') or {}).get('participants', []) if p not in connus]
                connus.update(attente)
            while attente and not STOP.is_set() and time.time() <= fin:
                lire(attente.pop(), 20, True)
    except KeyRefused:
        STOP.set()
        say('La clé est refusée (expirée ou mal recopiée) : arrêt, les parties lues sont gardées.')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dossier')
    ap.add_argument('--minutes', type=int, default=330)
    ap.add_argument('--parties', type=int, default=0)
    a = ap.parse_args()
    rc.verifier_cle()
    sortie = Sortie(a.dossier, a.parties)
    say('%d parties déjà gardées' % len(sortie.vues))
    fin = time.time() + a.minutes * 60
    clusters = {}
    for p in PLATEFORMES:
        clusters.setdefault(rc.CLUSTER[p], []).append(p)
    fils = [threading.Thread(target=region, args=(c, p, sortie, fin), daemon=True) for c, p in clusters.items()]
    for t in fils:
        t.start()
    try:
        for t in fils:
            while t.is_alive():
                t.join(0.5)
    finally:
        STOP.set()
        sortie.ecrire()
        say('Terminé : %d nouvelles parties, %d au total' % (sortie.nouvelles, len(sortie.vues)))


if __name__ == '__main__':
    main()
