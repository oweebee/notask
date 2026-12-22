"""Non-régression de l'éditeur de notasks (traitement de texte, blocs, coloration, vérif)."""
import random
import re

import pytest

LIRE = '(t)=>{const e=document.getElementById("e");e.innerHTML=renderFormatted(t,false,true);return richToText(e)}'
CURSEUR = '''([aiguille, ou])=>{const e=document.getElementById("e");const w=document.createTreeWalker(e,NodeFilter.SHOW_TEXT);let n;
 while((n=w.nextNode())){const i=n.textContent.indexOf(aiguille);if(i>=0){const r=document.createRange();
 r.setStart(n,ou==="debut"?i:i+aiguille.length);r.collapse(true);getSelection().removeAllRanges();getSelection().addRange(r);e.focus();return true}}return false}'''


def test_stabilite_rendu_relecture(page):
    """Rendre puis relire un contenu ne doit jamais le faire dériver (règle n°3 de CONTEXT.md)."""
    hasard = random.Random(1)
    jetons = ["mot", "deux mots", "**gras**", "*it*", "__sou__", "`code`", "```bloc\nl2```", "[arch]vieux[/arch]",
              "[arch]a\nb[/arch]", "[c:ab4047]rouge[/c]", "[url:https://x.fr]lien[/url]", "![att:3]", "\\*", "\\_",
              "\\`", "\\[", "\\\\", "\n", "\n\n", " ", "*", "_", "`", "[", "]", "**", "```"]
    cas = ["".join(hasard.choice(jetons) for _ in range(hasard.randint(1, 8))) for _ in range(300)]
    instables = page.evaluate('''(cas)=>{const e=document.getElementById("e");const lire=(t)=>{e.innerHTML=renderFormatted(t,false,true);return richToText(e)};
      return cas.filter((t)=>{const a=lire(t),b=lire(a);return a!==b})}''', cas)
    assert instables == []


def test_lignes_vides_non_doublees(page):
    """Entrée deux fois = UNE ligne vide (Chrome : <div><br></div>, voir innerBloc)."""
    page.click("#e")
    page.keyboard.type("A")
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    page.keyboard.type("B")
    assert page.evaluate('richToText(document.getElementById("e"))') == "A\n\nB"


# « Texte » entre une ouverture et une fermeture de bloc de code.
DANS_CODE = re.compile(r"```(?:(?!```).)*Texte(?:(?!```).)*```", re.S)

SCENARIOS = [
    # (texte, aiguille, position, touches, vérification du résultat)
    ("```bloc```\n\nTexte", "Texte", "debut", ["Backspace"] * 3, lambda r: not DANS_CODE.search(r)),
    ("[arch]a\nb[/arch]\n\nTexte", "Texte", "debut", ["Backspace"] * 3, lambda r: not re.search(r"\[arch\][^\[]*Texte", r)),
    ("Texte\n```bloc```", "Texte", "fin", ["Delete"] * 2, lambda r: "```bloc```" in r),
    ("```bloc```", "bloc", "fin", ["ArrowDown"], lambda r: "```bloc```" in r and r.endswith("X")),
    ("```bloc```", "bloc", "fin", ["Enter", "Enter"], lambda r: "```bloc```" in r and r.rstrip().endswith("X")),
    ("avant `code`", "code", "fin", ["ArrowRight"], lambda r: "`code`" in r and r.endswith("X")),
    ("```b```\nsuite", "b", "fin", ["Backspace", "Backspace"], lambda r: "```" not in r),
]


@pytest.mark.parametrize("texte,aiguille,ou,touches,ok", SCENARIOS)
def test_blocs_au_clavier(page, texte, aiguille, ou, touches, ok):
    """Retour arrière / Suppr / flèches / Entrée au bord des blocs (protegerBlocsCode)."""
    page.evaluate('(t)=>{document.getElementById("e").innerHTML=renderFormatted(t,false,true)}', texte)
    assert page.evaluate(CURSEUR, [aiguille, ou])
    for t in touches:
        page.keyboard.press(t)
    page.keyboard.type("X")
    r = page.evaluate('richToText(document.getElementById("e"))')
    assert ok(r), r
    assert page.evaluate(LIRE, r) == r, "résultat instable"


def _colorer(page, code):
    return page.evaluate('''(c)=>{const e=document.getElementById("e");e.innerHTML="";const p=document.createElement("pre");
      p.className="note-code-block";const k=document.createElement("code");k.textContent=c;p.append(k);e.append(p);
      colorerBlocsCode(e);return [p.dataset.langue||null,p.dataset.erreur||null,k.textContent]}''', code)


@pytest.mark.parametrize("code,langue", [
    ('Get-ChildItem -Path C:\\Temp | Where-Object { $_.Length -gt 1MB }', "powershell"),
    ('curl.exe -L -o $env:TEMP\\ff.exe "https://x.org/?a=1"', "powershell"),
    ('@echo off\nset X=%TEMP%\\a\nipconfig /all', "dos"),
    ('{"a": [1, 2], "b": true}', "json"),
    ("winget upgrade --all", "commande"),
    ("ALT+R Affichage tete haute Nvidia\nALT+Z Overlay Nvidia", None),
    ("motdepasse123", None),
])
def test_detection_langage(page, code, langue):
    l, _, texte = _colorer(page, code)
    assert l == langue
    assert texte == code, "la coloration ne doit jamais changer le texte"


@pytest.mark.parametrize("code,erreur", [
    ("Get-ChildItem | Where-Object { $_.Length -gt 1", True),
    ('{"a": [1, 2,], "b": true}', True),
    ('$x = "ok"\nWrite-Host $x', False),
    ("@'\nforeach ($a in $b) {\n'@ | Out-Null", True),
    ("@'\nforeach ($a in $b) { }\n'@ | Out-Null", False),
])
def test_verification_syntaxe(page, code, erreur):
    _, err, _ = _colorer(page, code)
    assert bool(err) == erreur, err


@pytest.mark.parametrize("texte,aiguille,ou,saisie,ok", [
    # Clavier tactile Android : keydown « Unidentified », seul beforeinput porte l'action.
    ("```b```\nsuite", "suite", "debut", "deleteContentBackward", lambda r: "suite" in r and not DANS_CODE.search(r.replace("suite", "Texte"))),
    ("Texte\n```bloc```", "Texte", "fin", "deleteContentForward", lambda r: "```bloc```" in r),
    ("```bloc\n```", "bloc", "fin", "insertParagraph", lambda r: "```" in r),
])
def test_blocs_clavier_tactile(page, texte, aiguille, ou, saisie, ok):
    page.evaluate('(t)=>{document.getElementById("e").innerHTML=renderFormatted(t,false,true)}', texte)
    assert page.evaluate(CURSEUR, [aiguille, ou])
    annule = page.evaluate('''(t)=>{const ev=new InputEvent("beforeinput",{inputType:t,cancelable:true,bubbles:true});
      document.getElementById("e").dispatchEvent(ev);return ev.defaultPrevented}''', saisie)
    r = page.evaluate('richToText(document.getElementById("e"))')
    assert annule, "beforeinput non pris en charge"
    assert ok(r), r

@pytest.mark.parametrize("lignes,attendu", [
    # (id, échéance, journée complète, cochée) ; None = texte entre deux groupes.
    ([(1, "", 0, 0), (2, "2027-02-01T09:00:00Z", 0, 0), (3, "2027-01-05T09:00:00Z", 0, 0), (4, "", 0, 0)], [3, 2, 1, 4]),
    ([(1, "", 0, 0), (2, "", 0, 0)], [1, 2]),
    # Cochée : compte comme non datée. Journée complète : avant l'heure du même jour.
    ([(1, "2027-01-01T09:00:00Z", 0, 1), (2, "2027-01-05T12:00:00Z", 0, 0), (3, "2027-01-05T00:00:00Z", 1, 0)], [3, 2, 1]),
    # Un texte sépare deux groupes : chacun est trié à sa place.
    ([(1, "", 0, 0), (2, "2027-01-05T09:00:00Z", 0, 0), None, (3, "", 0, 0), (4, "2027-01-02T09:00:00Z", 0, 0)], [2, 1, None, 4, 3]),
])
def test_tri_lignes_par_echeance(page, lignes, attendu):
    texte = "\n".join("milieu" if l is None else f"[ligne:{l[0]}]" for l in lignes)
    r = page.evaluate('''([t,ls])=>{const e=document.getElementById("e");e.innerHTML=renderFormatted(t,false,true);
      ls.filter(Boolean).forEach(([id,due,jour,coche])=>{const b=e.querySelector(`[data-ligne="${id}"]`);
        b.dataset.due=due;b.dataset.allDay=jour?"1":"";b.querySelector(".note-ligne-case").checked=!!coche;b.querySelector(".note-ligne-txt").textContent="l"+id});
      trierLignesParEcheance(e);return richToText(e)}''', [texte, lignes])
    vus = [None if m == "milieu" else int(m[7:-1]) for m in re.findall(r"\[ligne:\d+\]|milieu", r)]
    assert vus == attendu, r
