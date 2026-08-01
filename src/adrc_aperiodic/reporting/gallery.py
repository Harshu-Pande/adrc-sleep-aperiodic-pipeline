"""One HTML 'contact sheet' of every night, so you can scan the whole cohort at a
glance instead of opening dozens of QC reports one by one.

Each card shows that night's overview figure plus its headline numbers (exponent per
stage, % rejected, alignment status), is colour-flagged if the recording looks off,
and links to the full QC report and the other per-night figures.
"""
from __future__ import annotations

import html
from pathlib import Path
from typing import Any, List, Optional

import pandas as pd


def _num(x: Any) -> Optional[float]:
    try:
        if x is None or x == "" or pd.isna(x):
            return None
        return float(x)
    except Exception:
        return None


def _href(output_dir: Path, subdir: str, name: str) -> Optional[str]:
    if (output_dir / subdir / name).exists():
        return f"{subdir}/{name}" if subdir else name
    return None


def build_gallery(output_dir: str | Path, master_df: pd.DataFrame,
                  filename: str = "gallery.html", images_subdir: str = "per_recording") -> str:
    output_dir = Path(output_dir)
    sub = images_subdir
    df = master_df.copy() if master_df is not None else pd.DataFrame()
    if "status" in df.columns:
        df = df[df["status"].astype(str) != "error"]
    for c in ["participant", "night"]:
        if c not in df.columns:
            df[c] = ""
    df = df.sort_values(["participant", "night"], kind="stable")

    stage_cols = [c for c in ["W_exponent", "N1_exponent", "N2_exponent",
                              "N3_exponent", "R_exponent"] if c in df.columns]
    n2 = pd.to_numeric(df.get("N2_exponent"), errors="coerce").dropna() if "N2_exponent" in df else pd.Series(dtype=float)
    rej = pd.to_numeric(df.get("pct_epochs_rejected"), errors="coerce").dropna()
    summary = f"{len(df)} night(s)"
    if len(n2):
        summary += (f" &middot; mean N2 exponent {n2.mean():.2f} "
                    f"(range {n2.min():.2f}&ndash;{n2.max():.2f})")
    if len(rej):
        summary += f" &middot; median {rej.median():.0f}% of epochs rejected"

    cards: List[str] = []
    for _, row in df.iterrows():
        sid = str(row.get("subject_id", ""))
        overview = _href(output_dir, sub, f"night_overview_{sid}.png")
        spectra = _href(output_dir, sub, f"stage_spectra_{sid}.png")
        qcfig = _href(output_dir, sub, f"epoch_qc_{sid}.png")
        dose = _href(output_dir, sub, f"dose_{sid}.png")
        qc = _href(output_dir, sub, f"qc_report_{sid}.html")

        pr = _num(row.get("pct_epochs_rejected"))
        aligned = row.get("hypnogram_alignment_ok")
        aligned_bad = (aligned is False) or (str(aligned).lower() == "false")
        flag, note = "#2a9d8f", "looks clean"
        if aligned_bad:
            flag, note = "#e63946", "scoring alignment failed"
        elif pr is not None and pr >= 50:
            flag, note = "#e63946", "check this one"
        elif pr is not None and pr >= 25:
            flag, note = "#e9a23b", "some rejection"

        img = (f"<a href='{html.escape(overview)}' target='_blank'>"
               f"<img loading='lazy' src='{html.escape(overview)}'></a>") if overview else \
              "<div class='noimg'>no overview figure</div>"
        badges = " ".join(filter(None, [
            *[f"<b>{c.split('_')[0]} {float(row[c]):.2f}</b>"
              for c in stage_cols if _num(row.get(c)) is not None],
            f"{pr:.0f}% rej" if pr is not None else "",
        ]))
        links = " &middot; ".join(filter(None, [
            f"<a href='{html.escape(qc)}' target='_blank'>QC report</a>" if qc else "",
            f"<a href='{html.escape(spectra)}' target='_blank'>spectra</a>" if spectra else "",
            f"<a href='{html.escape(qcfig)}' target='_blank'>epoch QC</a>" if qcfig else "",
            f"<a href='{html.escape(dose)}' target='_blank'>dose</a>" if dose else "",
        ]))
        label = " · ".join(filter(None, [str(row.get("participant", "")),
                                         (f"night {row.get('night')}" if row.get("night") else "")])) or sid
        cards.append(
            f"<div class='card' style='border-top:5px solid {flag}' data-flag='{note}'>"
            f"<div class='hd'><span class='ttl'>{html.escape(label)}</span>"
            f"<span class='tag' style='background:{flag}'>{note}</span></div>"
            f"{img}<div class='badges'>{badges}</div><div class='links'>{links}</div></div>")

    doc = f"""<!DOCTYPE html><html><head><meta charset='utf-8'>
<title>Diagnostics gallery</title>
<style>
body{{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;margin:1.5rem;color:#22333b;background:#fafbfc}}
h1{{font-size:1.5rem;margin:0 0 4px}}
.sub{{color:#5a6b7b;margin-bottom:14px}}
.controls{{margin:10px 0 18px}}
.controls button{{border:1px solid #cdd6df;background:#fff;border-radius:20px;padding:6px 14px;margin-right:6px;cursor:pointer;font-size:.85rem}}
.controls button.active{{background:#22333b;color:#fff;border-color:#22333b}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(480px,1fr));gap:16px}}
.card{{background:#fff;border:1px solid #e6e9ee;border-radius:10px;padding:10px 12px;box-shadow:0 1px 3px rgba(0,0,0,.05)}}
.card img{{width:100%;border-radius:6px;cursor:zoom-in}}
.noimg{{padding:40px;text-align:center;color:#aab;background:#f3f5f7;border-radius:6px}}
.hd{{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}}
.ttl{{font-weight:700}}
.tag{{color:#fff;font-size:.7rem;padding:2px 8px;border-radius:10px}}
.badges{{margin-top:8px;font-size:.85rem;color:#33475b}} .badges b{{color:#12263a;margin-right:8px}}
.links{{margin-top:4px;font-size:.8rem}} .links a{{color:#2a6f97;text-decoration:none}}
@media print {{ .controls{{display:none}} .card{{page-break-inside:avoid}} body{{background:#fff}} }}
</style></head><body>
<h1>Diagnostics gallery</h1>
<div class='sub'>{summary} &middot; <a href='cohort_report.html'>&larr; back to the cohort report</a></div>
<div class='controls'>
  <button class='active' onclick="filt(this,'all')">All</button>
  <button onclick="filt(this,'check this one')">&#9888; Needs a look</button>
  <button onclick="filt(this,'scoring alignment failed')">&#9888; Alignment failed</button>
  <button onclick="filt(this,'some rejection')">Some rejection</button>
  <button onclick="filt(this,'looks clean')">Clean</button>
</div>
<div class='grid' id='grid'>{''.join(cards)}</div>
<script>
function filt(btn, key){{
  document.querySelectorAll('.controls button').forEach(b=>b.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('.card').forEach(c=>{{
    c.style.display = (key==='all' || c.dataset.flag===key) ? '' : 'none';
  }});
}}
</script></body></html>"""
    out = output_dir / filename
    with open(out, "w") as fh:
        fh.write(doc)
    return str(out)
