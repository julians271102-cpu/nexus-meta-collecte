#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Nexus Meta : relève les parties des meilleurs joueurs d'un champion avec l'API de Riot (n'importe quel champion).

Avant : verifier_rangs.py <champion> (écrit rangs_<champion>.json). Ici, seuls les joueurs au rang voulu
(Grandmaster ou Challenger par défaut) sont lus : la règle « au moins 50 % de leurs parties sur le champion »
est appliquée ensuite, dans le bac à sable, sur ce que ce script rapporte.

Lancement (PowerShell, dossier des scripts ; candidats_<champion>.json et rangs_<champion>.json à côté) :
    py relever.py renekton 60 --depuis 2026-11-18
Les mots sont : le champion, le nombre de parties lues par joueur (60 par défaut, 100 au plus), puis
    --depuis AAAA-MM-JJ     ne lire que les parties depuis cette date (début du patch, sinon les 60 dernières)
    --rang-minimum NOM      GRANDMASTER (par défaut) ou CHALLENGER
    --sans-chronologie      ne pas lire la chronologie (objets de départ, ordre d'achat, compétences) : plus rapide
    --essai N               parties lues avant de juger un joueur (15 par défaut, 0 = toujours tout lire)
    --assez N               arrêter quand N joueurs ont au moins 50 % de parties sur le champion (20 par défaut, 0 = jamais)

Pour aller plus vite sans changer les règles :
- les joueurs qui ont le champion en n°1 de leurs maîtrises sont lus en premier (puis n°2, etc.) ;
- après les N premières parties d'un joueur (--essai), s'il en a moins de 20 % sur le champion, il ne peut
  presque plus atteindre 50 % : on arrête de lire ses parties ;
- quand assez de joueurs atteignent 50 % (--assez), on ne lit pas les candidats restants.

Pour chaque partie jouée sur le champion, le script lit aussi la chronologie de la partie (1 requête de plus) :
objets de départ, premiers achats, ordre des compétences.

Mise à jour rapide (liste gardée) :
    py relever.py renekton --liste liste_gardee.json [--depuis AAAA-MM-JJ]
lit seulement les joueurs de la liste (revérifiés Grandmaster ou plus), toutes leurs nouvelles parties.
    avec --depuis (champion touché par le patch) : le fichier de parties repart de zéro à cette date ;
    sans --depuis (champion non touché) : on lit depuis le dernier relevé et on AJOUTE à l'ancien parties_<champion>.json.

Résultat : parties_<champion>.json (à m'envoyer en pièce jointe) et dossier cache_riot (reprise en cas d'arrêt :
relancer la même commande, tout ce qui a été lu est gardé). La clé se lit dans RIOT_API_KEY.
"""
import json, os, sys, time, threading, urllib.request
from datetime import datetime, timezone
import riot_commun as rc
from riot_commun import say, LOCK, STOP, KeyRefused

ESSAI_SEUIL = 0.20      # moins de 20 % sur le champion après l'essai : joueur écarté tôt
ESSAI2 = (30, 0.35)     # 2e contrôle (accord de l'utilisateur, 4 décembre 2026) : après 30 parties, moins de 35 % sur le champion : écarté
RETIRE_DEPART = 90_000   # millisecondes : les achats faits avant 1 min 30 sont les « objets de départ »


# ---------------------------------------------------------------- noms d'objets (Data Dragon, sans clé)
def noms_objets():
    if rc.TEST_BASE:
        return None
    def prod():
        try:
            with urllib.request.urlopen('https://ddragon.leagueoflegends.com/api/versions.json', timeout=30) as r:
                v = json.loads(r.read().decode('utf-8'))[0]
            with urllib.request.urlopen('https://ddragon.leagueoflegends.com/cdn/%s/data/en_US/item.json' % v, timeout=60) as r:
                d = json.loads(r.read().decode('utf-8'))
            out = {}
            for k, it in d.get('data', {}).items():
                g = it.get('gold', {})
                out[k] = {'n': it.get('name'), 'g': g.get('total', 0), 'a': bool(g.get('purchasable', True)),
                          'into': it.get('into', []), 'tags': it.get('tags', [])}
            return {'version': v, 'objets': out}
        except Exception as e:
            say("   (Les noms d'objets de Data Dragon n'ont pas pu être lus : %s. Ce n'est pas grave, on garde les numéros.)" % e)
            return None
    return rc.cached('noms_objets_' + rc.JOUR, prod)


# ---------------------------------------------------------------- chronologie compacte
def compacter_chrono(tl, pid):
    """Garde seulement ce qui sert : les achats du joueur (annulations retirées) et l'ordre des compétences."""
    achats, comp = [], []
    for fr in ((tl or {}).get('info') or {}).get('frames', []):
        for ev in fr.get('events', []):
            if ev.get('participantId') != pid:
                continue
            t = ev.get('type')
            if t == 'ITEM_PURCHASED':
                achats.append([int(ev.get('timestamp', 0)) // 1000, ev.get('itemId'), int(ev.get('timestamp', 0))])
            elif t == 'ITEM_UNDO':
                for i in range(len(achats) - 1, -1, -1):
                    if achats[i][1] == ev.get('beforeId'):
                        del achats[i]
                        break
            elif t == 'SKILL_LEVEL_UP' and ev.get('levelUpType') == 'NORMAL':
                comp.append(ev.get('skillSlot'))
    depart = [a[1] for a in achats if a[2] <= RETIRE_DEPART]
    # Métriques de lane : or, sbires (lane + jungle) et expérience de chaque joueur à 10 et 15 minutes (sans requête de plus).
    lane = {}
    frames = ((tl or {}).get('info') or {}).get('frames', [])
    for mn in (10, 15):
        if len(frames) > mn:
            pf = frames[mn].get('participantFrames') or {}
            lane['m%d' % mn] = {k: [v.get('totalGold', 0), (v.get('minionsKilled') or 0) + (v.get('jungleMinionsKilled') or 0), v.get('xp', 0)]
                                for k, v in pf.items()}
    return {'depart': depart, 'achats': [[a[0], a[1]] for a in achats[:40]], 'competences': comp[:18], 'lane': lane}


def lire_chrono(cluster, mid, pid):
    def prod():
        tl = rc.appel(cluster, '/lol/match/v5/matches/%s/timeline' % rc.q(mid))
        return compacter_chrono(tl, pid) if tl else None
    return rc.cached('chrono_%s_%d' % (mid, pid), prod)


# ---------------------------------------------------------------- une partie, version légère
def garder_partie(m, suivis):
    """Garde l'essentiel d'une partie. Les noms des autres joueurs ne sont pas conservés."""
    info = m.get('info', {})
    out = {'matchId': m.get('metadata', {}).get('matchId'),
           'gameVersion': info.get('gameVersion'), 'gameCreation': info.get('gameCreation'),
           'gameDuration': info.get('gameDuration'), 'queueId': info.get('queueId'),
           'gameMode': info.get('gameMode'), 'platformId': info.get('platformId'),
           'participants': []}
    for i, p in enumerate(info.get('participants', [])):
        qd = {k: p.get(k) for k in ('championName', 'championId', 'teamPosition', 'individualPosition', 'lane',
                                    'teamId', 'win', 'kills', 'deaths', 'assists', 'champLevel', 'timePlayed',
                                    'summoner1Id', 'summoner2Id', 'item0', 'item1', 'item2', 'item3', 'item4',
                                    'item5', 'item6', 'goldEarned', 'totalDamageDealtToChampions', 'perks',
                                    'championTransform')}  # championTransform : forme de Kayn (0 aucune, 1 Rhaast, 2 Assassin de l’ombre)
        qd['participantId'] = p.get('participantId', i + 1)
        if p.get('puuid') in suivis:
            qd['puuid'] = p.get('puuid')
            qd['riotId'] = '%s#%s' % (p.get('riotIdGameName'), p.get('riotIdTagline'))
        out['participants'].append(qd)
    return out


def un_joueur(j, champion, nb, depuis, avec_chrono, resultat, vus, suivis, stats, essai=0):
    """Lit les dernières parties d'un joueur. Renvoie une ligne de compte rendu."""
    puuid, plat, rid = j['puuid'], j['region'], j['riotId']
    clusters = [rc.CLUSTER[plat]] if plat in rc.CLUSTER else ['europe', 'americas', 'asia', 'sea']
    params = {'queue': rc.QUEUE_SOLO, 'start': 0, 'count': nb}
    if depuis:
        params['startTime'] = int(depuis)
    ids, utilise = None, None
    for cl in clusters:
        ids = rc.cached('ids_%s_%s_%d_%d_%s' % (rc.JOUR, rc.court(puuid), nb, int(depuis or 0), cl),
                        lambda: rc.appel(cl, '/lol/match/v5/matches/by-puuid/%s/ids' % rc.q(puuid), params))
        if ids:
            utilise = cl
            break
    if not ids:
        with LOCK:
            resultat['joueurs'].append(dict(j, statut='sans partie'))
        return 'aucune partie trouvée'
    with LOCK:
        stats['joueurs_ok'] += 1
    n_champ, postes, lues = 0, {}, 0
    for mid in ids:
        if STOP.is_set():
            break
        if essai and len(ids) > lues and ((lues == essai and n_champ < ESSAI_SEUIL * essai) or (lues == ESSAI2[0] and n_champ < ESSAI2[1] * ESSAI2[0])):
            with LOCK:
                stats['ecartes_tot'] = stats.get('ecartes_tot', 0) + 1
                resultat['joueurs'].append(dict(j, cluster=utilise, parties_lues=lues, parties_champion=n_champ,
                                                parties_trouvees=len(ids), postes=postes, statut='écarté tôt'))
            return '%d premières parties lues, %d avec %s : loin des 50 %%, joueur écarté' % (lues, n_champ, champion)
        m = rc.cached('partie_' + mid, lambda: rc.appel(utilise, '/lol/match/v5/matches/%s' % rc.q(mid)))
        if not m:
            continue
        lues += 1
        with LOCK:
            stats['parties_lues'] += 1
        moi = [p for p in m.get('info', {}).get('participants', []) if p.get('puuid') == puuid]
        if not moi or (moi[0].get('championName') or '').lower() != champion.lower():
            continue
        n_champ += 1
        pos = moi[0].get('teamPosition') or '?'
        postes[pos] = postes.get(pos, 0) + 1
        pid = moi[0].get('participantId') or (m['info']['participants'].index(moi[0]) + 1)
        chrono = lire_chrono(utilise, mid, pid) if avec_chrono and (m['info'].get('gameDuration') or 0) >= 300 else None
        with LOCK:
            if mid in vus:
                vus[mid]['joueurs_suivis'].append(rid)
                continue
            kept = garder_partie(m, suivis)
            kept['joueurs_suivis'] = [rid]
            kept['liste'] = j.get('liste', '')
            if chrono:
                for p in kept['participants']:
                    if p.get('puuid') == puuid:
                        p['chrono'] = chrono
            vus[mid] = kept
            resultat['parties'].append(kept)
            stats['parties_champion'] += 1
    with LOCK:
        resultat['joueurs'].append(dict(j, cluster=utilise, parties_lues=len(ids), parties_champion=n_champ,
                                        postes=postes, statut='ok'))
    part = 100.0 * n_champ / len(ids) if ids else 0
    return '%d parties lues, %d avec %s (%d %%)%s' % (len(ids), n_champ, champion, round(part),
                                                      '  <- au moins 50 %' if part >= 50 else '')


def completer_maitrise(joueurs, champion):
    """Liste de joueurs d'une ancienne recherche : relit la place du champion dans les 5 maîtrises de chacun."""
    manque = [j for j in joueurs if j.get('maitrise_rang') is None or j.get('derniere_partie') is None]
    if not manque:
        return
    try:
        import chercher_candidats as cc
        cid = cc.champions_ddragon().get(champion.lower().replace(' ', '').replace("'", ''), (None, None))[1]
    except Exception as e:
        say('   (Maîtrises non relues : %s. Ordre par LP.)' % e)
        cid = None
    if cid is None:
        for j in manque:
            j['maitrise_rang'] = 5
        return
    say('Lecture du rang de maîtrise de %d joueurs (pour lire les plus probables en premier) ...' % len(manque))
    par_plat = {}
    for j in manque:
        par_plat.setdefault(j['region'], []).append(j)

    def lire(items):
        for j in items:
            if STOP.is_set():
                return
            try:
                m = cc.maitrises(j['region'], j['puuid']) or []
            except KeyRefused:
                STOP.set()
                return
            except Exception:
                m = []
            pos = [i + 1 for i, x in enumerate(m) if x.get('championId') == cid]
            j['maitrise_rang'] = pos[0] if pos else 6
            if pos:
                j['derniere_partie'] = m[pos[0] - 1].get('lastPlayTime', 0)

    ts = [threading.Thread(target=lire, args=(it,), daemon=True) for it in par_plat.values()]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    for j in manque:
        j.setdefault('maitrise_rang', 5)
    say('   n°1 : %d joueurs, n°2 : %d, autres : %d.' % (
        sum(1 for j in manque if j['maitrise_rang'] == 1), sum(1 for j in manque if j['maitrise_rang'] == 2),
        sum(1 for j in manque if j['maitrise_rang'] > 2)))


# ---------------------------------------------------------------- joueurs à lire (recherche complète)
def candidats_du_champion(nom, rang_min):
    f_cand, f_rangs = 'candidats_%s.json' % nom.lower(), 'rangs_%s.json' % nom.lower()
    for f in (f_cand, f_rangs):
        if not os.path.exists(f):
            say("Le fichier %s n'est pas dans ce dossier.%s" % (f, ' Lancez d\'abord : py verifier_rangs.py %s' % nom.lower() if f == f_rangs else ''))
            return '', '', []
    champion, voie, cands = rc.charger_candidats(f_cand)
    ids_cand = {c['riotId'] for c in cands}
    with open(f_rangs, encoding='utf-8') as h:
        rangs = json.load(h).get('joueurs', {})
    joueurs = []
    for puuid, v in rangs.items():
        if v.get('riotId') in ids_cand and v.get('tier') in rc.ORDRE_RANGS and \
                rc.ORDRE_RANGS.index(v['tier']) >= rc.ORDRE_RANGS.index(rang_min):
            joueurs.append({'riotId': v['riotId'], 'puuid': puuid, 'region': v.get('region', ''), 'liste': voie,
                            'tier': v['tier'], 'lp': v.get('lp'), 'maitrise_rang': v.get('maitrise_rang'),
                            'derniere_partie': v.get('derniere_partie')})
    if not joueurs:
        say('Aucun joueur de rang %s ou plus dans %s.' % (rang_min, f_rangs))
        return champion, voie, []
    completer_maitrise(joueurs, champion)
    # candidats qui n'ont pas joué le champion depuis 30 jours : ignorés sans lire leurs parties
    limite = (time.time() - 30 * 86400) * 1000
    vieux = [j for j in joueurs if j.get('derniere_partie') and j['derniere_partie'] < limite]
    if vieux:
        say('%d candidats ignorés : %s pas joué depuis 30 jours.' % (len(vieux), champion))
        joueurs = [j for j in joueurs if j not in vieux]
        if not joueurs:
            say('Aucun candidat n\'a joué %s ces 30 derniers jours.' % champion)
            return champion, voie, []
    # les plus probables d'abord : champion n°1 de leurs maîtrises, puis n°2, etc. ; à égalité, plus de LP
    joueurs.sort(key=lambda j: (j.get('maitrise_rang') or 5, -(j.get('lp') or 0)))
    return champion, voie, joueurs


# ---------------------------------------------------------------- liste gardée (mise à jour rapide)
def joueurs_de_la_liste(chemin, nom, rang_min):
    """Joueurs A et B du champion, rang relu dans les listes Challenger et Grandmaster du jour.
    Met aussi à jour rangs_<champion>.json (lu ensuite par filtrer_joueurs.py)."""
    import chercher_candidats as cc
    with open(chemin, encoding='utf-8') as h:
        entree = json.load(h)[nom]
    liste = entree['A'] + entree['B']
    rangs_du_jour = {}
    for plat in sorted({j['region'] for j in liste}):
        for ligue in ('challenger', 'grandmaster'):
            lg = cc.ligue(plat, ligue)
            if not lg or not lg.get('entries'):
                raise RuntimeError('classement %s %s illisible : on arrête pour ne perdre personne' % (ligue, plat))
            for e in lg['entries']:
                rangs_du_jour[e.get('puuid')] = (lg.get('tier', ligue.upper()), e.get('leaguePoints', 0))
    f_rangs = 'rangs_%s.json' % nom
    with open(f_rangs, encoding='utf-8') as h:
        fichier = json.load(h)
    joueurs = []
    for j in liste:
        tier, lp = rangs_du_jour.get(j['puuid'], ('MASTER', None))  # plus dans les listes : sous Grandmaster
        fiche = fichier['joueurs'].setdefault(j['puuid'], {'riotId': j['riotId'], 'region': j['region']})
        fiche['tier'], fiche['lp'] = tier, lp
        if rc.ORDRE_RANGS.index(tier) >= rc.ORDRE_RANGS.index(rang_min):
            joueurs.append({'riotId': j['riotId'], 'puuid': j['puuid'], 'region': j['region'], 'liste': 'auto',
                            'tier': tier, 'lp': lp, 'avant': j.get('avant')})
    with open(f_rangs, 'w', encoding='utf-8') as h:
        json.dump(fichier, h, ensure_ascii=False, indent=1)
    say('Liste gardée : %d joueurs, %d encore au rang voulu.' % (len(liste), len(joueurs)))
    return joueurs


def ajouter_ancien(resultat, ancien):
    """Ajoute au nouveau relevé les parties et les joueurs de l'ancien fichier (parties lues additionnées)."""
    deja = {g['matchId'] for g in resultat['parties']}
    resultat['parties'] += [g for g in ancien['parties'] if g['matchId'] not in deja]
    nouveaux = {j.get('puuid'): j for j in resultat['joueurs']}
    for a in ancien['joueurs']:
        n = nouveaux.get(a.get('puuid'))
        if n is None:
            resultat['joueurs'].append(a)
            continue
        for k in ('parties_lues', 'parties_champion'):
            n[k] = (n.get(k) or 0) + (a.get(k) or 0)
        postes = dict(a.get('postes') or {})
        for k, v in (n.get('postes') or {}).items():
            postes[k] = postes.get(k, 0) + v
        n['postes'] = postes
        if n['parties_lues']:
            n['statut'] = 'ok'


def main():
    args = sys.argv[1:]

    def option(nom, defaut=None):
        if nom in args:
            i = args.index(nom)
            v = args[i + 1] if i + 1 < len(args) else ''
            del args[i:i + 2]
            return v
        return defaut

    essai = int(option('--essai', '15') or 15)
    assez = int(option('--assez', '20') or 20)
    avec_chrono = '--sans-chronologie' not in args
    args = [a for a in args if a != '--sans-chronologie']
    depuis_txt = option('--depuis')
    f_liste = option('--liste')
    rang_min = (option('--rang-minimum', 'GRANDMASTER') or 'GRANDMASTER').upper()
    nb, nom = 60, None
    for a in args:
        if a.isdigit():
            nb = max(5, min(100, int(a)))
        elif a.lower() not in ('top', 'jungle', 'mid', 'middle', 'adc', 'bot', 'bottom', 'support', 'utility') and nom is None:
            nom = a
    if not nom or rang_min not in rc.ORDRE_RANGS:
        print(__doc__)
        return 2
    depuis = None
    if depuis_txt:
        try:
            depuis = datetime.strptime(depuis_txt, '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            print('La date doit s\'écrire ainsi : 2026-11-18')
            return 2
    rc.verifier_cle()
    sortie = os.path.join(os.getcwd(), 'parties_%s.json' % nom.lower())
    ancien = None
    if f_liste:
        essai, assez, nb = 0, 0, 100
        with open(f_liste, encoding='utf-8') as h:
            champion, voie = json.load(h)[nom.lower()]['champion'], 'auto'
        if not depuis:
            # champion non touché : reprendre depuis le dernier relevé, puis ajouter à l'ancien fichier
            with open(sortie, encoding='utf-8') as h:
                ancien = json.load(h)
            depuis_txt = ancien['genere']
            depuis = datetime.fromisoformat(depuis_txt).timestamp()
        joueurs = joueurs_de_la_liste(f_liste, nom.lower(), rang_min)
        if not joueurs:
            say('Plus aucun joueur de la liste au rang voulu : refaire une recherche complète.')
            return 1
    else:
        champion, voie, joueurs = candidats_du_champion(nom, rang_min)
        if not joueurs:
            return 1
    groupes = {}
    for j in joueurs:
        groupes.setdefault(rc.CLUSTER.get(j['region'], 'europe'), []).append(j)
    plus = max(len(g) for g in groupes.values())
    say('%s (%s) : %d joueurs de rang %s ou plus, %d parties classées solo au plus par joueur%s.' % (
        champion, voie, len(joueurs), rang_min, nb, (', depuis le %s' % depuis_txt) if depuis_txt else ''))
    say('Régions lues en parallèle : %s. Durée estimée : %d à %d minutes (plus rapide si vous relancez : ce qui est lu est gardé).' % (
        ', '.join('%s %d' % (c, len(g)) for c, g in sorted(groupes.items())),
        round(plus * (1 + nb * 1.1) / 47.0), round(plus * (1 + nb * 1.6) / 47.0)))
    say("Ne fermez pas la fenêtre et ne mettez pas l'ordinateur en veille. Ctrl+C pour arrêter (on reprend où on en était).\n")
    objets = noms_objets()
    maintenant = datetime.now(timezone.utc).isoformat()
    resultat = {'genere': maintenant, 'champion': champion, 'voie': voie,
                'regle_rang': rang_min, 'depuis': depuis_txt, 'parties_par_joueur': nb, 'essai': essai, 'assez': assez,
                'noms_objets': objets, 'joueurs': [], 'parties': []}
    if f_liste:
        resultat['mode'] = 'liste'
    vus = {}
    suivis = {j['puuid'] for j in joueurs}
    stats = {'joueurs_ok': 0, 'parties_lues': 0, 'parties_champion': 0}
    compteur = {'n': 0, 'gardes': 0}
    ASSEZ = threading.Event()

    def sauver(fini):
        if ancien and not fini:
            return   # l'ancien fichier reste intact tant que tout n'est pas lu
        with LOCK:
            resultat['resume'] = dict(stats)
            resultat['interrompu'] = not fini
            tmp = sortie + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as h:
                json.dump(resultat, h, ensure_ascii=False)
            os.replace(tmp, sortie)

    def travail(cl, items):
        for j in items:
            if STOP.is_set() or ASSEZ.is_set():
                return
            try:
                msg = un_joueur(j, champion, nb, depuis, avec_chrono, resultat, vus, suivis, stats, essai)
            except KeyRefused:
                STOP.set()
                with LOCK:
                    stats['cle_refusee'] = True
                return
            except Exception as e:
                msg = 'problème (%s), on passe au suivant' % e
                with LOCK:
                    resultat['joueurs'].append(dict(j, statut='erreur'))
            with LOCK:
                compteur['n'] += 1
                if msg.endswith('au moins 50 %'):
                    compteur['gardes'] += 1
                    if assez and compteur['gardes'] >= assez and not ASSEZ.is_set():
                        ASSEZ.set()
                        say('%d joueurs ont au moins 50 %% de parties sur %s : assez, on ne lit pas les candidats restants.' % (
                            compteur['gardes'], champion))
                ligne = '[%d/%d] %s (%s, %s) : %s' % (compteur['n'], len(joueurs), j['riotId'], j['tier'][:2], cl, msg)
                if msg.endswith('au moins 50 %') and os.environ.get('GITHUB_ACTIONS') == 'true':
                    # sur GitHub : ligne en vert, et un encadré « notice » en haut de la page de la collecte (sans le nom du joueur : dépôt public)
                    anonyme = '[%d/%d] joueur (%s, %s) : %s' % (compteur['n'], len(joueurs), j['tier'][:2], cl, msg)
                    say(ligne)
                    say('\033[1;32m%s   [joueur gardé %d/%s]\033[0m' % (anonyme, compteur['gardes'], assez or '-'))
                    say('::notice title=%s : joueur gardé (%d)::%s' % (champion, compteur['gardes'], anonyme))
                else:
                    say(ligne)
            sauver(False)

    threads = [threading.Thread(target=travail, args=(cl, it), daemon=True) for cl, it in groupes.items()]
    fini = False
    try:
        for t in threads:
            t.start()
        while any(t.is_alive() for t in threads):
            time.sleep(0.4)
        fini = not STOP.is_set()
    except KeyboardInterrupt:
        STOP.set()
        say('\nArrêt demandé, patientez quelques secondes ...')
        for t in threads:
            t.join(timeout=60)
    if stats.get('cle_refusee'):
        say("\nLa clé est refusée par Riot (expirée ou mal copiée). Régénérez-la sur developer.riotgames.com,")
        say("recopiez-la avec la commande $env:RIOT_API_KEY = ... puis relancez : le travail déjà fait est gardé.")
    elif STOP.is_set():
        say('Le travail déjà fait est gardé : relancez la même commande pour continuer.')
    stats.pop('cle_refusee', None)
    if ancien:
        if not fini:
            say('Lecture incomplète : ancien fichier de parties gardé tel quel.')
            return 1
        ajouter_ancien(resultat, ancien)
    sauver(fini)
    retenus = [x for x in resultat['joueurs'] if x.get('statut') == 'ok' and x['parties_lues'] and
               x['parties_champion'] / x['parties_lues'] >= 0.5]
    if ASSEZ.is_set():
        resultat['arret_assez'] = True
        sauver(fini)
    say('\nTerminé : %d joueurs lus, %d parties lues, %d parties sur %s.' % (
        stats['joueurs_ok'], stats['parties_lues'], stats['parties_champion'], champion))
    say('Joueurs avec au moins 50 %% de parties sur %s : %d.' % (champion, len(retenus)))
    say('Envoyez-moi ce fichier : %s' % sortie)
    return 0 if fini else 1


if __name__ == '__main__':
    sys.exit(main())
