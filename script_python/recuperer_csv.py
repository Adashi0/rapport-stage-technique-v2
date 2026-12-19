# -*- coding: utf-8 -*-
"""
recuperer_csv.py - Le PC va chercher les rapports CSV sur le routeur (SSH/SCP
avec Paramiko), puis les convertit en PDF. A executer sur le PC Windows, en
Python 3, sous votre propre compte (aucun droit administrateur necessaire).

Toutes les 30 secondes :
  1. connexion SSH au routeur avec la cle du PC          (Paramiko)
  2. liste des rapports : "dir bootflash:supervision/rapports/"
  3. telechargement SCP de ceux qui manquent             (module scp, base sur Paramiko)
  4. creation du PDF de chaque nouveau CSV               (csv_vers_pdf.py, meme dossier)

Les CSV arrivent dans %USERPROFILE%\\rapports et les PDF dans %USERPROFILE%\\rapports\\pdf.

Installation : python -m pip install --user "paramiko<4" scp reportlab
(Paramiko 4 et plus a supprime les algorithmes ssh-rsa et diffie-hellman-group14-sha1,
les seuls que connait IOS XE 16.6 : il faut donc rester en version 3.x.)

Utilisation :
  python recuperer_csv.py --test         teste la connexion (affiche "show clock")
  python recuperer_csv.py --envoyer supervision.py   copie un fichier vers bootflash:
  python recuperer_csv.py                une seule recuperation puis arret
  python recuperer_csv.py --surveiller   recuperation + conversion toutes les 30 s
"""
import argparse
import os
import re
import sys
import time

import paramiko
from scp import SCPClient

if int(paramiko.__version__.split(".")[0]) >= 4:
    sys.exit('Paramiko %s est trop recent pour IOS XE 16.6. Tapez : '
             'python -m pip install --user "paramiko<4"' % paramiko.__version__)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import csv_vers_pdf  # noqa: E402

# ---------------------------------------------------------------- parametres
ROUTEUR = "192.168.2.253"
PORT = 22
UTILISATEUR = "superviseur"
CLE_PRIVEE = os.path.join(os.path.expanduser("~"), ".ssh", "id_rsa_routeur")
# Si la cle ci-dessus n'existe pas, le script se connecte avec ce mot de passe
# (celui du compte superviseur du routeur). La cle reste la methode conseillee.
MOT_DE_PASSE = ""
HOTES_CONNUS = os.path.join(os.path.expanduser("~"), ".ssh", "known_hosts_routeur")
DOSSIER_ROUTEUR = "bootflash:supervision/rapports/"
DOSSIER_PC = os.path.join(os.path.expanduser("~"), "rapports")
INTERVALLE = 30                                    # secondes entre deux passages
MOTIF = re.compile(r"rapport_\d{8}_\d{6}\.csv")


def journal(message):
    print("%s  %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), message), flush=True)


# ---------------------------------------------------------------- SSH
def connecter():
    """Ouvre une connexion SSH authentifiee par cle vers le routeur.

    IOS XE n'accepte qu'une commande par connexion : on ouvre donc une
    connexion pour la liste, puis une par fichier telecharge.
    """
    client = paramiko.SSHClient()
    if os.path.exists(HOTES_CONNUS):
        client.load_host_keys(HOTES_CONNUS)
    # premiere connexion : la cle du routeur est enregistree, puis verifiee aux suivantes
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    if os.path.exists(CLE_PRIVEE):
        identifiants = {"pkey": paramiko.RSAKey.from_private_key_file(CLE_PRIVEE)}
    elif MOT_DE_PASSE:
        identifiants = {"password": MOT_DE_PASSE}
    else:
        raise RuntimeError("ni cle %s ni MOT_DE_PASSE renseigne dans le script" % CLE_PRIVEE)
    client.connect(
        ROUTEUR, port=PORT, username=UTILISATEUR, **identifiants,
        look_for_keys=False, allow_agent=False,
        timeout=10, banner_timeout=15, auth_timeout=15,
        # IOS XE 16.6 ne connait que la signature RSA historique (ssh-rsa / SHA-1)
        disabled_algorithms={"pubkeys": ["rsa-sha2-512", "rsa-sha2-256"]},
    )
    os.makedirs(os.path.dirname(HOTES_CONNUS), exist_ok=True)
    client.save_host_keys(HOTES_CONNUS)
    return client


def commande(texte):
    """Execute une commande IOS et renvoie sa sortie."""
    client = connecter()
    try:
        _, sortie, _ = client.exec_command(texte, timeout=30)
        return sortie.read().decode("utf-8", "replace")
    finally:
        client.close()


def lister_routeur():
    return sorted(set(MOTIF.findall(commande("dir " + DOSSIER_ROUTEUR))))


def telecharger(nom, destination):
    client = connecter()
    try:
        # sanitize : IOS refuse les guillemets que le module ajoute par defaut
        with SCPClient(client.get_transport(), sanitize=lambda chemin: chemin,
                       socket_timeout=30) as scp:
            scp.get(DOSSIER_ROUTEUR + nom, destination)
    finally:
        client.close()


def envoyer(chemin_local):
    """Copie un fichier du PC vers la racine de la bootflash (ex. supervision.py)."""
    client = connecter()
    try:
        with SCPClient(client.get_transport(), sanitize=lambda chemin: chemin,
                       socket_timeout=30) as scp:
            scp.put(chemin_local, "bootflash:" + os.path.basename(chemin_local))
    finally:
        client.close()


# ---------------------------------------------------------------- boucle
def un_passage(dossier):
    dossier_tmp = os.path.join(dossier, ".telechargement")
    os.makedirs(dossier_tmp, exist_ok=True)
    try:
        distants = lister_routeur()
    except Exception as exc:
        journal("Routeur injoignable : %s" % exc)
        distants = []
    for nom in distants:
        if os.path.exists(os.path.join(dossier, nom)):
            continue                                  # deja recupere
        tmp = os.path.join(dossier_tmp, nom)
        try:
            telecharger(nom, tmp)
            # deplacement en une fois : le convertisseur ne voit jamais un fichier partiel
            os.replace(tmp, os.path.join(dossier, nom))
            journal("CSV recupere : %s" % nom)
        except Exception as exc:
            journal("Echec telechargement %s : %s" % (nom, exc))
    csv_vers_pdf.DELAI_STABLE = 0     # les fichiers sont complets des leur arrivee
    csv_vers_pdf.convertir_nouveaux(dossier)


def main():
    p = argparse.ArgumentParser(description="Recuperation SCP (Paramiko) des CSV + conversion PDF")
    p.add_argument("--dossier", default=DOSSIER_PC, help="dossier local des rapports")
    p.add_argument("--surveiller", action="store_true", help="recommencer toutes les 30 s")
    p.add_argument("--test", action="store_true", help="tester la connexion SSH")
    p.add_argument("--envoyer", metavar="FICHIER", help="copier un fichier vers bootflash:")
    a = p.parse_args()
    if a.envoyer:
        envoyer(a.envoyer)
        print("Fichier copie vers bootflash:%s" % os.path.basename(a.envoyer))
        return 0
    if a.test:
        print(commande("show clock").strip())
        print("Connexion SSH : OK")
        return 0
    os.makedirs(a.dossier, exist_ok=True)
    if not a.surveiller:
        un_passage(a.dossier)
        return 0
    journal("Recuperation automatique depuis %s toutes les %d s (Ctrl+C pour arreter)"
            % (ROUTEUR, INTERVALLE))
    while True:
        un_passage(a.dossier)
        time.sleep(INTERVALLE)


if __name__ == "__main__":
    sys.exit(main())
