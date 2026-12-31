"""Self-contained, printable group review. No external resources, scripts or project paths."""
from html import escape

from .groups import ranges

STYLE = """
:root{color-scheme:light;--ink:#1F2937;--line:#E5E7EB;--active:#2563EB;--muted:rgb(31 41 55 / 74%)}
*{box-sizing:border-box}
body{margin:0 auto;padding:32px clamp(16px,5vw,52px);max-width:950px;color:var(--ink);background:white;
  font:15px/1.48 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
header,footer,.metric,.summary{display:flex;align-items:center;justify-content:space-between;gap:12px}
header{margin-bottom:26px;font-size:13px;color:var(--muted)}
header strong{font-size:19px;letter-spacing:-.6px;color:var(--ink)}
h1,h2,p,figure,dd,dl{margin:0}
h1{font-size:clamp(23px,3.8vw,33px);font-weight:620;letter-spacing:-.04em;line-height:1.13}
h2{font-size:16px;letter-spacing:-.24px;margin:17px 0 7px;font-weight:625}
p{margin-top:7px;overflow-wrap:anywhere}
section,footer{margin-top:22px;border-top:1px solid var(--line);padding-top:2px}
.metric{justify-content:flex-start;gap:18px;margin:17px 0}
dt,figcaption,.note,footer,small{font-size:12px;line-height:1.5;color:var(--muted)}
dd,.num,td{font:14px/1.35 ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums}
dd{font-size:24px;font-weight:550;letter-spacing:-.035em;margin-top:3px}
.metric span{font-size:21px;color:var(--muted)}
.summary{align-items:center;gap:28px}
.summary>div{flex:1}
figure{width:37%;align-self:center;text-align:center}
svg{display:block;width:100%;margin:auto}
.boundary{stroke:currentColor;fill:none;stroke-width:1.25}
circle.mark{fill:var(--active);stroke:white;stroke-width:1.2}
text{font:600 11px ui-monospace,Consolas,monospace;fill:var(--active)}
.table{overflow:auto}
table{width:100%;border-collapse:collapse;white-space:nowrap}
tr{break-inside:avoid}
th,td{text-align:left;padding:8px 8px 8px 1px;border-bottom:1px solid var(--line)}
th{font:500 12px/1.4 "Segoe UI",sans-serif;color:var(--muted)}
td:last-child,th:last-child{text-align:right}
td svg{height:41px;width:62px;margin:0}
td:first-child{width:29px}
th:nth-child(2){width:86px}
.gap{stroke:currentColor;stroke-width:1.6;fill:none;stroke-dasharray:3 2}
.split{stroke:var(--active);stroke-width:1.6;fill:none;stroke-linejoin:round}
ul{padding-left:17px;margin:6px 0}
li+li{margin-top:4px}
footer{display:block;padding-top:12px}
code{font:11px/1.5 ui-monospace,Consolas,monospace;overflow-wrap:anywhere}
@media(max-width:680px){
  .summary{display:block}figure{width:100%;max-width:315px;margin:15px auto 0}
  header{flex-wrap:wrap;margin-bottom:16px}td{font-size:13px}dd{font-size:21px}
}
@page{size:A4;margin:13mm}
@media print{
  body{padding:0;font-size:13px}header{margin-bottom:15px}h1{font-size:24px}h2{margin-top:12px}
  .summary{display:flex}figure{width:34%}.metric{margin:10px 0}section,footer{margin-top:14px}
  th,td{padding:4px 5px 4px 0}td svg{height:35px}td{font-size:12px}
  .table{overflow:visible}.summary,footer,li{break-inside:avoid}h2{break-after:avoid}
}
"""


def decimal(value, digits=3):
    return f"{value:.{digits}f}".replace(".", ",").replace("-", "−")


def count(n):
    return f"{n:,}".replace(",", " ")


def projection(points, width, height, margin):
    xs, ys = zip(*points)
    cx, cy = (max(xs) + min(xs))/2, (max(ys) + min(ys))/2
    scale = min((width - 2*margin)/max(1e-12, max(xs) - min(xs)),
                (height - 2*margin)/max(1e-12, max(ys) - min(ys)))

    def xy(p):
        return width/2 + (p[0] - cx)*scale, height/2 - (p[1] - cy)*scale
    return xy


def path(points, xy):
    return " ".join(f"{x:.2f},{y:.2f}" for x, y in map(xy, points))


def diagram(patch):
    pts = patch["points"]
    xy = projection(pts, 50, 50, 4)
    outline = path(pts[:4], xy)
    spokes = "".join(f'M{path([v, pts[4]], xy)}' for v in pts[:4])
    return (f'<svg viewBox="0 0 114 50" role="img" aria-label="Пропуск и четыре треугольника">'
            f'<polygon class="gap" points="{outline}"/>'
            f'<g transform="translate(64 0)" class="split"><polygon points="{outline}"/>'
            f'<path d="{spokes}"/></g></svg>')


def plan(lines, patches):
    if not lines:
        return ""
    points = [p for line in lines for p in line]
    xy = projection(points, 285, 200, 21)
    shapes = [f'<polyline points="{path(line, xy)}" class="boundary"/>' for line in lines]
    for i, patch in enumerate(patches, 1):
        x, y = xy(patch["points"][4])
        shapes.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="4.3" class="mark"/>')
        if len(patches) <= 8:
            label_y = y + (16 if y > 100 else -9)
            shapes.append(f'<text x="{x:.2f}" y="{label_y:.2f}" text-anchor="middle">{i}</text>')
    return ('<figure><svg viewBox="0 0 285 200" role="img" aria-label="Расположение участков">'
            + "".join(shapes) + '</svg><figcaption>План XY · центры участков</figcaption></figure>')

def group_html(card, lines, summary, title, *, digest="", saved=False):
    """Only numeric fields and escaped text are inserted into the local document."""
    rows = []
    for i, patch in enumerate(card["patches"], 1):
        parent = patch.get("parent", "—")
        rows.append(f'<tr><td>{i}</td><td>{diagram(patch)}</td><td>{parent}</td>'
                    f'<td>{ranges(patch["ids"])}</td><td>{patch["center"]}</td>'
                    f'<td>{decimal(patch["area_m2"], 6)}</td></tr>')
    evidence = card.get("evidence") or [
        "Ранняя версия не сверена. Соответствие прежним КЭ требует проверки инженером."]
    reasons = "".join("<li>" + escape(s) + "</li>" for s in evidence)
    caption = " · " + escape(card["caption"]) if card["caption"] else ""
    status = ("Отдельный список КЭ сохранён и сверен с активным составом." if saved
              else "Показан предлагаемый состав. Решение принимает инженер.")
    check = f'<p>SHA-256 источника · <code>{escape(digest)}</code></p>' if digest else ""
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Узел · Группа № {card['key']}</title><style>{STYLE}</style></head>
<body>
<header><strong>Узел</strong><span>SCAD++ · Локальная сверка состава группы</span></header>
<h1>Группа № {card['key']}{caption}</h1>
<p class="num">Z = {decimal(card['z_m'])} м · Жёсткость № {card['rigidity']}</p>
<div class="summary"><div>
<h2>Какие элементы включить</h2>
<p>Если в группу входит всё перекрытие с этой жёсткостью, добавьте <b>КЭ {ranges(card['add'])}</b>.</p>
<dl class="metric"><div><dt>В группе сейчас</dt><dd>{count(card['before'])} КЭ</dd></div>
<span aria-hidden="true">→</span>
<div><dt>В полном списке</dt><dd>{count(card['after'])} КЭ</dd></div></dl>
<p>В исходном списке {count(card['raw'])} записей. Из них неактивны КЭ {ranges(card['retired'])}.</p>
<p class="note">{status} Проект SCAD++ не изменён.</p>
</div>{plan(lines, card['patches'])}</div>
<section><h2>Разбиение пластин</h2>
<div class="table"><table><thead><tr><th>№</th><th>До / после</th><th>Старый КЭ</th>
<th>Новые КЭ</th><th>Узел в центре</th><th>Площадь, м²</th></tr></thead><tbody>
{''.join(rows)}</tbody></table></div>
<p>Всего {len(card['add'])} треугольных КЭ. Суммарная площадь по текущей сетке — {decimal(card['area_m2'], 6)} м².</p>
<p class="note">Пунктир обозначает пропуск в группе на текущей сетке. Рисунки участков приведены в разном масштабе.</p></section>
<section><h2>Основания для решения</h2><ul>{reasons}</ul>
<p>Если группа служит специальной выборкой, проверьте её назначение перед включением КЭ.</p></section>
<footer>{escape(title)} · {count(summary["nodes"])} узлов · {count(summary["elements"])} активных КЭ
<p>Проверен состав группы. Расчёт, динамика, знаки и равнодействующие нагрузок не проверялись.
Отчёт содержит данные проекта. Храните его локально.</p>{check}</footer>
</body></html>"""
