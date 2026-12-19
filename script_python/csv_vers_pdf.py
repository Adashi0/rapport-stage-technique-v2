# -*- coding: utf-8 -*-
"""
csv_vers_pdf.py - Conversion automatique des rapports CSV de supervision en PDF.
A executer sur le PC Windows (Python 3, bibliotheque reportlab).

Les fichiers rapport_AAAAMMJJ_HHMMSS.csv arrivent (SCP) dans
C:\\Users\\<vous>\\rapports. Ce script :
  - repere chaque nouveau CSV (ou un CSV plus recent que son PDF),
  - attend que le fichier soit completement recu,
  - cree le PDF du meme nom dans le sous-dossier "pdf" : logo ONDA, score et
    etat en couleur, tableau des pings, CPU, memoire, interfaces, uptime, et
    courbes d'evolution calculees sur les rapports precedents (page 2).

Le fichier logo_onda.png doit se trouver dans le meme dossier que ce script.

Utilisation :
  python csv_vers_pdf.py                 convertit les nouveaux CSV une fois puis s'arrete
  python csv_vers_pdf.py --surveiller    surveille le dossier en continu (toutes les 10 s)
  python csv_vers_pdf.py --dossier D:\\autre\\dossier --surveiller
"""
import argparse
import csv
import glob
import os
import sys
import time
from datetime import datetime

from reportlab.graphics.charts.lineplots import LinePlot
from reportlab.graphics.shapes import Drawing, String
from reportlab.graphics.widgets.markers import makeMarker
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (HRFlowable, Image, PageBreak, Paragraph,
                                SimpleDocTemplate, Spacer, Table, TableStyle)

DOSSIER_DEFAUT = os.path.join(os.path.expanduser("~"), "rapports")   # C:\Users\<vous>\rapports
INTERVALLE = 10          # secondes entre deux verifications du dossier
DELAI_STABLE = 5         # un CSV non modifie depuis 5 s est considere complet
NB_HISTORIQUE = 10       # nombre de rapports dans les courbes d'evolution
NB_RAPPORTS = 10         # on ne garde que les 10 derniers CSV (et leurs PDF) sur le PC

LOGO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo_onda.png")
POLICE = "Helvetica"
POLICE_GRAS = "Helvetica-Bold"
POLICE_ITALIQUE = "Helvetica-Oblique"

# Charte graphique
PRIMARY = colors.Color(18 / 255.0, 62 / 255.0, 107 / 255.0)      # RGB (18, 62, 107)
SECONDARY = colors.Color(37 / 255.0, 102 / 255.0, 155 / 255.0)   # RGB (37, 102, 155)
GRIS = colors.HexColor("#E8EEF5")        # fond clair des libelles (teinte de primary)
FILET = colors.HexColor("#B8C7D9")       # bordures des tableaux

# Couleurs d'etat : elles portent un sens (Bon / Avertissement / Critique, UP / DOWN)
VERT = colors.HexColor("#2E7D32")
ORANGE = colors.HexColor("#EF6C00")
ROUGE = colors.HexColor("#C62828")


# ---------------------------------------------------------------- lecture CSV
def nombre(valeur):
    """'12.5' -> 12.5 ; '-' ou vide -> None."""
    try:
        return float(str(valeur).replace(",", "."))
    except (TypeError, ValueError):
        return None


def lire_sections(chemin):
    """Decoupe le CSV en sections separees par une ligne vide."""
    with open(chemin, newline="", encoding="utf-8-sig") as f:
        lignes = list(csv.reader(f, delimiter=";"))
    sections, courante = [], []
    for l in lignes:
        if not any(c.strip() for c in l):
            if courante:
                sections.append(courante)
            courante = []
        else:
            courante.append(l)
    if courante:
        sections.append(courante)
    return sections


def lire_csv(chemin):
    """Lignes de la section des pings (liste de dictionnaires)."""
    sections = lire_sections(chemin)
    if not sections:
        return []
    entete = sections[0][0]
    return [dict(zip(entete, l)) for l in sections[0][1:]]


def lire_interfaces(chemin):
    """Section des interfaces : [(nom, etat), ...] (vide pour les anciens rapports)."""
    for section in lire_sections(chemin)[1:]:
        if section[0][:1] == ["Interface"]:
            return [(l[0], l[1] if len(l) > 1 else "") for l in section[1:]]
    return []


def resume(lignes):
    """Valeurs globales d'un rapport (identiques sur toutes les lignes)."""
    p = lignes[0]
    rtts = [nombre(l["RTT_ms"]) for l in lignes if nombre(l["RTT_ms"]) is not None]
    return {
        "date": p["Date"],
        "equipement": p["Equipement"],
        "cpu": nombre(p["CPU_%"]),
        "memoire": nombre(p["Memoire_%"]),
        "interfaces": p.get("Interfaces", ""),     # anciens rapports seulement
        "uptime": p["Uptime"],
        "score": nombre(p["Score"]),
        "etat": p["Etat"],
        "rtt_moyen": sum(rtts) / len(rtts) if rtts else None,
    }


def couleur_etat(etat):
    etat = (etat or "").lower()
    if etat.startswith("bon"):
        return VERT
    if etat.startswith("avert"):
        return ORANGE
    return ROUGE


def couleur_seuil(valeur, seuil):
    if valeur is None:
        return colors.black
    return ROUGE if valeur > seuil else VERT


# ---------------------------------------------------------------- courbes
def courbe(titre, points, unite, couleur, y_max=None, largeur=8.3 * cm):
    """Petit graphique (reportlab) : points = [(indice, valeur), ...]."""
    d = Drawing(largeur, 5.5 * cm)
    d.add(String(0, 5.5 * cm - 12, titre, fontName=POLICE_GRAS, fontSize=10))
    if len(points) < 2:
        d.add(String(0, 2.5 * cm, "Pas encore assez de rapports.",
                     fontName=POLICE_ITALIQUE, fontSize=9, fillColor=colors.grey))
        return d
    lp = LinePlot()
    lp.x, lp.y = 1.2 * cm, 0.6 * cm
    lp.width, lp.height = largeur - 1.6 * cm, 4.2 * cm
    lp.data = [points]
    lp.lines[0].strokeColor = couleur
    lp.lines[0].strokeWidth = 1.5
    lp.lines[0].symbol = makeMarker("FilledCircle", size=3, fillColor=couleur)
    valeurs = [v for _, v in points]
    lp.yValueAxis.valueMin = 0
    lp.yValueAxis.valueMax = y_max if y_max else max(valeurs) * 1.2 + 1
    lp.yValueAxis.labels.fontName = POLICE
    lp.yValueAxis.labels.fontSize = 7
    lp.yValueAxis.labelTextFormat = lambda v: "%g %s" % (round(v, 2), unite)
    lp.xValueAxis.valueMin = points[0][0]
    lp.xValueAxis.valueMax = points[-1][0]
    lp.xValueAxis.labels.fontName = POLICE
    lp.xValueAxis.labels.fontSize = 6
    lp.xValueAxis.visibleLabels = 0
    lp.yValueAxis.visibleGrid = 1
    lp.yValueAxis.gridStrokeColor = colors.HexColor("#DDE4EC")
    d.add(lp)
    return d


def historique(dossier, chemin_courant):
    """Resumes des NB_HISTORIQUE derniers rapports jusqu'au rapport courant."""
    fichiers = sorted(glob.glob(os.path.join(dossier, "rapport_*.csv")))
    fichiers = [f for f in fichiers if os.path.basename(f) <= os.path.basename(chemin_courant)]
    resumes = []
    for f in fichiers[-NB_HISTORIQUE:]:
        try:
            lignes = lire_csv(f)
            if lignes:
                resumes.append(resume(lignes))
        except Exception:
            pass
    return resumes


# ---------------------------------------------------------------- PDF
class CanvasNumerote(rl_canvas.Canvas):
    """Canvas qui connait le nombre total de pages (pour 'Page 1/2')."""

    def __init__(self, *args, **kwargs):
        rl_canvas.Canvas.__init__(self, *args, **kwargs)
        self._pages_sauvees = []

    def showPage(self):
        self._pages_sauvees.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages_sauvees)
        for etat in self._pages_sauvees:
            self.__dict__.update(etat)
            self.setFont(POLICE, 8)
            self.setFillColor(colors.grey)
            self.drawRightString(A4[0] - 2 * cm, 1 * cm, "Page %d/%d" % (self._pageNumber, total))
            rl_canvas.Canvas.showPage(self)
        rl_canvas.Canvas.save(self)


def entete_logo(r, styles):
    """Bandeau de premiere page : logo a gauche, organisme a droite, filet secondary."""
    droite = ParagraphStyle("d", parent=styles["Normal"], fontName=POLICE, fontSize=9,
                            leading=12, alignment=2, textColor=PRIMARY)
    texte = Paragraph("<b>ONDA &ndash; CRCSNA Casablanca</b><br/>R&eacute;seau RINAM", droite)
    if os.path.exists(LOGO):
        largeur = 5.2 * cm
        logo = Image(LOGO, width=largeur, height=largeur * 412.0 / 1200.0)
        logo.hAlign = "LEFT"
    else:
        logo = ""                       # logo absent : le rapport reste generable
    entete = Table([[logo, texte]], colWidths=[9 * cm, 8 * cm])
    entete.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    return entete


def creer_pdf(chemin_csv, chemin_pdf):
    lignes = lire_csv(chemin_csv)
    if not lignes:
        raise ValueError("CSV vide")
    r = resume(lignes)
    styles = getSampleStyleSheet()
    normal = ParagraphStyle("n", parent=styles["Normal"], fontName=POLICE, fontSize=10)
    titre = ParagraphStyle("t", parent=styles["Title"], fontName=POLICE_GRAS, fontSize=18,
                           leading=22, alignment=0, textColor=PRIMARY, spaceBefore=6, spaceAfter=2)
    sous_titre_doc = ParagraphStyle("st", parent=normal, fontSize=10, textColor=SECONDARY,
                                    spaceAfter=4)
    section = ParagraphStyle("s", parent=styles["Heading2"], fontName=POLICE_GRAS, fontSize=12,
                             spaceBefore=12, spaceAfter=2, textColor=PRIMARY)

    def titre_section(texte):
        return [Paragraph(texte, section),
                HRFlowable(width="100%", thickness=1, color=SECONDARY, spaceBefore=1, spaceAfter=5)]

    elements = [
        entete_logo(r, styles),
        Spacer(1, 0.3 * cm),
        HRFlowable(width="100%", thickness=2, color=PRIMARY, spaceAfter=4),
        Paragraph("Rapport de supervision", titre),
        Paragraph("Connectivit&eacute; et &eacute;tat de sant&eacute; des &eacute;quipements r&eacute;seau",
                  sous_titre_doc),
        Paragraph("&Eacute;quipement : <b>%s</b> &nbsp;&nbsp;|&nbsp;&nbsp; Date : <b>%s</b>"
                  % (r["equipement"], r["date"]), normal),
        Spacer(1, 0.4 * cm),
    ]

    # Bandeau score / etat (couleur de l'etat : vert / orange / rouge)
    c = couleur_etat(r["etat"])
    score_txt = "-" if r["score"] is None else "%d / 100" % r["score"]
    bandeau = Table([["Score de santé", score_txt, "État", r["etat"]]],
                    colWidths=[4 * cm, 4.5 * cm, 2.5 * cm, 6 * cm], rowHeights=1.2 * cm)
    bandeau.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), c),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.white),
        ("FONTNAME", (0, 0), (-1, -1), POLICE_GRAS),
        ("FONTSIZE", (1, 0), (1, 0), 18),
        ("FONTSIZE", (3, 0), (3, 0), 16),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("FONTSIZE", (0, 0), (0, 0), 11),
        ("FONTSIZE", (2, 0), (2, 0), 11),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    elements.append(bandeau)

    # Etat de sante
    elements += titre_section("État de santé du routeur")

    def fmt(v, u):
        return "-" if v is None else "%g %s" % (v, u)
    lignes_sante = [
        ["CPU (1 min)", fmt(r["cpu"], "%")],
        ["Mémoire utilisée", fmt(r["memoire"], "%")],
        ["Uptime", r["uptime"] or "-"],
    ]
    if r["interfaces"]:                      # ancien format : resume dans une colonne
        lignes_sante.append(["Interfaces", r["interfaces"]])
    sante = Table(lignes_sante, colWidths=[5 * cm, 12 * cm])
    sante.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), POLICE),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("GRID", (0, 0), (-1, -1), 0.5, FILET),
        ("BACKGROUND", (0, 0), (0, -1), GRIS),
        ("TEXTCOLOR", (0, 0), (0, -1), PRIMARY),
        ("FONTNAME", (0, 0), (0, -1), POLICE_GRAS),
        ("TEXTCOLOR", (1, 0), (1, 0), couleur_seuil(r["cpu"], 80)),
        ("TEXTCOLOR", (1, 1), (1, 1), couleur_seuil(r["memoire"], 85)),
        ("FONTNAME", (1, 0), (1, 1), POLICE_GRAS),
    ]))
    elements.append(sante)

    # Tableau des pings
    elements += titre_section("Connectivité (ping)")
    donnees = [["Cible", "Adresse IP", "Résultat", "RTT moyen (ms)", "Perte (%)"]]
    style = [
        ("FONTNAME", (0, 0), (-1, -1), POLICE),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("GRID", (0, 0), (-1, -1), 0.5, FILET),
        ("BACKGROUND", (0, 0), (-1, 0), PRIMARY),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), POLICE_GRAS),
        ("ALIGN", (2, 0), (-1, -1), "CENTER"),
    ]
    for i, l in enumerate(lignes, start=1):
        donnees.append([l["Cible"], l["IP"], l["Ping"], l["RTT_ms"], l["Perte_%"]])
        perte = nombre(l["Perte_%"]) or 0
        coul = VERT if perte == 0 else (ORANGE if perte < 100 else ROUGE)
        style += [("TEXTCOLOR", (2, i), (2, i), coul), ("FONTNAME", (2, i), (2, i), POLICE_GRAS),
                  ("TEXTCOLOR", (4, i), (4, i), coul)]
    tab = Table(donnees, colWidths=[3.5 * cm, 3.5 * cm, 3 * cm, 3.5 * cm, 3.5 * cm])
    tab.setStyle(TableStyle(style))
    elements.append(tab)

    # Etat des interfaces (informatif : non pris en compte dans le score)
    interfaces = lire_interfaces(chemin_csv)
    if interfaces:
        elements += titre_section("État des interfaces <font size=9 color='#607D8B'>"
                                  "(information, non compté dans le score)</font>")
        donnees = [["Interface", "État"]]
        style = [
            ("GRID", (0, 0), (-1, -1), 0.5, FILET),
            ("BACKGROUND", (0, 0), (-1, 0), PRIMARY),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, -1), POLICE),
            ("FONTNAME", (0, 0), (-1, 0), POLICE_GRAS),
            ("ALIGN", (1, 0), (1, -1), "CENTER"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]
        for i, (nom, etat_itf) in enumerate(interfaces, start=1):
            donnees.append([nom, etat_itf])
            style += [("TEXTCOLOR", (1, i), (1, i), VERT if etat_itf.upper() == "UP" else ROUGE),
                      ("FONTNAME", (1, i), (1, i), POLICE_GRAS)]
        t = Table(donnees, colWidths=[6 * cm, 3 * cm], hAlign="LEFT")
        t.setStyle(TableStyle(style))
        elements.append(t)

    # Page 2 : courbes d'evolution
    hist = historique(os.path.dirname(chemin_csv), chemin_csv)
    elements.append(PageBreak())
    elements.append(Spacer(1, 0.5 * cm))
    elements += titre_section("Évolution sur les %d derniers rapports "
                              "<font size=9 color='#607D8B'>(du %s au %s)</font>"
                              % (len(hist), hist[0]["date"], hist[-1]["date"]))

    def serie(cle):
        return [(i, h[cle]) for i, h in enumerate(hist) if h[cle] is not None]
    graphes = Table([
        [courbe("Score de santé", serie("score"), "", PRIMARY, 100),
         courbe("CPU (%)", serie("cpu"), "%", SECONDARY, 100)],
        [courbe("Mémoire (%)", serie("memoire"), "%", PRIMARY, 100),
         courbe("RTT moyen des pings (ms)", serie("rtt_moyen"), "ms", SECONDARY)],
    ], colWidths=[8.5 * cm, 8.5 * cm], rowHeights=[6.2 * cm, 6.2 * cm])
    graphes.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0),
                                 ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    elements.append(graphes)

    pied = "Généré automatiquement le %s à partir de %s" % (
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"), os.path.basename(chemin_csv))

    def pied_de_page(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(SECONDARY)
        canvas.setLineWidth(0.8)
        canvas.line(2 * cm, 1.45 * cm, A4[0] - 2 * cm, 1.45 * cm)
        canvas.setFont(POLICE, 8)
        canvas.setFillColor(colors.grey)
        canvas.drawString(2 * cm, 1 * cm, pied)
        if doc.page > 1:                 # logo seulement en page 1 : rappel discret en page 2
            canvas.setFillColor(PRIMARY)
            canvas.setFont(POLICE_GRAS, 9)
            canvas.drawString(2 * cm, A4[1] - 1.1 * cm,
                              "Rapport de supervision - %s - %s" % (r["equipement"], r["date"]))
            canvas.setStrokeColor(PRIMARY)
            canvas.setLineWidth(1.5)
            canvas.line(2 * cm, A4[1] - 1.3 * cm, A4[0] - 2 * cm, A4[1] - 1.3 * cm)
        canvas.restoreState()

    doc = SimpleDocTemplate(chemin_pdf, pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm,
                            topMargin=1.5 * cm, bottomMargin=2 * cm,
                            title="Rapport de supervision %s" % r["date"],
                            author="ONDA - CRCSNA Casablanca")
    doc.build(elements, onFirstPage=pied_de_page, onLaterPages=pied_de_page,
              canvasmaker=CanvasNumerote)


# ---------------------------------------------------------------- boucle
def garder_derniers(dossier, dossier_pdf):
    """Ne garde que les NB_RAPPORTS derniers CSV, et supprime les PDF correspondants."""
    anciens = sorted(glob.glob(os.path.join(dossier, "rapport_*.csv")))[:-NB_RAPPORTS]
    for chemin_csv in anciens:
        nom = os.path.splitext(os.path.basename(chemin_csv))[0]
        for chemin in (chemin_csv, os.path.join(dossier_pdf, nom + ".pdf")):
            try:
                os.remove(chemin)
            except OSError:
                pass
        print("%s  Ancien rapport supprime : %s" % (time.strftime("%H:%M:%S"), nom), flush=True)


def convertir_nouveaux(dossier):
    dossier_pdf = os.path.join(dossier, "pdf")
    os.makedirs(dossier_pdf, exist_ok=True)
    garder_derniers(dossier, dossier_pdf)
    nb = 0
    for chemin_csv in sorted(glob.glob(os.path.join(dossier, "rapport_*.csv"))):
        nom = os.path.splitext(os.path.basename(chemin_csv))[0] + ".pdf"
        chemin_pdf = os.path.join(dossier_pdf, nom)
        mtime = os.path.getmtime(chemin_csv)
        if os.path.exists(chemin_pdf) and os.path.getmtime(chemin_pdf) >= mtime:
            continue                       # deja converti
        if time.time() - mtime < DELAI_STABLE:
            continue                       # encore en cours de reception
        try:
            creer_pdf(chemin_csv, chemin_pdf)
            print("%s  PDF cree : %s" % (time.strftime("%H:%M:%S"), chemin_pdf), flush=True)
            nb += 1
        except Exception as exc:
            print("%s  Erreur sur %s : %s" % (time.strftime("%H:%M:%S"), chemin_csv, exc), flush=True)
    return nb


def main():
    p = argparse.ArgumentParser(description="Conversion automatique CSV -> PDF")
    p.add_argument("--dossier", default=DOSSIER_DEFAUT, help="dossier ou arrivent les CSV")
    p.add_argument("--surveiller", action="store_true", help="surveiller le dossier en continu")
    a = p.parse_args()
    if not os.path.isdir(a.dossier):
        print("Dossier introuvable : %s" % a.dossier)
        return 1
    if not a.surveiller:
        convertir_nouveaux(a.dossier)
        return 0
    print("Surveillance de %s (Ctrl+C pour arreter)" % a.dossier, flush=True)
    while True:
        convertir_nouveaux(a.dossier)
        time.sleep(INTERVALLE)


if __name__ == "__main__":
    sys.exit(main())
