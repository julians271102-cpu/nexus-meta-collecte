#!/bin/bash
# File d'attente des vagues (fichier collecte/file_attente.txt du dépôt privé, extrait dans ./prive).
# Une ligne par vague : « vague16: kayle kayn kennen khazix » (ou seulement les champions, sans traitement automatique).
# Usage :
#   bash collecte/file.sh cle_ok                     -> code 0 si la clé Riot répond
#   bash collecte/file.sh remettre "vague16" "kayle kayn"   -> remet la vague en tête de file (sans doublon)
#   bash collecte/file.sh alerte "message"           -> ouvre (ou complète) l'issue « Clé Riot à renouveler », assignée à l'utilisateur
#   bash collecte/file.sh fin_alerte                 -> ferme cette issue si elle est ouverte
#   bash collecte/file.sh lancer                     -> retire la 1re ligne de la file et lance sa collecte
set -e
F=prive/collecte/file_attente.txt
TITRE="Clé Riot à renouveler"
QUI=julians271102-cpu

pousser() {
  (cd prive && git config user.name "collecte-auto" && git config user.email "collecte-auto@users.noreply.github.com" \
     && git add --sparse collecte/file_attente.txt && { git diff --cached --quiet || git commit -q -m "$1"; } \
     && for i in 1 2 3 4; do git pull -q --rebase origin main && git push -q origin HEAD:main && break; sleep $((i*10)); done)
}

case "$1" in
  cle_ok)
    code=$(curl -s -o /dev/null -w "%{http_code}" -H "X-Riot-Token: $RIOT_API_KEY" https://euw1.api.riotgames.com/lol/status/v4/platform-data)
    echo "Réponse de Riot : $code"
    [ "$code" = "200" ] ;;
  remettre)
    (cd prive && git pull -q --rebase origin main) || true
    if [ -n "$2" ]; then ligne="$2: $3"; else ligne="$3"; fi
    touch "$F"
    grep -qxF "$ligne" "$F" || { { echo "$ligne"; cat "$F"; } > "$F.tmp" && mv "$F.tmp" "$F"; }
    pousser "File d'attente : $ligne remise en tête (clé Riot)"
    echo "Vague remise en tête de la file : $ligne" ;;
  alerte)
    n=$(gh issue list -R "$GITHUB_REPOSITORY" --state open --search "in:title \"$TITRE\"" --json number -q '.[0].number')
    corps="$2

Que faire : générer une nouvelle clé sur https://developer.riotgames.com puis la coller dans le secret RIOT_API_KEY : https://github.com/$GITHUB_REPOSITORY/settings/secrets/actions
La file reprend toute seule dans l'heure qui suit (aucune vague n'est perdue)."
    if [ -n "$n" ]; then gh issue comment "$n" -R "$GITHUB_REPOSITORY" -b "$corps"
    else gh issue create -R "$GITHUB_REPOSITORY" -t "$TITRE" -b "$corps" -a "$QUI" || gh issue create -R "$GITHUB_REPOSITORY" -t "$TITRE" -b "@$QUI $corps"; fi
    echo "::error::$2" ;;
  alerte_si_absente)
    n=$(gh issue list -R "$GITHUB_REPOSITORY" --state open --search "in:title \"$TITRE\"" --json number -q '.[0].number')
    [ -n "$n" ] && { echo "Alerte déjà ouverte (issue $n)."; exit 0; }
    bash "$0" alerte "$2" ;;
  fin_alerte)
    for n in $(gh issue list -R "$GITHUB_REPOSITORY" --state open --search "in:title \"$TITRE\"" --json number -q '.[].number'); do
      gh issue close "$n" -R "$GITHUB_REPOSITORY" -c "Nouvelle clé acceptée, la collecte a repris." || true
    done ;;
  lancer)
    (cd prive && git pull -q --rebase origin main)
    [ -s "$F" ] || { echo "File d'attente vide."; exit 0; }
    ligne=$(head -n 1 "$F")
    tail -n +2 "$F" > "$F.tmp" && mv "$F.tmp" "$F"
    case "$ligne" in *:*) v="${ligne%%:*}"; champs="${ligne#*:}" ;; *) v=""; champs="$ligne" ;; esac
    champs=$(echo $champs)
    pousser "File d'attente : lance $ligne"
    gh workflow run collecte.yml -R "$GITHUB_REPOSITORY" --ref main -f champions="$champs" -f vague="$v"
    echo "::notice::Vague lancée : $ligne" ;;
esac
