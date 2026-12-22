"""Banc de tests du FRONT (éditeur, coloration, vérification de code) — sans serveur.

Les fonctions testées sont extraites d'app/static/app.js (par leur nom) avec
leurs dépendances, résolues automatiquement : on recharge tant qu'une
ReferenceError nomme un symbole manquant. Ainsi les tests portent sur le code
RÉEL, sans charger toute l'application (qui exige connexion + chiffrement).
"""
import re
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[2]
APP_JS = (RACINE / "app" / "static" / "app.js").read_text(encoding="utf-8")
HLJS = RACINE / "app" / "static" / "vendor" / "highlight.min.js"

# Fonctions / constantes de départ ; les dépendances sont ajoutées toutes seules.
NOMS_DEPART = ["renderFormatted", "richToText", "texteCodeSansBouton", "escapeHtml", "cssColorToHex",
               "protegerBlocsCode", "placerCurseurEnFin", "colorerBlocsCode", "verifierCode",
               "verifierEtSurligner", "trierLignesParEcheance", "brancherVerifCodeEnDirect", "NOTE_IMG_MARK",
               # colorerBlocsCode avale ses erreurs (try/catch) : ses dépendances sont listées d'office.
               "LANGUES_CODE", "NOMS_LANGUES_CODE", "resembleCommande", "colorerNomsDeCommande",
               "equilibreCode", "textesDuCode", "rangeCode", "majSurlignagesCode", "SURLIGNAGES_CODE"]
SONDE = """(() => { const e = document.createElement('div');
  e.innerHTML = renderFormatted("a **b** *i* __u__ `c` ```x\\ny``` [arch]z[/arch] [c:ab4047]r[/c] [url:http://x]l[/url] ![att:3] [audio:4] [ligne:5] \\\\* e", false, true);
  richToText(e); const p = document.createElement('pre'); p.className = 'note-code-block';
  const k = document.createElement('code'); k.textContent = 'Write-Host $x'; p.append(k); e.append(p); colorerBlocsCode(e);
  if (p.dataset.langue !== 'powershell') throw new Error('coloration inactive (dépendance manquante ?)'); })()"""


def extraire(nom):
    m = re.search(r"\n(?:async )?function " + re.escape(nom) + r"\(", APP_JS)
    if m:
        i = m.start() + 1
        return APP_JS[i:APP_JS.index("\n}\n", i) + 3]
    m = re.search(r"\n(?:const|let|var) " + re.escape(nom) + r"\b", APP_JS)
    if not m:
        return None
    i = m.start() + 1
    premiere = APP_JS[i:APP_JS.index("\n", i)]
    if re.sub(r"\s*//.*$", "", premiere).rstrip().endswith(";"):
        return premiere + "\n"
    if premiere.rstrip().endswith(("{", "[", "(")):
        fin = re.search(r"\n[}\])][^\n]*;\n", APP_JS[i:]).end()
        return APP_JS[i:i + fin]
    return APP_JS[i:APP_JS.index(";\n", i) + 2]


@pytest.fixture(scope="session")
def code_front():
    from playwright.sync_api import sync_playwright
    noms = list(NOMS_DEPART)
    with sync_playwright() as p:
        nav = p.chromium.launch()
        for _ in range(60):
            js = "".join(extraire(n) or "" for n in noms)
            page = nav.new_page()
            page.set_content("<div></div>")
            page.add_script_tag(path=str(HLJS))
            try:
                page.add_script_tag(content=js)
                page.evaluate(SONDE)
                page.close()
                break
            except Exception as e:  # noqa: BLE001
                page.close()
                m = re.search(r"ReferenceError: (\w+) is not defined", str(e))
                assert m and "renderFormatted is not defined" not in str(e) or m and m.group(1) != "renderFormatted", \
                    f"échec de chargement du banc (erreur de syntaxe dans l'extrait ?) : {e}"
                noms.append(m.group(1))
        else:
            pytest.fail("dépendances non résolues")
        nav.close()
    return js


@pytest.fixture()
def page(code_front):
    """Nouvelle page par test (set_content garde le contexte JS : « already declared »)."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        nav = p.chromium.launch()
        pg = nav.new_page()
        erreurs = []
        pg.on("pageerror", lambda e: erreurs.append(str(e)))
        pg.set_content('<div id="e" contenteditable="true" style="white-space:pre-wrap"></div>')
        pg.add_script_tag(path=str(HLJS))
        pg.add_script_tag(content=code_front + ';protegerBlocsCode(document.getElementById("e"));')
        pg.erreurs = erreurs
        yield pg
        assert not erreurs, erreurs
        nav.close()
