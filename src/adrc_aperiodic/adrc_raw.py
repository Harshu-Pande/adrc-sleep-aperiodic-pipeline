"""Build the ADRC participant table from a folder of RAW ADRC CSV exports.

This is a Python port of the `adrceeg <https://github.com/Harshu-Pande/adrceeg>`_ R
package's data-combining stage, so the pipeline can consume the ADRC exports directly
instead of requiring R to be run first. The R package remains the reference
implementation and the source of truth for the science; this exists so the GUI works
standalone, and so a run is reproducible on a machine with no R installed.

**You do not have to use this.** If you already have the R package's combined
``ADRC_eeg.csv``, point ``cohort.adrc_table_csv`` at that file and this module never
runs. Point it at a *folder* instead and this module builds the equivalent table.

What it produces, one row per imaging visit per participant, matching the R output's
column names so downstream code cannot tell the difference:

    ID, mri_date, visit, visit_num, max_visit, EDUC, SEX, visitage,
    cdrglob, cdr_bin, MMSE, apoe, apoe_bin, apoe_e4_count, apoe_fin,
    cort_sig, pib, hippvol, FDG, tau, PACC, BAG_DBN_delange,
    z_pib, z_FDG, z_tau, z_cort_sig, z_hippvol

MISSING FILES ARE THE NORMAL CASE, NOT AN ERROR
-----------------------------------------------
An ADRC export rarely arrives complete, and a half-built table that silently drops a
marker is worse than no table. So every file is optional, and the loader returns a
``report`` saying exactly which files it found, which it did not, and **what each
absence costs you** in terms of analyses that can no longer run. The GUI and the CLI
print that report before anything else happens.

The one thing that cannot be missing is a **visit spine** — something that says "this
person was assessed on this date". Three candidates are tried in order:

1. ``mri_3t.csv``   — what the R package uses; gives cortical thickness and hippocampal volume too
2. ``pib.csv``      — PET sessions, if there is no MRI export
3. ``b4_cdr.csv``   — clinical visits; always present in practice, but carries no imaging

Falling back costs you the markers that spine doesn't carry, and the report says so.

WHAT IS DELIBERATELY *NOT* PORTED
---------------------------------
The R package's figures and its cohort-description analyses. Those stay in R — the
mentor's workflow — and there is no reason to have two implementations of them drifting
apart. This module ports only the table build, which is the part the EEG pipeline needs.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .logging_utils import banner, info, warn

# ---------------------------------------------------------------------------
# the spec, mirroring adrceeg's params.R so the two can be diffed by eye
# ---------------------------------------------------------------------------
FILES: Dict[str, str] = {
    "pib": "pib.csv",                 # amyloid PET
    "fdg": "fdg.csv",                 # glucose-metabolism PET
    "tau": "tau.csv",                 # tau PET
    "mri": "mri_3t.csv",              # cortical thickness + hippocampus
    "demographics": "demographics.csv",
    "apoe": "apoe.csv",
    "cdr": "b4_cdr.csv",              # clinical dementia rating + MMSE
    "sleep": "sleep_IDs.csv",         # who had a sleep EEG
    "bag": "ADRC_BAG.csv",            # brain-age gap (optional in R too)
    "pacc": "psychometrics.csv",      # PACC cognition
}

COLS: Dict[str, Dict[str, str]] = {
    "pib": {"id": "ID", "pet_date": "PET_Date", "mri_date": "Processed_with_MR_Date",
            "value": "pet_fsuvr_rsf_tot_cortmean"},
    "fdg": {"id": "ID", "pet_date": "PET_Date", "mri_date": "Processed_with_MR_Date",
            "value1": "pet_fsuvr_rsf_tot_ctx_inferprtl",
            "value2": "pet_fsuvr_rsf_tot_ctx_isthmuscng"},
    "tau": {"id": "ID", "pet_date": "PET_Date", "mri_date": "Processed_with_MR_Date",
            "value": "Tauopathy"},
    "mri": {"id": "ID", "mr_date": "MR_Date", "cort_sig": "LOAD_CorticalSignature_Thickness",
            "hipp_r": "mr_vol_r_hippocampus", "hipp_l": "mr_vol_l_hippocampus",
            "icv": "mr_vol_tot_intracranial"},
    "demographics": {"id": "ID", "birth": "BIRTH", "educ": "EDUC", "sex": "sex"},
    "apoe": {"id": "id", "genotype": "apoe"},
    "cdr": {"id": "ID", "cdr": "cdr", "testdate": "TESTDATE", "mmse": "MMSE"},
    "sleep": {"id": "mapid"},
    "bag": {"id": "MAPID"},
    "pacc": {"id": "ID", "score": "K1", "date": "psy_date"},
}

# What each file buys you — quoted verbatim into the report when it is missing, so a
# user reading "fdg.csv not found" immediately knows which result disappears.
PROVIDES: Dict[str, str] = {
    "mri": "cortical thickness (z_cort_sig), hippocampal volume (z_hippvol), and the "
           "imaging-visit dates the whole table is built on",
    "pib": "amyloid (pib, z_pib) - the primary marker in the trajectory analysis",
    "tau": "tau (tau, z_tau)",
    "fdg": "FDG metabolism (FDG, z_FDG)",
    "demographics": "education, sex and birth date - so age, and the covariates in every "
                    "adjusted model",
    "apoe": "APOE genotype and the e4 carrier / dosage variables",
    "cdr": "CDR global, the impaired/unimpaired split, and MMSE - CDR also defines the "
           "control group the biomarkers are z-scored against",
    "sleep": "the list of participants who had a sleep EEG, and the dem_sid -> mapid "
             "crosswalk the EEG filenames link through",
    "bag": "brain-age gap",
    "pacc": "PACC cognition",
}

APOE_CARRIER = {"33": 0, "34": 1, "23": 0, "24": 1, "44": 1, "22": 0}
APOE_E4_COUNT = {"33": 0, "34": 1, "23": 0, "24": 1, "44": 2, "22": 0}
APOE_DOMINANT = {"33": 3, "34": 4, "23": 2, "24": 4, "44": 4, "22": 2}

BIOMARKERS = [("z_pib", "pib"), ("z_FDG", "FDG"), ("z_tau", "tau"),
              ("z_cort_sig", "cort_sig"), ("z_hippvol", "hippvol")]

CDR_WINDOW_YEARS = 2.0
PACC_WINDOW_YEARS = 2.0
TRIM_SD = 5.0


# ---------------------------------------------------------------------------
@dataclass
class RawReport:
    """What was found, what was not, and what each absence costs."""
    folder: str = ""
    found: Dict[str, str] = field(default_factory=dict)      # key -> filename
    missing: List[str] = field(default_factory=list)         # keys
    spine: str = ""
    notes: List[str] = field(default_factory=list)
    lost: List[str] = field(default_factory=list)            # human-readable losses
    n_participants: int = 0
    n_visits: int = 0
    n_eeg_participants: int = 0
    columns_available: List[str] = field(default_factory=list)
    markers_available: List[str] = field(default_factory=list)
    markers_missing: List[str] = field(default_factory=list)

    def to_frame(self) -> pd.DataFrame:
        rows = [dict(file=FILES[k], status="found", provides=PROVIDES.get(k, ""))
                for k in self.found]
        rows += [dict(file=FILES[k], status="MISSING", provides=PROVIDES.get(k, ""))
                 for k in self.missing]
        return pd.DataFrame(rows)


def _norm_id(s: pd.Series) -> pd.Series:
    """R may read 95136 as a number in one file and text in another, and a number will
    not join to a string however identical they look. Force every id to trimmed text."""
    out = s.astype(str).str.strip()
    # "95136.0" from a float read is the classic silent-join-failure cause
    return out.str.replace(r"\.0$", "", regex=True)


def _to_date(s: pd.Series) -> pd.Series:
    """ADRC exports mix ISO, US M/D/YYYY and 2-digit years in the same corpus. A plain
    parse silently NaTs the ones it dislikes, dropping those visits from every match."""
    s = s.astype(str).str.strip()
    out = pd.to_datetime(s, errors="coerce", format="ISO8601")
    for fmt in ("%m/%d/%Y", "%d/%m/%Y", "%m/%d/%y", "%Y-%m-%d", "%d-%b-%Y", "%b %d %Y"):
        todo = out.isna() & s.ne("") & s.ne("nan") & s.ne("NA")
        if not todo.any():
            break
        out.loc[todo] = pd.to_datetime(s[todo], errors="coerce", format=fmt)
    todo = out.isna() & s.ne("") & s.ne("nan") & s.ne("NA")
    if todo.any():
        out.loc[todo] = pd.to_datetime(s[todo], errors="coerce")
    return out


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.astype(str).str.strip().replace({"": None, "NA": None}),
                         errors="coerce")


def _read(folder: str, key: str) -> Optional[pd.DataFrame]:
    """Read one export. Case-insensitive on the filename, tolerant of the UTF-8 BOM the
    ADRC exports carry (which otherwise renames the first column to '\\ufeffID')."""
    want = FILES[key].lower()
    try:
        entries = os.listdir(folder)
    except OSError:
        return None
    hit = next((e for e in entries if e.lower() == want), None)
    if hit is None:                       # tolerate a suffix, e.g. "pib_2025.csv"
        stem = os.path.splitext(want)[0]
        hit = next((e for e in sorted(entries)
                    if e.lower().endswith(".csv") and e.lower().startswith(stem)), None)
    if hit is None:
        return None
    try:
        df = pd.read_csv(os.path.join(folder, hit), dtype=str, encoding="utf-8-sig",
                         low_memory=False)
    except Exception as exc:              # pragma: no cover - unreadable file
        warn(f"{hit} could not be read ({exc}); treating it as missing.")
        return None
    df.columns = [str(c).replace("﻿", "").strip().strip('"') for c in df.columns]
    return df


def _has(df: Optional[pd.DataFrame], *cols: str) -> bool:
    return df is not None and all(c in df.columns for c in cols)


# ---------------------------------------------------------------------------
# per-modality loaders
# ---------------------------------------------------------------------------
def _load_pib(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    c = COLS["pib"]
    if not _has(df, c["id"], c["value"]):
        return None
    out = pd.DataFrame({"ID": _norm_id(df[c["id"]]), "pib": _num(df[c["value"]])})
    out["year"] = _to_date(df[c["mri_date"]]).dt.year if c["mri_date"] in df else pd.NA
    return out.dropna(subset=["pib"])


def _load_fdg(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    c = COLS["fdg"]
    if not _has(df, c["id"], c["value1"], c["value2"]):
        return None
    out = pd.DataFrame({"ID": _norm_id(df[c["id"]]),
                        "FDG": _num(df[c["value1"]]) + _num(df[c["value2"]])})
    out["year"] = _to_date(df[c["mri_date"]]).dt.year if c["mri_date"] in df else pd.NA
    return out.dropna(subset=["FDG"])


def _load_tau(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    c = COLS["tau"]
    if not _has(df, c["id"], c["value"]):
        return None
    out = pd.DataFrame({"ID": _norm_id(df[c["id"]]), "tau": _num(df[c["value"]])})
    out["year"] = _to_date(df[c["mri_date"]]).dt.year if c["mri_date"] in df else pd.NA
    return out.dropna(subset=["tau"])


def _load_mri(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    """Cortical thickness + hippocampal volume, adjusted for head size.

    The head-size regression is the R package's, kept because hippocampal volume scales
    with intracranial volume: without it, big-headed people look protected.
    """
    c = COLS["mri"]
    if not _has(df, c["id"], c["mr_date"]):
        return None
    out = pd.DataFrame({"ID": _norm_id(df[c["id"]]), "mri_date": _to_date(df[c["mr_date"]])})
    if c["cort_sig"] in df:
        out["cort_sig"] = _num(df[c["cort_sig"]])
        out = out[out["cort_sig"].notna()]
    if all(k in df for k in (c["hipp_r"], c["hipp_l"])):
        hipp = _num(df.loc[out.index, c["hipp_r"]]) + _num(df.loc[out.index, c["hipp_l"]])
        if c["icv"] in df:
            icv = _num(df.loc[out.index, c["icv"]])
            ok = hipp.notna() & icv.notna()
            if ok.sum() > 10 and float(np.std(icv[ok])) > 0:
                bw = float(np.polyfit(icv[ok].astype(float), hipp[ok].astype(float), 1)[0])
                out["hippvol"] = hipp - bw * (icv - float(np.mean(icv[ok])))
            else:
                out["hippvol"] = hipp
        else:
            out["hippvol"] = hipp
    out = out[out["mri_date"].notna()]
    out["year"] = out["mri_date"].dt.year
    return out


def _load_cdr(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    c = COLS["cdr"]
    if not _has(df, c["id"], c["cdr"], c["testdate"]):
        return None
    out = pd.DataFrame({"ID": _norm_id(df[c["id"]]),
                        "cdr_date": _to_date(df[c["testdate"]]),
                        "cdrglob": _num(df[c["cdr"]])})
    if c["mmse"] in df:
        out["MMSE"] = _num(df[c["mmse"]])
    out = out[out["cdrglob"].notna() & out["cdr_date"].notna()]
    out["cdr_bin"] = (out["cdrglob"] > 0).astype(int)
    return out


def _load_demographics(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    c = COLS["demographics"]
    if not _has(df, c["id"]):
        return None
    out = pd.DataFrame({"ID": _norm_id(df[c["id"]])})
    if c["birth"] in df:
        out["BIRTH"] = _to_date(df[c["birth"]])
    if c["educ"] in df:
        out["EDUC"] = _num(df[c["educ"]])
    if c["sex"] in df:
        out["SEX"] = df[c["sex"]].astype(str).str.strip()
    return out.drop_duplicates(subset=["ID"])


def _load_apoe(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    c = COLS["apoe"]
    idc = c["id"] if c["id"] in df.columns else ("ID" if "ID" in df.columns else None)
    if idc is None or c["genotype"] not in df.columns:
        return None
    g = df[c["genotype"]].astype(str).str.strip()
    out = pd.DataFrame({"ID": _norm_id(df[idc]), "apoe": g})
    out = out[out["apoe"].str.match(r"^\d{2}$", na=False)]
    out["apoe_bin"] = out["apoe"].map(APOE_CARRIER)
    out["apoe_e4_count"] = out["apoe"].map(APOE_E4_COUNT)
    out["apoe_fin"] = out["apoe"].map(APOE_DOMINANT)
    return out.drop_duplicates(subset=["ID"])


def _load_pacc(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    c = COLS["pacc"]
    if not _has(df, c["id"], c["score"], c["date"]):
        return None
    out = pd.DataFrame({"ID": _norm_id(df[c["id"]]), "psy_date": _to_date(df[c["date"]]),
                        "PACC": _num(df[c["score"]])})
    return out[out["PACC"].notna() & out["psy_date"].notna()]


def _load_bag(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    c = COLS["bag"]
    idc = next((k for k in (c["id"], "ID", "mapid") if k in df.columns), None)
    if idc is None:
        return None
    keep = [k for k in df.columns if k not in {idc, "ScanID", "ScanDate"}]
    out = df[keep].apply(_num)
    out.insert(0, "ID", _norm_id(df[idc]))
    return out.drop_duplicates(subset=["ID"])


# ---------------------------------------------------------------------------
def _nearest_join(left: pd.DataFrame, right: pd.DataFrame, left_date: str,
                  right_date: str, window_years: float,
                  carry: List[str]) -> pd.DataFrame:
    """For each left row, take the nearest right row for the same participant, and keep
    it only if it falls inside ``window_years``. This is the R package's rolling join.

    Done per-participant rather than with merge_asof over the whole frame, because
    merge_asof's ``direction='nearest'`` still needs both sides globally sorted and
    silently mismatches when a participant appears in only one of them.
    """
    if right is None or right.empty:
        return left
    out = left.copy()
    for col in carry:
        out[col] = np.nan if col not in right.columns else pd.Series(
            [np.nan] * len(out), index=out.index, dtype="object")
    gap = pd.Series([np.nan] * len(out), index=out.index, dtype=float)
    rby = {k: g for k, g in right.groupby("ID")}
    for i, row in out.iterrows():
        g = rby.get(row["ID"])
        if g is None or pd.isna(row[left_date]):
            continue
        d = (g[right_date] - row[left_date]).abs().dt.days / 365.25
        j = d.idxmin()
        if float(d.loc[j]) > window_years:
            continue
        gap.loc[i] = round(float(d.loc[j]), 3)
        for col in carry:
            if col in g.columns:
                out.at[i, col] = g.at[j, col]
    for col in carry:
        if col in out.columns:
            conv = pd.to_numeric(out[col], errors="coerce")
            if conv.notna().sum() >= out[col].notna().sum():
                out[col] = conv          # numeric column; leave text columns as text
    return out.assign(**{f"{right_date}_gap_years": gap})


def _zscore_against_controls(df: pd.DataFrame, rep: RawReport) -> pd.DataFrame:
    """z-score each biomarker against the CDR-0 controls at their earliest visit.

    Against *controls*, not the whole sample: a z of 2 then means "two SD above a
    cognitively normal person", which is interpretable, rather than "two SD above this
    particular cohort's mix of patients and controls", which is not comparable to
    anything.
    """
    if "cdr_bin" not in df.columns:
        rep.notes.append("no CDR available, so biomarkers were z-scored against the whole "
                         "sample rather than against unimpaired controls - the z values "
                         "are NOT comparable to the R package's or to published ones")
        controls = df
    else:
        controls = df[df["cdr_bin"] == 0]
        controls = (controls.sort_values("visit").groupby("ID", as_index=False).head(1)
                    if "visit" in controls.columns else controls)
    for zname, src in BIOMARKERS:
        if src not in df.columns:
            continue
        ref = pd.to_numeric(controls.get(src), errors="coerce").dropna()
        if len(ref) < 5 or float(ref.std(ddof=1)) == 0:
            rep.notes.append(f"{src}: too few control values to z-score ({len(ref)}); "
                             f"{zname} left blank")
            continue
        z = (pd.to_numeric(df[src], errors="coerce") - float(ref.mean())) / float(ref.std(ddof=1))
        mu, sd = float(z.mean()), float(z.std(ddof=1))
        if sd > 0:                       # trim absurd outliers, as the R package does
            z = z.where((z >= mu - TRIM_SD * sd) & (z <= mu + TRIM_SD * sd))
        df[zname] = z.round(4)
    return df


# ---------------------------------------------------------------------------
def build_adrc_from_raw(folder: str, quiet: bool = False) -> Tuple[pd.DataFrame, RawReport]:
    """Build the participant table from a folder of raw ADRC CSV exports.

    Returns ``(table, report)``. The table may be empty if there is no usable visit
    spine; the report always explains why.
    """
    rep = RawReport(folder=folder)
    raw: Dict[str, Optional[pd.DataFrame]] = {}
    for key in FILES:
        df = _read(folder, key)
        raw[key] = df
        if df is None:
            rep.missing.append(key)
            rep.lost.append(f"{FILES[key]} not found - you lose: {PROVIDES[key]}")
        else:
            rep.found[key] = FILES[key]

    mri = _load_mri(raw["mri"]) if raw["mri"] is not None else None
    pib = _load_pib(raw["pib"]) if raw["pib"] is not None else None
    fdg = _load_fdg(raw["fdg"]) if raw["fdg"] is not None else None
    tau = _load_tau(raw["tau"]) if raw["tau"] is not None else None
    cdr = _load_cdr(raw["cdr"]) if raw["cdr"] is not None else None

    # ---- pick a visit spine ---------------------------------------------------
    if mri is not None and not mri.empty:
        base = mri.copy()
        rep.spine = FILES["mri"]
    elif pib is not None and not pib.empty and raw["pib"] is not None \
            and COLS["pib"]["pet_date"] in raw["pib"].columns:
        base = pd.DataFrame({"ID": _norm_id(raw["pib"][COLS["pib"]["id"]]),
                             "mri_date": _to_date(raw["pib"][COLS["pib"]["pet_date"]])})
        base = base[base["mri_date"].notna()]
        base["year"] = base["mri_date"].dt.year
        rep.spine = FILES["pib"] + " (PET sessions used as the visit spine)"
        rep.notes.append("no MRI export, so PET sessions define the visits; cortical "
                         "thickness and hippocampal volume are unavailable")
    elif cdr is not None and not cdr.empty:
        base = cdr[["ID", "cdr_date"]].rename(columns={"cdr_date": "mri_date"}).copy()
        base["year"] = base["mri_date"].dt.year
        rep.spine = FILES["cdr"] + " (clinical visits used as the visit spine)"
        rep.notes.append("no imaging export at all, so clinical visits define the visits; "
                         "this table carries cognition and CDR but no biomarkers")
    else:
        rep.notes.append("no usable visit spine: none of mri_3t.csv, pib.csv or b4_cdr.csv "
                         "could be read, so no participant table can be built")
        return pd.DataFrame(), rep

    # ---- join the imaging modalities by participant + year ---------------------
    for name, df in (("pib", pib), ("fdg", fdg), ("tau", tau)):
        if df is None or df.empty or "year" not in base.columns:
            continue
        keep = ["ID", "year"] + [c for c in df.columns if c not in {"ID", "year"}]
        d = df[keep].dropna(subset=["year"]).copy()
        d["year"] = pd.to_numeric(d["year"], errors="coerce")
        d = d.groupby(["ID", "year"], as_index=False).mean(numeric_only=True)
        base["year"] = pd.to_numeric(base["year"], errors="coerce")
        base = base.merge(d, on=["ID", "year"], how="left")

    # ---- demographics, APOE ---------------------------------------------------
    demo = _load_demographics(raw["demographics"]) if raw["demographics"] is not None else None
    if demo is not None:
        base = base.merge(demo, on="ID", how="left")
        if "BIRTH" in base.columns:
            base["visitage"] = ((base["mri_date"] - base["BIRTH"]).dt.days / 365.25).round(1)
    apoe = _load_apoe(raw["apoe"]) if raw["apoe"] is not None else None
    if apoe is not None:
        base = base.merge(apoe, on="ID", how="left")

    # ---- nearest CDR within the window ---------------------------------------
    if cdr is not None and not cdr.empty and rep.spine != FILES["cdr"] + \
            " (clinical visits used as the visit spine)":
        carry = [c for c in ("cdrglob", "cdr_bin", "MMSE") if c in cdr.columns]
        base = _nearest_join(base, cdr, "mri_date", "cdr_date", CDR_WINDOW_YEARS, carry)
        before = len(base)
        base = base[base["cdrglob"].notna()]
        if before - len(base):
            rep.notes.append(f"{before - len(base)} imaging visit(s) had no CDR within "
                             f"{CDR_WINDOW_YEARS:g} years and were dropped, exactly as the "
                             "R package does")
    elif cdr is not None and rep.spine.startswith(FILES["cdr"]):
        base = base.merge(cdr.drop(columns=["cdr_date"], errors="ignore")
                          .drop_duplicates(subset=["ID"]), on="ID", how="left")

    # ---- visit numbering ------------------------------------------------------
    base = base.sort_values(["ID", "mri_date"]).reset_index(drop=True)
    base["visit"] = base.groupby("ID").cumcount() + 1
    base["visit_num"] = base["visit"]
    base["max_visit"] = base.groupby("ID")["visit"].transform("max")

    # ---- PACC, BAG ------------------------------------------------------------
    pacc = _load_pacc(raw["pacc"]) if raw["pacc"] is not None else None
    if pacc is not None and not pacc.empty:
        base = _nearest_join(base, pacc, "mri_date", "psy_date", PACC_WINDOW_YEARS, ["PACC"])
    bag = _load_bag(raw["bag"]) if raw["bag"] is not None else None
    if bag is not None and not bag.empty:
        base = base.merge(bag, on="ID", how="left")

    # ---- z-scores -------------------------------------------------------------
    base = _zscore_against_controls(base, rep)

    # ---- filter to the sleep-EEG participants --------------------------------
    if raw["sleep"] is not None:
        sid = COLS["sleep"]["id"]
        if sid in raw["sleep"].columns:
            ids = set(_norm_id(raw["sleep"][sid]).dropna())
            n_before = base["ID"].nunique()
            kept = base[base["ID"].isin(ids)]
            rep.n_eeg_participants = kept["ID"].nunique()
            if rep.n_eeg_participants == 0:
                rep.notes.append(
                    f"NONE of the {len(ids)} ids in sleep_IDs.csv matched an ADRC id. That "
                    "is almost always an id FORMAT mismatch, not missing people - the "
                    "table was left unfiltered so you can inspect it")
            else:
                base = kept
                rep.notes.append(f"filtered to sleep-EEG participants: "
                                 f"{rep.n_eeg_participants} of {len(ids)} listed ids "
                                 f"matched (from {n_before} in the full ADRC table)")

    base = base.drop(columns=["year", "BIRTH"], errors="ignore")
    rep.n_participants = int(base["ID"].nunique()) if len(base) else 0
    rep.n_visits = len(base)
    rep.columns_available = list(base.columns)
    for col in ("z_pib", "z_tau", "FDG", "MMSE", "PACC", "cdrglob"):
        have = col in base.columns and base[col].notna().any()
        (rep.markers_available if have else rep.markers_missing).append(col)
        # A marker present on a handful of visits is worse than a missing one: it looks
        # available, then quietly fails the min_n gate and vanishes from the report.
        if have and rep.n_visits:
            frac = float(base[col].notna().mean())
            if frac < 0.2:
                rep.notes.append(
                    f"{col} is present on only {base[col].notna().sum()} of "
                    f"{rep.n_visits} visits ({frac:.0%}) - almost certainly too few to "
                    "reach the trajectory analysis min_n, so expect it to be skipped")

    if not quiet:
        print_raw_report(rep)
    return base.reset_index(drop=True), rep


def print_raw_report(rep: RawReport) -> None:
    """Say plainly what was found, what was not, and what each absence costs."""
    banner("ADRC PARTICIPANT DATA (built from the raw CSV exports)")
    info(f"  Folder: {rep.folder}")
    info(f"  Visit spine: {rep.spine}")
    info(f"  Found {len(rep.found)} of {len(FILES)} expected exports: "
         f"{', '.join(sorted(rep.found.values())) or 'none'}")
    for line in rep.lost:
        warn(f"  {line}")
    for note in rep.notes:
        info(f"  Note: {note}")
    info(f"  Table: {rep.n_visits} visit row(s) for {rep.n_participants} participant(s).")
    if rep.markers_missing:
        warn(f"  Analysis variables NOT available: {', '.join(rep.markers_missing)}. "
             "Markers in config that are missing here are skipped, not faked.")
    if rep.markers_available:
        info(f"  Analysis variables available: {', '.join(rep.markers_available)}")


def looks_like_raw_folder(path: str) -> bool:
    """True if ``path`` is a directory holding at least two recognised ADRC exports.

    Used so the GUI and config can accept either a folder of raw exports or the single
    combined CSV, without the user having to say which they handed over.
    """
    if not path or not os.path.isdir(path):
        return False
    try:
        names = {e.lower() for e in os.listdir(path)}
    except OSError:
        return False
    return sum(1 for f in FILES.values() if f.lower() in names) >= 2
