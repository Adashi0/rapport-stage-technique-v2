# -*- coding: utf-8 -*-
"""
supervision.py - Supervision de la connectivite et de l'etat de sante
Execute dans Cisco Guest Shell (IOS XE 16.6, CentOS 7, Python 2.7).

Etapes :
  1. ping des 3 loopbacks (RTT moyen + perte)
  2. collecte : nom du routeur, CPU, memoire, uptime, etat des interfaces
  3. calcul d'un score de sante sur 100 (pings, CPU, memoire)
  4. ecriture d'un rapport CSV horodate sur la bootflash du routeur
  5. conservation des NB_RAPPORTS derniers rapports seulement

Le PC vient chercher les rapports en SCP (script recuperer_csv.py, Paramiko).

Format du CSV (separateur ";") :
  - section 1 : une ligne par cible pingee
      Date;Equipement;Cible;IP;Ping;RTT_ms;Perte_%;CPU_%;Memoire_%;Uptime;Score;Etat
  - une ligne vide
  - section 2 : une ligne par interface active (hors administratively down)
      Interface;Etat
"""
from __future__ import print_function, division, unicode_literals

import csv
import io
import os
import re
import subprocess
import sys
import time

# ---------------------------------------------------------------- parametres
CIBLES = [
    ("Loopback1", "1.1.1.1"),
    ("Loopback2", "2.2.2.2"),
    ("Loopback3", "3.3.3.3"),
]
NB_PINGS = 5
DOSSIER_RAPPORTS = "/bootflash/supervision/rapports"   # = bootflash:supervision/rapports/
NB_RAPPORTS = 10                                        # on garde les 10 plus recents
FICHIER_LOG = "/home/guestshell/supervision/supervision.log"
NOM_PAR_DEFAUT = "ISR4451"   # utilise si le hostname ne peut pas etre lu

SEUIL_CPU = 80        # % au-dessus duquel on penalise
SEUIL_MEMOIRE = 85    # %
SEUIL_RTT = 50        # ms

try:
    import cli  # module fourni par Guest Shell
except ImportError:
    cli = None


# ---------------------------------------------------------------- utilitaires
def journal(message):
    ligne = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), message)
    print(ligne)
    try:
        with io.open(FICHIER_LOG, "a", encoding="utf-8") as f:
            f.write(ligne + "\n")
    except IOError:
        pass


def commande_ios(commande):
    """Execute une commande show IOS et renvoie le texte (chaine vide si erreur)."""
    if cli is None:
        return ""
    try:
        return cli.execute(commande)
    except Exception as exc:  # noqa
        journal("Erreur commande '%s' : %s" % (commande, exc))
        return ""


# ---------------------------------------------------------------- 1. ping
def tester_ping(ip):
    """Ping Linux depuis Guest Shell. Renvoie (perte %, rtt moyen ms ou None)."""
    try:
        sortie = subprocess.check_output(
            ["ping", "-c", str(NB_PINGS), "-W", "1", ip],
            stderr=subprocess.STDOUT)
    except subprocess.CalledProcessError as exc:
        sortie = exc.output          # ping renvoie 1 si 100 % de perte
    except OSError:
        return 100.0, None
    sortie = sortie.decode("utf-8", "replace")

    perte = 100.0
    m = re.search(r"([\d.]+)% packet loss", sortie)
    if m:
        perte = float(m.group(1))

    rtt = None
    m = re.search(r"= [\d.]+/([\d.]+)/[\d.]+", sortie)   # rtt min/avg/max/mdev
    if m:
        rtt = float(m.group(1))
    return perte, rtt


# ---------------------------------------------------------------- 2. collecte
def lire_nom_routeur():
    """Nom IOS du routeur, lu dans la configuration ('hostname ISR4451')."""
    texte = commande_ios("show running-config | include hostname")
    m = re.search(r"^hostname\s+(\S+)", texte, re.MULTILINE)
    return m.group(1) if m else NOM_PAR_DEFAUT


def lire_cpu():
    texte = commande_ios("show processes cpu | include CPU utilization")
    m = re.search(r"one minute: (\d+)%", texte)
    return int(m.group(1)) if m else None


def lire_memoire():
    texte = commande_ios("show memory statistics")
    for ligne in texte.splitlines():
        champs = ligne.split()
        if champs and champs[0] == "Processor" and len(champs) >= 5:
            try:
                total, utilise = int(champs[2]), int(champs[3])
                return round(100.0 * utilise / total, 1)
            except ValueError:
                pass
    return None


def lire_uptime():
    texte = commande_ios("show version | include uptime")
    m = re.search(r"uptime is (.+)", texte)
    return m.group(1).strip() if m else ""


def lire_interfaces():
    """Renvoie la liste [(nom, "UP" ou "DOWN"), ...] des interfaces actives.

    Les interfaces 'administratively down' (coupees par shutdown) sont ignorees.
    Une interface est UP si Status et Protocol sont tous deux 'up'.
    """
    texte = commande_ios("show ip interface brief")
    interfaces = []
    for ligne in texte.splitlines():
        champs = ligne.split()
        if len(champs) < 6 or champs[0] == "Interface" or "administratively" in ligne:
            continue
        nom, statut, protocole = champs[0], champs[-2], champs[-1]
        etat = "UP" if statut == "up" and protocole == "up" else "DOWN"
        interfaces.append((nom, etat))
    return interfaces


# ---------------------------------------------------------------- 3. score
def calculer_score(resultats_ping, cpu, memoire):
    """Score sur 100 : pings, CPU et memoire. Les interfaces ne comptent pas."""
    score = 100
    for _, _, perte, rtt in resultats_ping:
        if perte >= 100:
            score -= 25
        elif perte > 0:
            score -= 10
        elif rtt is not None and rtt > SEUIL_RTT:
            score -= 5
    if cpu is not None and cpu > SEUIL_CPU:
        score -= 15
    if memoire is not None and memoire > SEUIL_MEMOIRE:
        score -= 15
    score = max(score, 0)
    if score >= 80:
        etat = "Bon"
    elif score >= 50:
        etat = "Avertissement"
    else:
        etat = "Critique"
    return score, etat


# ---------------------------------------------------------------- 4. rapport
def ecrire_csv(chemin, lignes):
    # Python 2.7 : le module csv travaille en octets -> mode "wb"
    if sys.version_info[0] < 3:
        f = open(chemin, "wb")
        encoder = lambda v: (u"%s" % v).encode("utf-8")
    else:
        f = open(chemin, "w", newline="", encoding="utf-8")
        encoder = lambda v: v
    with f:
        w = csv.writer(f, delimiter=str(";"))
        for ligne in lignes:
            w.writerow([encoder(v) for v in ligne])


# ---------------------------------------------------------------- 5. purge
def garder_derniers_rapports():
    """Ne garde que les NB_RAPPORTS rapports les plus recents sur la bootflash.

    Les noms contiennent la date (rapport_AAAAMMJJ_HHMMSS.csv) : l'ordre
    alphabetique est donc l'ordre chronologique.
    """
    rapports = sorted(n for n in os.listdir(DOSSIER_RAPPORTS)
                      if n.startswith("rapport_") and n.endswith(".csv"))
    for nom in rapports[:-NB_RAPPORTS]:
        try:
            os.remove(os.path.join(DOSSIER_RAPPORTS, nom))
            journal("Ancien rapport supprime : %s" % nom)
        except OSError:
            pass


# ---------------------------------------------------------------- programme
def main():
    if not os.path.isdir(DOSSIER_RAPPORTS):
        os.makedirs(DOSSIER_RAPPORTS)
    # une seule heure pour tout le rapport : nom du fichier et colonne Date
    instant = time.localtime()
    horodatage = time.strftime("%Y%m%d_%H%M%S", instant)
    date = time.strftime("%Y-%m-%d %H:%M:%S", instant)
    equipement = lire_nom_routeur()

    resultats = []
    for nom, ip in CIBLES:
        perte, rtt = tester_ping(ip)
        resultats.append((nom, ip, perte, rtt))
        journal("Ping %s (%s) : perte %.0f %%, RTT %s ms" % (nom, ip, perte, "-" if rtt is None else rtt))

    cpu = lire_cpu()
    memoire = lire_memoire()
    uptime = lire_uptime()
    interfaces = lire_interfaces()
    score, etat = calculer_score(resultats, cpu, memoire)
    journal("%s : CPU %s %%, memoire %s %%, %d interfaces, score %d (%s)"
            % (equipement, cpu, memoire, len(interfaces), score, etat))

    lignes = [["Date", "Equipement", "Cible", "IP", "Ping", "RTT_ms", "Perte_%",
               "CPU_%", "Memoire_%", "Uptime", "Score", "Etat"]]
    for nom, ip, perte, rtt in resultats:
        lignes.append([date, equipement, nom, ip,
                       "OK" if perte < 100 else "Echec",
                       "-" if rtt is None else "%.2f" % rtt,
                       "%.0f" % perte,
                       "-" if cpu is None else cpu,
                       "-" if memoire is None else memoire,
                       uptime, score, etat])
    lignes.append([])
    lignes.append(["Interface", "Etat"])
    for nom, etat_itf in interfaces:
        lignes.append([nom, etat_itf])

    chemin = os.path.join(DOSSIER_RAPPORTS, "rapport_%s.csv" % horodatage)
    # ecriture dans un .tmp puis renommage : le PC ne voit jamais un CSV a moitie ecrit
    ecrire_csv(chemin + ".tmp", lignes)
    os.rename(chemin + ".tmp", chemin)
    journal("Rapport ecrit : %s" % chemin)

    garder_derniers_rapports()
    return 0


if __name__ == "__main__":
    sys.exit(main())
