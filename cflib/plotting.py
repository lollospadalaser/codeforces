"""Plotting: matplotlib PNG (when available) + a dependency-free HTML/SVG report."""
import datetime as _dt
import html as _html
import math
import os


def _to_ts(d):
    if isinstance(d, (int, float)):
        return float(d)
    if isinstance(d, _dt.datetime):
        return d.timestamp()
    return _dt.datetime.fromisoformat(str(d)).timestamp()


def series_png(series, out_path, title, ylabel, xlabel='date'):
    """series: list of dicts {date, value, label?}. Returns True on success."""
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.dates as mdates
        import matplotlib.pyplot as plt
    except Exception:
        return False
    fig, ax = plt.subplots(figsize=(10, 4.5), dpi=140)
    xs = [_dt.datetime.fromtimestamp(_to_ts(s['date'])) for s in series]
    ys = [s['value'] for s in series]
    ax.plot(xs, ys, marker='o', linewidth=1.6, color='#3b6fd4')
    for x, y, s in zip(xs, ys, series):
        if s.get('label'):
            ax.annotate(s['label'], (x, y), textcoords='offset points', xytext=(0, 7),
                        ha='center', fontsize=6.5, color='#555')
    ax.set_title(title, fontsize=11)
    ax.set_ylabel(ylabel)
    ax.set_xlabel(xlabel)
    ax.grid(alpha=0.35, linewidth=0.6)
    ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y-%m-%d'))
    fig.autofmt_xdate(rotation=30)
    base = min(ys)
    ax.set_ylim(base - (max(ys) - base) * 0.08 - 5, max(ys) + (max(ys) - base) * 0.12 + 8)
    fig.tight_layout()
    fig.savefig(out_path)
    plt.close(fig)
    return True


def _svg_chart(series, title, ylabel, width=980, height=300):
    left, right, top, bottom = 58, 18, 34, 52
    plot_w = width - left - right
    plot_h = height - top - bottom
    xs = [_to_ts(s['date']) for s in series]
    ys = [s['value'] for s in series]
    x0, x1 = min(xs), max(xs)
    if x1 == x0:
        x1 = x0 + 86400
    y0 = min(ys)
    y1 = max(ys)
    pad = max(6, (y1 - y0) * 0.12)
    y0 -= pad
    y1 += pad

    def px(t):
        return left + (t - x0) / (x1 - x0) * plot_w

    def py(v):
        return top + plot_h - (v - y0) / (y1 - y0) * plot_h

    parts = [f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" font-family="system-ui,sans-serif" font-size="11">']
    parts.append(f'<text x="{left}" y="18" font-size="13" font-weight="600">{_html.escape(title)}</text>')
    parts.append(f'<text x="10" y="{top + plot_h / 2}" transform="rotate(-90 12 {top + plot_h / 2})" text-anchor="middle" fill="#666">{_html.escape(ylabel)}</text>')
    # gridlines + y ticks
    steps = 5
    for i in range(steps + 1):
        v = y0 + (y1 - y0) * i / steps
        y = py(v)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="currentColor" opacity="0.12"/>')
        parts.append(f'<text x="{left - 6}" y="{y + 3.5:.1f}" text-anchor="end" fill="#666">{v:.0f}</text>')
    # x ticks (up to 6)
    for i in range(7):
        t = x0 + (x1 - x0) * i / 6
        x = px(t)
        d = _dt.datetime.fromtimestamp(t).strftime('%Y-%m-%d')
        parts.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top + plot_h}" stroke="currentColor" opacity="0.08"/>')
        parts.append(f'<text x="{x:.1f}" y="{height - bottom + 30}" text-anchor="middle" fill="#666" transform="rotate(-20 {x:.1f} {height - bottom + 30})">{d}</text>')
    # line + points
    pts = ' '.join(f'{px(t):.1f},{py(v):.1f}' for t, v in zip(xs, ys))
    parts.append(f'<polyline points="{pts}" fill="none" stroke="#3b6fd4" stroke-width="1.8"/>')
    for t, v, s in zip(xs, ys, series):
        lab = s.get('label', '')
        tip = f"{_dt.datetime.fromtimestamp(t):%Y-%m-%d}  {s['value']:.4g}" + (f"  ({_html.escape(str(lab))})" if lab else '')
        parts.append(f'<circle cx="{px(t):.1f}" cy="{py(v):.1f}" r="3.4" fill="#3b6fd4"><title>{tip}</title></circle>')
        if lab:
            parts.append(f'<text x="{px(t):.1f}" y="{py(v) - 8:.1f}" text-anchor="middle" font-size="9" fill="#555">{_html.escape(str(lab))}</text>')
    parts.append('</svg>')
    return '\n'.join(parts)


def report_html(sections, out_path, title):
    """sections: list of (subtitle, series). Renders a standalone HTML page."""
    body = [f'<h1>{_html.escape(title)}</h1>']
    for subtitle, series in sections:
        body.append(f'<h2>{_html.escape(subtitle)}</h2>')
        if series:
            body.append(_svg_chart(series, subtitle, ''))
        else:
            body.append('<p><em>no data</em></p>')
    doc = ('<!doctype html><meta charset="utf-8"><title>' + _html.escape(title) + '</title>'
           '<style>body{font-family:system-ui,sans-serif;max-width:1050px;margin:24px auto;padding:0 16px;color:#222}'
           'h1{font-size:20px}h2{font-size:14px;margin:20px 0 6px;color:#444}'
           'svg{width:100%;height:auto;color:#222}'
           'table{border-collapse:collapse;font-size:12px;margin-top:8px}td,th{border:1px solid #ccc;padding:3px 7px;text-align:left}'
           '</style><body>' + '\n'.join(body) + '</body>')
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, 'w') as fh:
        fh.write(doc)
    return out_path
