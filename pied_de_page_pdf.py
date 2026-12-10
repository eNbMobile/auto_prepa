"""Pied de page commun des PDF (anticipation, contrôle de stocks, stocks
insuffisants) : « Généré le JJ/MM/AAAA à HH:MM » à gauche et « Page X/Y » à
droite, heure de Paris.

Usage : doc.build(elements, canvasmaker=canvas_pied_de_page())
"""
from datetime import datetime
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Europe/Paris")


def canvas_pied_de_page(genere_le=None, marge_gauche=None, marge_droite=None):
    """Retourne une classe de canvas reportlab qui dessine le pied de page sur
    chaque page. Le total de pages n'est connu qu'à la fin : les pages sont
    mémorisées puis dessinées au save()."""
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    genere_le = genere_le or datetime.now(_TZ)
    texte_gauche = genere_le.strftime("Généré le %d/%m/%Y à %H:%M")
    gauche = 5 * mm if marge_gauche is None else marge_gauche
    droite = 5 * mm if marge_droite is None else marge_droite

    class _CanvasPiedDePage(canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._pages = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._pages)
            for etat in self._pages:
                self.__dict__.update(etat)
                self._dessiner_pied(total)
                super().showPage()
            super().save()

        def _dessiner_pied(self, total):
            largeur = self._pagesize[0]
            y = 3 * mm
            self.saveState()
            self.setFont("Helvetica", 7)
            self.setFillGray(0.35)
            self.drawString(gauche, y, texte_gauche)
            self.drawRightString(largeur - droite, y, f"Page {self._pageNumber}/{total}")
            self.restoreState()

    return _CanvasPiedDePage
