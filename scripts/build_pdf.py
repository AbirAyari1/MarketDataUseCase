"""Génère les PDF de la documentation (docs/pdf/) aux couleurs de Qallaline.

Sources : docs/dossier-technique.md, docs/adr/ADR-*.md, README.md et les rapports de docs/ (charge, EXPLAIN, qualité,
restauration, catalogue de données).
Rendu : Markdown → HTML (charte de l'interface : parchemin, encre indigo, or ancien) → PDF par Microsoft Edge sans
fenêtre. Relancer après chaque modification d'un de ces fichiers :

    .venv\\Scripts\\python scripts\\build_pdf.py
"""
from __future__ import annotations

import html
import json
import re
import subprocess
import tempfile
from datetime import date, datetime
from pathlib import Path

import markdown
from pypdf import PdfReader, PdfWriter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "pdf"
# Edge, sinon Chrome (même moteur) : Edge peut se terminer sans erreur et sans rien imprimer.
BROWSERS = [Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")]
SCHOOL = "Mastère Spécialisé Data & Generative AI Engineering — Efrei"
MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
TODAY = date.today()
DATE_FR = f"{TODAY.day} {MONTHS[TODAY.month - 1]} {TODAY.year}"

# Monogramme de l'interface (ui/src/app/shared/logo.ts) : étoile à huit branches en ruban, double cercle d'or.
LOGO = """<svg class="mark" viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg">
  <circle cx="32" cy="32" r="30.5" fill="none" stroke="#d2b06d" stroke-width="1"/>
  <circle cx="32" cy="32" r="27.5" fill="none" stroke="#d2b06d" stroke-width=".6"/>
  <path d="M16 16H48V48H16Z M32 9.4L54.6 32 32 54.6 9.4 32Z" fill="none" stroke="#d2b06d" stroke-width="3.4"/>
  <path d="M16 16H48V48H16Z M32 9.4L54.6 32 32 54.6 9.4 32Z" fill="none" stroke="#1c2a4a" stroke-width="1.3"/>
  <circle cx="32" cy="32" r="10.5" fill="#1c2a4a" stroke="#d2b06d" stroke-width="1"/>
  <text x="32" y="37.6" text-anchor="middle" font-family="Sitka Heading, Palatino Linotype, Georgia, serif"
        font-size="16" font-weight="600" fill="#f3ead6">Q</text>
</svg>"""

FRIEZE = ("url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='40' height='14' viewBox='0 0 40 14'%3E"
          "%3Cg fill='none' stroke='%23a8833f' stroke-width='1'%3E%3Cpath d='M0 7h6l7-6 7 6-7 6-7-6M20 7h6l7-6 7 6-7 6-7-6'/%3E"
          "%3Ccircle cx='13' cy='7' r='1.6'/%3E%3Ccircle cx='33' cy='7' r='1.6'/%3E%3C/g%3E%3C/svg%3E\")")
LATTICE = ("url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='64' height='64' viewBox='0 0 64 64'%3E"
           "%3Cg fill='none' stroke='%23d8c193' stroke-opacity='.16' stroke-width='1'%3E%3Cpath d='M32 10l6.4 15.6L54 32l-15.6 "
           "6.4L32 54l-6.4-15.6L10 32l15.6-6.4z'/%3E%3Crect x='19' y='19' width='26' height='26'/%3E%3Cpath d='M0 0l10 10M64 "
           "0L54 10M0 64l10-10M64 64L54 54M32 0v10M32 54v10M0 32h10M54 32h10'/%3E%3C/g%3E%3C/svg%3E\")")

CSS = """
:root {
  --display: 'Sitka Heading', 'Sitka Display', 'Palatino Linotype', 'Book Antiqua', Georgia, serif;
  --text: 'Sitka Text', 'Palatino Linotype', Georgia, serif;
  --ui: 'Segoe UI', system-ui, sans-serif;
  --ink: #1c2a4a; --ink-deep: #121a30; --body: #1c2233; --muted: #6e6a62;
  --gold: #a8833f; --gold-soft: #d8c193; --clay: #9c4a2c;
  --paper: #fffcf6; --paper-2: #f1e9da; --rule: #e7dece;
}
@page { size: A4; margin: __MARGIN__;
  @bottom-left { content: "Qallaline  ·  __FOOTER__"; font: 8pt var(--ui); color: #8a8172; letter-spacing: .04em; }
  @bottom-right { content: counter(page); font: 600 8.5pt var(--display); color: var(--gold); }
}
@page cover { margin: 0; @bottom-left { content: none; } @bottom-right { content: none; } }
html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { font-family: var(--text); font-size: __SIZE__; line-height: __LH__; color: var(--body); margin: 0; hyphens: auto; }

/* Page de garde : aplat indigo, treillis girih, monogramme d'or */
.cover { page: cover; height: 297mm; box-sizing: border-box; background: var(--ink-deep) __LATTICE__;
  color: #f3ead6; display: flex; flex-direction: column; align-items: center; text-align: center; padding: 52mm 24mm 22mm; }
.cover .mark { width: 34mm; height: 34mm; }
.cover .brand { font-family: var(--display); font-size: 25pt; font-weight: 600; letter-spacing: .38em; margin: 9mm 0 0 .38em; }
.cover .tag { font-family: var(--display); font-style: italic; color: var(--gold-soft); font-size: 12pt; margin-top: 2mm; }
.cover .rule { width: 70mm; height: 14px; background: __FRIEZE__ repeat-x center; margin: 14mm auto 12mm; }
.cover .kicker { font-family: var(--ui); font-size: 8.5pt; letter-spacing: .28em; text-transform: uppercase; color: var(--gold-soft); }
.cover h1 { font-family: var(--display); font-weight: 600; font-size: 25pt; line-height: 1.2; color: #fbf6ea; margin: 4mm 0 0; border: 0; }
.cover .sub { font-size: 11.5pt; color: #d9d0bd; margin-top: 5mm; max-width: 135mm; }
.cover .foot { margin-top: auto; font-family: var(--ui); font-size: 9pt; color: #cfc4ad; line-height: 1.8; }
.cover .foot b { color: #f3ead6; font-weight: 600; }

/* Titres */
h1, h2, h3 { font-family: var(--display); color: var(--ink); font-weight: 600; break-after: avoid; }
h1 { font-size: 21pt; margin: 0 0 4mm; }
h2 { font-size: 15pt; margin: 9mm 0 3mm; padding-bottom: 7px; background: __FRIEZE__ repeat-x left bottom / 30px 10px; }
h2.chapter { break-before: page; margin-top: 0; }
h3 { font-size: 11.5pt; color: var(--clay); margin: 6mm 0 2mm; }
p { margin: 0 0 2.6mm; }
strong { color: var(--ink-deep); font-weight: 600; }
a { color: var(--ink); text-decoration: none; border-bottom: 1px solid var(--gold-soft); }
ul, ol { margin: 0 0 3mm; padding-left: 6mm; }
li { margin-bottom: 1.2mm; }
li::marker { color: var(--gold); }
hr { border: 0; height: 14px; background: __FRIEZE__ repeat-x center; opacity: .7; margin: 7mm 25%; }
blockquote { margin: 3mm 0; padding: 2.5mm 4mm; background: var(--paper-2); border-left: 2px solid var(--gold); font-style: italic; color: #4a4f60; }

/* Tableaux */
table { width: 100%; border-collapse: collapse; margin: 3mm 0 5mm; font-family: var(--ui); font-size: __TABLE__; line-height: 1.4; }
thead th { background: var(--ink); color: #f6efe0; font-weight: 600; text-align: left; padding: 2mm 2.4mm; border: 0; }
td { padding: 1.7mm 2.4mm; border-bottom: 1px solid var(--rule); vertical-align: top; }
tbody tr:nth-child(even) td { background: #faf5ec; }
tr, table.whole { break-inside: avoid; }
td strong { color: var(--ink); }

/* Code */
code { font-family: Consolas, 'Cascadia Mono', monospace; font-size: .86em; background: var(--paper-2); color: #3b2f22; padding: .1em .35em; border-radius: 2px; }
pre { background: #fbf7ef; border: 1px solid var(--rule); border-left: 3px solid var(--gold); padding: 3mm 4mm; font-size: 7.6pt; line-height: 1.32; break-inside: avoid; white-space: pre; overflow: hidden; }
pre code { background: none; padding: 0; font-size: inherit; color: var(--body); }

/* Sommaire */
.toc ol { list-style: none; padding: 0; counter-reset: none; }
.toc li { font-family: var(--display); font-size: 12pt; padding: 2mm 0; border-bottom: 1px dotted var(--gold-soft); }

/* Fiches de décision */
.adr { break-before: page; }
.adr-head { border-bottom: 1px solid var(--gold-soft); padding-bottom: 3mm; margin-bottom: 4mm; }
.adr-num { font-family: var(--ui); font-size: 8pt; letter-spacing: .26em; text-transform: uppercase; color: var(--gold); }
.adr-head h1 { font-size: 17pt; line-height: 1.22; margin: 1.5mm 0 3mm; }
.chips { display: flex; flex-wrap: wrap; gap: 2mm; font-family: var(--ui); font-size: 8pt; }
.chip { background: var(--paper-2); color: var(--ink); padding: 1mm 2.6mm; border-radius: 10px; }
.chip.ok { background: #e6eedf; color: #3e6a2e; }
.chip b { font-weight: 600; }
.adr h2 { font-size: 11.5pt; margin: 3.2mm 0 1.4mm; padding-bottom: 4px; background-size: 22px 7px; }
.adr p { margin-bottom: 1.6mm; } .adr li { margin-bottom: .6mm; } .adr table { margin: 1.5mm 0 2.5mm; } .adr td { padding: 1.1mm 2mm; } .adr thead th { padding: 1.4mm 2mm; }
.adr-head h1 { font-size: 15pt; }
.adr .more { font-family: var(--ui); font-size: 7.8pt; color: var(--muted); margin-top: 4mm; }
"""


LIST_ITEM = re.compile(r"^\s*(?:[-*]|\d+\.)\s")


def md(text: str) -> str:
    # Une liste collée à la phrase qui l'annonce (sans ligne vide) doit rester une liste
    lines, out, fence = text.splitlines(), [], False
    for line in lines:
        if line.startswith("```"):
            fence = not fence
        if (not fence and LIST_ITEM.match(line) and out and out[-1].strip()
                and not LIST_ITEM.match(out[-1]) and not out[-1].startswith((" ", "|"))):
            out.append("")
        out.append(line)
    page = markdown.markdown("\n".join(out), extensions=["tables", "fenced_code", "sane_lists"])
    # Un petit tableau reste entier sur une page ; un grand peut se couper entre deux lignes
    return re.sub(r"<table>(?=(.*?)</table>)", lambda m: '<table class="whole">' if m[1].count("<tr>") <= 10 else m[0], page, flags=re.S)


def plain_links(text: str) -> str:
    """Un lien vers un autre fichier du dépôt ne mène nulle part dans un PDF : on garde le texte."""
    return re.sub(r"\[([^\]]+)\]\((?!https?:)[^)]+\)", r"\1", text)


def cover(kicker: str, title: str, sub: str = "") -> str:
    return (f'<section class="cover">{LOGO}<div class="brand">QALLALINE</div><div class="tag">Maison d\'artisanat tunisien</div>'
            f'<div class="rule"></div><div class="kicker">{html.escape(kicker)}</div><h1>{html.escape(title)}</h1>'
            + (f'<div class="sub">{html.escape(sub)}</div>' if sub else "")
            + f'<div class="foot"><b>{SCHOOL}</b><br>{DATE_FR}</div></section>')


def render(name: str, title: str, footer: str, body: str, size: str = "10.2pt", table: str = "8.5pt",
           margin: str = "22mm 20mm 20mm 20mm", lh: str = "1.55") -> Path:
    css = (CSS.replace("__MARGIN__", margin).replace("__LH__", lh).replace("__FOOTER__", footer).replace("__SIZE__", size).replace("__TABLE__", table)
           .replace("__FRIEZE__", FRIEZE).replace("__LATTICE__", LATTICE))
    page = f'<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><title>{html.escape(title)}</title><style>{css}</style></head><body>{body}</body></html>'
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as f:
        f.write(page)
        src = Path(f.name)
    pdf = OUT / name
    pdf.unlink(missing_ok=True)  # jamais d'ancien PDF repris par erreur
    try:
        for browser in filter(Path.exists, BROWSERS):
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
                subprocess.run([str(browser), "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={profile}",
                                "--no-pdf-header-footer", f"--print-to-pdf={pdf}", src.as_uri()],
                               check=True, capture_output=True, timeout=180)
            if pdf.exists():
                break
        else:
            raise RuntimeError(f"{name} : aucun navigateur n'a produit le PDF")
    finally:
        src.unlink(missing_ok=True)
    # Métadonnées du document
    reader, writer = PdfReader(pdf), PdfWriter()
    writer.append(reader)
    writer.add_metadata({"/Title": title, "/Subject": "Qallaline — plateforme data e-commerce"})
    with open(pdf, "wb") as out:
        writer.write(out)
    print(f"{pdf.relative_to(ROOT)} : {len(reader.pages)} pages")
    return pdf


def chapters(html_body: str, flow: tuple[str, ...] = ()) -> str:
    """Chaque grande partie commence sur une nouvelle page, sauf les courtes (flow), qui suivent la précédente."""
    return re.sub(r"<h2>(?!(?:%s))" % "|".join(map(re.escape, flow)) if flow else r"<h2>", '<h2 class="chapter">', html_body)


# ---------------------------------------------------------------- dossier technique
def dossier() -> None:
    text = plain_links((ROOT / "docs" / "dossier-technique.md").read_text(encoding="utf-8"))
    _, _, rest = text.partition("\n## Sommaire")
    toc, _, body = rest.partition("\n---\n")
    items = [re.sub(r"^\d+\.\s*", "", line.strip()) for line in toc.strip().splitlines() if re.match(r"\d+\.", line.strip())]
    annexes = [a.strip() for line in toc.strip().splitlines() if line.startswith("Annexe") for a in line.split("·")]
    toc_html = ('<section class="toc"><h2>Sommaire</h2><ol>'
                + "".join(f"<li>{i}. {html.escape(t)}</li>" for i, t in enumerate(items, 1))
                + "".join(f"<li>{html.escape(a)}</li>" for a in annexes) + "</ol></section>")
    render("dossier-technique.pdf", "Qallaline — Dossier technique", "Dossier technique",
           cover("Dossier technique", "Plateforme data e-commerce",
                 "Stockage SQL et NoSQL, Data Lake, microservices et API, traitement temps réel") + toc_html + chapters(md(body), flow=("2.", "3.", "4.", "5.", "7.", "8.", "9.", "10.", "11.", "12.", "13.", "Annexe B", "Annexe C")))


# ---------------------------------------------------------------- recueil des ADR
META = re.compile(r"^\*\*Statut\*\* : (?P<statut>[^·\n]+)·\s*\*\*Volets?\*\* : (?P<volet>[^·\n]+)·\s*\*\*Date\*\* : (?P<date>[^·\n]+)(?P<rest>.*)$", re.M)


def adr_page(path: Path) -> tuple[str, list[str]]:
    text = plain_links(path.read_text(encoding="utf-8"))
    first, _, body = text.partition("\n")
    num, _, title = first.lstrip("# ").partition(" — ")
    m = META.search(body)
    chips, more = [], ""
    if m:
        chips = [f'<span class="chip ok"><b>{html.escape(m["statut"].strip().capitalize())}</b></span>',
                 f'<span class="chip">Volet {html.escape(m["volet"].strip())}</span>',
                 f'<span class="chip">{html.escape(m["date"].strip())}</span>']
        for extra in m["rest"].split("·"):
            extra = extra.strip()
            if extra.startswith("**Remplace**"):
                chips.append(f'<span class="chip">Remplace {html.escape(extra.split(":", 1)[0].replace("**Remplace**", "").strip() or extra.replace("**Remplace**", "").strip())}</span>')
            elif extra.startswith("Version détaillée"):
                more = '<div class="more">Une version détaillée de cette fiche (mesures, incidents, historique) est dans le dépôt, dossier docs/adr/details.</div>'
        body = body.replace(m.group(0), "")
    n = num.replace("ADR-", "")
    head = (f'<div class="adr-head"><div class="adr-num">Fiche de décision n° {n}</div><h1>{html.escape(title)}</h1>'
            f'<div class="chips">{"".join(chips)}</div></div>')
    volet = m["volet"].strip() if m else ""
    return f'<section class="adr">{head}{md(body)}{more}</section>', [n, title, volet]


def adr() -> None:
    pages, rows = [], []
    for path in sorted((ROOT / "docs" / "adr").glob("ADR-*.md")):
        page, row = adr_page(path)
        pages.append(page)
        rows.append(row)
    index = ('<section><h2>Les décisions</h2><p>Chaque fiche tient sur une page : le contexte, les options étudiées, la '
             'décision et l\'arbitrage entre exactitude et disponibilité (CAP/BASE), puis les conséquences et le plan B.</p>'
             '<table><thead><tr><th>N°</th><th>Décision</th><th>Volet(s)</th></tr></thead><tbody>'
             + "".join(f"<tr><td>{n}</td><td>{html.escape(t)}</td><td>{html.escape(v)}</td></tr>" for n, t, v in rows)
             + "</tbody></table></section>")
    render("adr-recueil.pdf", "Qallaline — Fiches de décision (ADR)", "Fiches de décision",
           cover("Fiches de décision", "Architecture Decision Records", f"{len(rows)} décisions d'architecture, une page chacune")
           + index + "".join(pages), size="8.9pt", table="7.7pt", margin="14mm 15mm 15mm 15mm", lh="1.42")


# ---------------------------------------------------------------- guide (README) et rapports
def guide() -> None:
    text = plain_links((ROOT / "README.md").read_text(encoding="utf-8"))
    body = text.partition("\n")[2]
    render("guide-installation.pdf", "Qallaline — Guide d'installation et d'utilisation", "Guide d'installation",
           cover("Guide", "Installation et utilisation", "Prérequis, démarrage en une commande, comptes, démonstrations et tests")
           + chapters(md(body)).replace('<h2 class="chapter">', "<h2>", 1), size="10pt", table="8.2pt")


def section(name: str) -> str:
    """Un rapport Markdown de docs/ : son titre devient un titre de partie, ses sous-titres descendent d'un cran."""
    text = plain_links((ROOT / "docs" / name).read_text(encoding="utf-8"))
    return re.sub(r"(?m)^(#+) ", r"#\1 ", text).strip() + "\n"


def quality_section() -> str:
    report = json.loads((ROOT / "docs" / "quality-report.json").read_text(encoding="utf-8"))
    run = datetime.fromisoformat(report["run_at"]).astimezone()
    rows = [f"| `{d['dataset']}` | {len(d['failures_by_rule'])} | {d['total']} | {d['valid']} | {d['rejected']} | {d['pass_rate']} % |"
            for d in report["datasets"]]
    return "\n".join([f"## Qualité des données — {run:%d/%m/%Y %H:%M}", "",
                      "Règles appliquées à chaque passage, avant l'entrée en zone curated. Une ligne rejetée part en quarantaine avec son motif.", "",
                      "| Jeu de données | Règles | Lignes contrôlées | Valides | Rejetées | Réussite |", "|---|---|---|---|---|---|", *rows, ""])


def explain_section() -> str:
    """Les trois mesures avant / après de db/demo/explain_demo.sql, dans l'ordre du script."""
    times = re.findall(r"Execution Time: ([\d.]+) ms", (ROOT / "docs" / "explain-results.txt").read_text(encoding="utf-8", errors="replace"))
    if len(times) != 6:
        raise RuntimeError(f"explain-results.txt : 6 mesures attendues, {len(times)} trouvées")
    t = [float(x) for x in times]
    tests = [("Commandes en échec de paiement", "index `(status, created_at DESC)`", t[0], t[1]),
             ("Pièces vendues d'un produit", "index `(product_id) INCLUDE (quantity)`", t[2], t[3]),
             ("Chiffre d'affaires d'un mois", "élagage des partitions mensuelles", t[5], t[4])]
    ms = lambda x: f"{x:.1f}".replace(".", ",")  # noqa: E731
    return "\n".join(["## Performance des requêtes SQL (EXPLAIN ANALYZE)", "",
                      "Mesuré dans une transaction annulée. Les plans complets sont dans `docs/explain-results.txt`.", "",
                      "| Requête | Levier | Avant | Après | Gain |", "|---|---|---|---|---|",
                      *[f"| {q} | {how} | {ms(x)} ms | {ms(y)} ms | × {x / y:.0f} |" for q, how, x, y in tests], ""])


def rapports() -> None:
    parts = [section("load-test-report.md"), explain_section(), quality_section(), section("backup-restore-report.md"), section("data-catalog.md")]
    render("rapports.pdf", "Qallaline — Rapports de la plateforme", "Rapports",
           cover("Rapports", "Mesures et contrôles", "Charge, performance SQL, qualité des données, restauration et catalogue")
           + chapters(md("\n".join(parts)), flow=("Performance", "Qualité")), size="10pt", table="8pt")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for old in ("guide-installation-readme.pdf", "rapports-catalogue-restauration.pdf"):
        (OUT / old).unlink(missing_ok=True)
    dossier()
    adr()
    guide()
    rapports()
