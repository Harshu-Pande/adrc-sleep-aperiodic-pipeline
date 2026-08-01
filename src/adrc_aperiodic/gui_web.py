"""Streamlit web GUI - the fallback for machines where Tkinter is unavailable.

Runs entirely locally (Streamlit serves only to 127.0.0.1), so no data leaves the
machine. Launch it with ``adrc-pipeline webgui``; the native desktop GUI
(``adrc-pipeline gui``) is faster and is what most people should use.
"""
from __future__ import annotations

import argparse
import io
import logging
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adrc_aperiodic.config import load_config          # noqa: E402
from adrc_aperiodic.logging_utils import get_logger    # noqa: E402


def _args():
    p = argparse.ArgumentParser()
    p.add_argument("--config", default=None)
    known, _ = p.parse_known_args()
    return known


def main() -> None:
    st.set_page_config(page_title="ADRC Sleep Aperiodic Pipeline", layout="wide")
    st.title("ADRC Sleep Aperiodic Pipeline")
    st.caption("Overnight single-channel .edf sleep EEG → the aperiodic (1/f) exponent, "
               "per sleep stage. Everything runs on this computer; nothing is uploaded.")

    cfg = load_config(_args().config)

    st.header("1. Choose your data")
    input_dir = st.text_input("Folder with your overnight .edf recordings",
                              value=str(cfg.input_dir))
    output_dir = st.text_input("Where to save results", value=str(cfg.output_dir))
    participants = st.text_input(
        "Participant biomarker / cognition CSV (optional)",
        value=str(cfg.get("stats", "participants_csv") or ""),
        help="One row per participant with a 'participant' column matching the ids in your "
             "filenames. Numeric columns become correlations with the exponent; category "
             "columns become group comparisons.")

    st.header("2. Key settings")
    c1, c2, c3 = st.columns(3)
    with c1:
        source = st.selectbox(
            "Where sleep stages come from", ["auto", "sidecar", "embedded", "none"],
            index=["auto", "sidecar", "embedded", "none"].index(
                str(cfg.get("hypnogram", "source", "auto"))),
            help="'auto' uses stages inside the .edf if present, otherwise a scoring file "
                 "next to the recording.")
        stages = st.text_input(
            "Stages to analyse",
            value=",".join(cfg.get("hypnogram", "stages_to_analyze") or []),
            help="Comma-separated. Blank = every stage found in the scoring.")
    with c2:
        amp = st.number_input(
            "Amplitude reject (µV)", value=float(cfg.get("artifacts", "amplitude_threshold_uv", 200.0)),
            help="200 rather than 100 because sleep slow waves are legitimately large.")
        within = st.checkbox(
            "Z-score within each sleep stage",
            value=bool(cfg.get("artifacts", "zscore_within_stage", True)),
            help="Leave on. Stages differ hugely in normal power, so a whole-night z-score "
                 "would reject N3 for being N3.")
    with c3:
        fr = list(cfg.get("fooof", "freq_range", [1, 40]))
        lo = st.number_input("Fit band low (Hz)", value=float(fr[0]))
        hi = st.number_input("Fit band high (Hz)", value=float(fr[1]))
        dose_stage = st.text_input("Dose stage", value=str(cfg.get("analysis", "dose_stage", "N2")))

    st.info("Every other setting lives in **config/config.yaml**, grouped and commented. "
            "The desktop GUI (`adrc-pipeline gui`) exposes all of them.")

    if st.button("▶ Run pipeline", type="primary"):
        cfg.data["io"]["input_dir"] = input_dir
        cfg.data["io"]["output_dir"] = output_dir
        cfg.data.setdefault("stats", {})["participants_csv"] = participants or None
        cfg.data["hypnogram"]["source"] = source
        cfg.data["hypnogram"]["stages_to_analyze"] = (
            [s.strip().upper() for s in stages.split(",") if s.strip()] or None)
        cfg.data["artifacts"]["amplitude_threshold_uv"] = float(amp)
        cfg.data["artifacts"]["zscore_within_stage"] = bool(within)
        cfg.data["fooof"]["freq_range"] = [float(lo), float(hi)]
        cfg.data["analysis"]["dose_stage"] = dose_stage.strip().upper()
        cfg.validate()

        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger = get_logger()
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)

        from adrc_aperiodic.batch import run_batch
        with st.spinner("Processing… an overnight recording takes a few minutes each."):
            try:
                outputs = run_batch(cfg=cfg)
            except Exception as exc:
                st.error(f"Pipeline failed: {exc}")
                st.code(buf.getvalue()[-8000:])
                return
        st.success(f"Done. Results are in {cfg.output_dir}")
        st.write("Open **cohort_report.html** for the summary and **gallery.html** for every "
                 "night on one page.")
        master = outputs.get("master_df")
        if master is not None and not master.empty:
            st.dataframe(master.head(50))
        with st.expander("Full run log"):
            st.code(buf.getvalue()[-20000:])


main()
