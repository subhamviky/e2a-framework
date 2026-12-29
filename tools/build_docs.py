"""Builds the diagrams (PNG) and the PDF copies of the design documents of one repository from their sources.

    python tools/build_docs.py [repository folder] [--diagrams] [--pdfs] [--only TEXT] [--check]

docs/pdfs.json in that repository lists the PDFs and their Markdown. Without --diagrams or --pdfs both are built.
--check builds nothing: it fails when a PDF lacks text that its Markdown has. Needs pandoc, Graphviz, Java with
PLANTUML_JAR=<plantuml.jar>, poppler (pdftotext, for --check), and `pip install playwright beautifulsoup4`."""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

from bs4 import BeautifulSoup

CSS = """
@page { size: A4; margin: 17mm 16mm 18mm 16mm }
body { font: 10pt/1.5 'Liberation Sans', Arial, sans-serif; color: #1f2933; margin: 0 }
h1, h2, h3, h4, h5 { color: #0f5c66; line-height: 1.25; break-after: avoid; margin: 1.3em 0 .5em }
h1 { font-size: 20pt; margin-top: 0 } h2 { font-size: 14.5pt; border-bottom: 1px solid #b8d8d6; padding-bottom: 3px }
h3 { font-size: 11.5pt; color: #1f3864 } h4, h5 { font-size: 10.5pt; color: #1f3864 }
h1.part { break-before: page; border-bottom: 2px solid #0f7c8c; padding-bottom: 4px }
a { color: #0f7c8c; text-decoration: none } p, li { orphans: 3; widows: 3 } p { margin: .5em 0 } li { margin: .15em 0 }
code { font: 8.6pt 'Liberation Mono', monospace; background: #f1f5f8; padding: 0 2px; overflow-wrap: anywhere }
pre { background: #f6f8fa; border: 1px solid #dde4ea; border-radius: 4px; padding: 7px 9px; white-space: pre-wrap; overflow-wrap: anywhere }
pre code { background: none; padding: 0; font-size: 8pt; line-height: 1.4 }
table { border-collapse: collapse; width: 100%; margin: .8em 0; font-size: 8.6pt; line-height: 1.38 }
th { background: #dff0ee; color: #0f5c66; text-align: left } thead { display: table-header-group } tr { break-inside: avoid }
tr.long { break-inside: auto } th, td { border: 1px solid #cbd8df; padding: 4px 6px; vertical-align: top; overflow-wrap: break-word }
td code, th code { font-size: 7.6pt } table.wide { font-size: 7.4pt } table.wide code { font-size: 6.7pt }
blockquote { margin: .9em 0; padding: 6px 12px; border-left: 4px solid #1f3864; background: #eef5f7 }
figure, p.figure { margin: 1em 0; text-align: center; break-inside: avoid } img, svg { max-width: 100%; max-height: 225mm }
p.keep { break-after: avoid } p.figure { color: #44525f; font-size: 8.8pt } p.figure img { display: block; margin: 0 auto 5px }
td.short { white-space: nowrap } nav { margin-bottom: 1.5em } nav > ul { columns: 2; column-gap: 9mm } nav > ul > li { break-inside: auto }
nav ul { list-style: none; padding-left: 0; margin: 0 } nav ul ul { padding-left: 16px }
nav li { margin: 2px 0; font-size: 9.2pt } nav > ul > li { margin-top: 5px; font-weight: bold } nav li { break-inside: avoid-column } nav li li { font-weight: normal }
"""
FOOTER = ("<div style='font:7pt Liberation Sans,Arial;color:#66737f;width:100%;padding:0 16mm;display:flex;"
          "justify-content:space-between'><span>{}</span><span><span class='pageNumber'></span> / <span class='totalPages'></span></span></div>")


def run(*command, **options):
    return subprocess.run([str(c) for c in command], check=True, capture_output=True, text=True, **options).stdout


def diagrams(repo, only):
    for source in sorted((repo / 'docs').rglob('diagrams/*')):
        if only not in str(source) or source.suffix not in ('.dot', '.puml'):
            continue
        target = source.parent.parent / 'images' / (source.stem + '.png')
        if source.suffix == '.dot':
            run('dot', '-Tpng', '-Gdpi=220', source, '-o', target)
        else:
            run('java', '-Djava.awt.headless=true', '-DPLANTUML_LIMIT_SIZE=16384', '-jar', os.environ['PLANTUML_JAR'],
                '-failfast2', '-nometadata', '-tpng', '-o', target.parent, source)
        print('diagram', target.relative_to(repo))


def html_of(repo, conf, entry):
    """One HTML page of all sources of a PDF. Links between them stay inside; other relative links go to GitHub."""
    page = BeautifulSoup('<main></main>', 'html.parser')
    sources = entry['sources']
    single = len(sources) == 1
    prefix = {source: '' if single else f's{number}--' for number, source in enumerate(sources)}
    for source in sources:
        text = (repo / source).read_text(encoding='utf-8')
        part = BeautifulSoup(run('pandoc', '-f', 'gfm', '-t', 'html5', '--no-highlight', '--wrap=none', input=text), 'html.parser')
        for tag in part.find_all(id=True):
            tag['id'] = prefix[source] + tag['id']
        folder = (repo / source).parent
        for tag in part.find_all(['a', 'img']):
            key = 'href' if tag.name == 'a' else 'src'
            path, _, anchor = tag.get(key, '').partition('#')
            if re.match(r'\w+:', path) or not (path or anchor):
                continue
            if not path:
                tag[key] = f'#{prefix[source]}{anchor}'
                continue
            full = Path(os.path.normpath(folder / unquote(path)))
            name = full.relative_to(repo).as_posix() if full.is_relative_to(repo) else ''
            if tag.name == 'img':
                tag[key] = full.as_uri()
            elif name in prefix and not single:
                tag[key] = f"#{prefix[name] + anchor if anchor else 'source-' + prefix[name]}"
            else:
                kind = 'tree' if full.is_dir() else 'blob'
                tag[key] = f"https://github.com/{conf['repository']}/{kind}/main/{name}" + (f'#{anchor}' if anchor else '')
        if not single:
            for level in (4, 3, 2, 1):
                for tag in part.find_all(f'h{level}'):
                    tag.name = f'h{level + 1}'
            part.insert(0, page.new_tag('div', id='source-' + prefix[source]))
        page.main.extend(list(part.contents))
    for image in page.find_all('img'):
        parent = image.parent
        if parent.name == 'p' and len(parent.get_text(strip=True)) == 0:
            parent['class'] = 'figure'
            caption = parent.find_next_sibling()
            if image.get('alt') and not (caption and caption.name == 'p' and image['alt'][:25] in caption.get_text()):
                parent.append(image['alt'])
            elif caption and caption.name == 'p' and caption.get_text().startswith('Figure'):
                parent['class'] = 'figure keep'
    for table in page.find_all('table'):
        rows = table.find_all('tr')
        before = table.find_previous_sibling()
        if before and before.name == 'p' and len(before.get_text()) < 160:
            before['class'] = 'keep'
        if table.thead and not table.thead.get_text(strip=True):
            table.thead.decompose()
        if rows and len(rows[0].find_all(['td', 'th'])) > 6:
            table['class'] = 'wide'
        for column in table.find_all('col'):
            column.attrs.pop('style', None)
        for row in rows:
            first = row.find('td')
            if first and len(first.get_text(strip=True)) <= 16:
                first['class'] = 'short'
            if len(row.get_text()) > 1800:
                row['class'] = 'long'
    title = entry.get('title') or page.h1.get_text(' ', strip=True)
    if entry.get('title'):
        page.main.insert(0, BeautifulSoup(f"<h1>{title}</h1><p>{conf['author']} · built from <code>"
                                          f"{Path(sources[0]).parent.as_posix()}</code> of {conf['repository']}</p>", 'html.parser'))
    heads = [h for h in page.main.find_all(['h2', 'h3'] if single else ['h2']) if h.get('id')]
    if len(heads) > 12:
        items, inner = [], []
        for head in heads:
            link = f"<a href='#{head['id']}'>{head.get_text(' ', strip=True).replace('<', '&lt;')}</a>"
            if head.name == 'h2':
                items.append([link, []])
            elif items:
                items[-1][1].append(link)
        lines = ''.join(f"<li>{a}{'<ul>' + ''.join(f'<li>{b}</li>' for b in bs) + '</ul>' if bs else ''}</li>" for a, bs in items)
        nav = BeautifulSoup(f'<nav><h2>Contents</h2><ul>{lines}</ul></nav>', 'html.parser')
        first = page.main.find('h2')
        first.insert_before(nav)
    return title, (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
                   f"<meta name='author' content='{conf['author']}'><style>{CSS}</style></head><body>{page}</body></html>")


def pdfs(repo, conf, only):
    from playwright.sync_api import sync_playwright
    mermaid = os.environ.get('MERMAID_JS')
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for entry in conf['pdfs']:
            if only not in entry['pdf']:
                continue
            title, html = html_of(repo, conf, entry)
            draft = repo / 'docs' / '.build.html'
            draft.write_text(html, encoding='utf-8')
            try:
                page = browser.new_page()
                page.goto(draft.as_uri())
                if page.query_selector('pre.mermaid'):
                    if not mermaid:
                        raise SystemExit(f"{entry['pdf']}: set MERMAID_JS=<mermaid.min.js> for its diagrams")
                    page.add_script_tag(path=mermaid)
                    page.evaluate("""async () => { for (const pre of document.querySelectorAll('pre.mermaid')) {
                        const div = document.createElement('div'); div.className = 'mermaid'; div.textContent = pre.textContent; pre.replaceWith(div) }
                        mermaid.initialize({startOnLoad: false, theme: 'neutral'}); await mermaid.run() }""")
                broken = page.evaluate("""() => [...document.images].filter(i => !i.naturalWidth).map(i => i.src)
                    .concat([...document.querySelectorAll('a[href^="#"]')].filter(a => !document.getElementById(decodeURIComponent(a.hash.slice(1)))).map(a => a.hash))""")
                if broken:
                    print('  broken in', entry['pdf'], broken)
                page.pdf(path=str(repo / entry['pdf']), prefer_css_page_size=True, print_background=True, outline=True, tagged=True,
                         display_header_footer=True, header_template='<span></span>', footer_template=FOOTER.format(title))
                page.close()
            finally:
                draft.unlink()
            print('pdf', entry['pdf'], run('pdfinfo', repo / entry['pdf']).split('Pages:')[1].split()[0], 'pages')
        browser.close()


def check(repo, conf, only):
    """Every word sequence of the Markdown's paragraphs, tables and headings is in the PDF."""
    bad = 0
    squash = lambda text: re.sub(r'[\W_]+', '', text)
    for entry in conf['pdfs']:
        if only not in entry['pdf']:
            continue
        have = squash(re.sub(r'\n[^\n]*\d+ / \d+\n\s*\f', '', run('pdftotext', '-raw', repo / entry['pdf'], '-')))
        page = BeautifulSoup(html_of(repo, conf, entry)[1], 'html.parser')
        missing = [t for t in (b.get_text() for b in page.find_all(['p', 'h1', 'h2', 'h3', 'h4', 'td', 'li'])
                               if not b.find(['p', 'ul', 'ol', 'table', 'pre'])) if squash(t)[:60] not in have]
        print(f"{'ok ' if not missing else 'OLD'} {entry['pdf']}", *(f'\n      missing: {t[:110]!r}' for t in missing[:4]))
        bad += bool(missing)
    return bad


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('repo', nargs='?', default='.')
    for flag in ('diagrams', 'pdfs', 'check'):
        parser.add_argument(f'--{flag}', action='store_true')
    parser.add_argument('--only', default='')
    args = parser.parse_args()
    repo = Path(args.repo).resolve()
    conf = json.loads((repo / 'docs' / 'pdfs.json').read_text(encoding='utf-8'))
    if args.check:
        sys.exit(1 if check(repo, conf, args.only) else 0)
    if args.diagrams or not args.pdfs:
        diagrams(repo, args.only)
    if args.pdfs or not args.diagrams:
        pdfs(repo, conf, args.only)


if __name__ == '__main__':
    main()
