"""Native desktop GUI (Tkinter) - opens instantly, no web server, no Streamlit.

Designed for non-programmer scientists: the front-and-centre action is to DRAG your
folder of overnight recordings onto a drop zone. Manual path entry and native Browse
buttons are there too. If nothing is chosen for the output, results are saved to an
``outputs`` folder inside the program.

Runs entirely on the local machine (HIPAA-safe). Drag-and-drop uses the optional
``tkinterdnd2`` package; without it, the drop zone becomes a click-to-browse area and
everything else still works.
"""
from __future__ import annotations

import logging
import os
import queue
import sys
import threading
import webbrowser
from pathlib import Path
from typing import List, Optional

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    _HAS_DND = True
except Exception:                          # pragma: no cover
    _HAS_DND = False

from .config import load_config
from .logging_utils import get_logger


def clean_path(s: str) -> str:
    if not s:
        return ""
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        s = s[1:-1]
    if s.startswith("file://"):
        from urllib.parse import unquote, urlparse
        s = unquote(urlparse(s).path)
    return os.path.expanduser(s.replace("\\ ", " ").strip().strip("'\""))


class Tooltip:
    """Hover help - the '?' equivalent."""

    def __init__(self, widget, text: str):
        self.widget, self.text, self.tip = widget, text, None
        widget.bind("<Enter>", self._show)
        widget.bind("<Leave>", self._hide)

    def _show(self, _=None):
        if self.tip or not self.text:
            return
        x = self.widget.winfo_rootx() + 20
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        tk.Label(tw, text=self.text, justify="left", background="#ffffe0", relief="solid",
                 borderwidth=1, wraplength=400, font=("Helvetica", 10)).pack(ipadx=4, ipady=2)

    def _hide(self, _=None):
        if self.tip:
            self.tip.destroy()
            self.tip = None


def _help(parent, text: str):
    lbl = tk.Label(parent, text=" ? ", fg="#2a6f97", cursor="question_arrow",
                   font=("Helvetica", 9, "bold"))
    Tooltip(lbl, text)
    return lbl


class App:
    def __init__(self, root, config_path: Optional[str]):
        self.root = root
        self.cfg = load_config(config_path)
        self.config_path = config_path
        self.input_dir: Optional[str] = None
        self.input_files: List[str] = []
        self.output_dir = os.environ.get("ADRC_DEFAULT_OUTPUT") or str(self.cfg.output_dir)
        self.participants_csv: str = str(self.cfg.get("stats", "participants_csv") or "")
        self.log_q: "queue.Queue[str]" = queue.Queue()
        self.result = None
        self.vars = {}
        root.title("ADRC Sleep Aperiodic Pipeline")
        root.geometry("960x820")
        self._build()
        self._attach_logger()
        self.root.after(150, self._poll_log)

    # ---- UI construction ----
    def _build(self):
        nb = ttk.Notebook(self.root)
        nb.pack(fill="both", expand=True, padx=10, pady=10)
        self.run_tab = ttk.Frame(nb)
        nb.add(self.run_tab, text="  Run  ")
        self.set_tab = ttk.Frame(nb)
        nb.add(self.set_tab, text="  Settings  ")
        self._build_run_tab()
        self._build_settings_tab()

    def _expect(self, parent, lines):
        """The 'what goes in this box' note. Every input says what it wants, what it
        accepts, and what happens if it is left empty - because the expensive mistake
        with this pipeline is not a crash, it is a run that quietly analysed the wrong
        thing for six hours."""
        for text, colour in lines:
            tk.Label(parent, text=text, fg=colour, font=("Helvetica", 10),
                     wraplength=880, justify="left", anchor="w").pack(anchor="w")

    def _path_row(self, parent, button_text, chooser, initial=""):
        """A [Choose…] button + an editable path box, returned as the Entry."""
        r = tk.Frame(parent)
        r.pack(fill="x", pady=(3, 1))
        e = tk.Entry(r)
        tk.Button(r, text=button_text, command=lambda: chooser(e)).pack(side="left")
        tk.Label(r, text="path:").pack(side="left", padx=(10, 4))
        e.insert(0, initial or "")
        e.pack(side="left", fill="x", expand=True)
        return e

    def _drop_zone(self, parent, on_drop, msg_with_dnd: str):
        f = tk.Frame(parent, bg="#eef4f8", height=80, highlightbackground="#8fb3cc",
                     highlightthickness=2, bd=0)
        f.pack(fill="x", pady=(2, 6))
        f.pack_propagate(False)
        msg = msg_with_dnd if _HAS_DND else "Use the buttons below to choose"
        lbl = tk.Label(f, text=msg, bg="#eef4f8", fg="#33475b", font=("Helvetica", 13))
        lbl.pack(expand=True)
        if _HAS_DND:
            for w in (f, lbl):
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", on_drop)
        return f

    def _build_run_tab(self):
        t = self.run_tab
        tk.Label(t, text="1.  Your overnight recordings  (.edf)",
                 font=("Helvetica", 13, "bold")).pack(anchor="w", pady=(4, 0))
        self._drop_zone(t, self._on_drop_input,
                        "⬇  Drag your recordings folder (or files) here")
        row = tk.Frame(t)
        row.pack(fill="x")
        tk.Button(row, text="Choose folder…", command=self._choose_folder).pack(side="left")
        tk.Button(row, text="Choose files…", command=self._choose_files).pack(side="left", padx=6)
        tk.Label(row, text="or type/paste a path:").pack(side="left", padx=(12, 4))
        self.input_entry = tk.Entry(row)
        self.input_entry.pack(side="left", fill="x", expand=True)
        self.input_entry.bind("<FocusOut>", lambda e: self._set_input_from_entry())
        self.input_entry.bind("<Return>", lambda e: self._set_input_from_entry())
        self.input_status = tk.Label(t, text="No recordings chosen yet.", fg="#8a6d3b")
        self.input_status.pack(anchor="w", pady=(2, 4))
        self._expect(t, [
            ("What this box wants: the folder holding your .edf recordings. Subfolders "
             "are searched, so one folder over the whole dump is fine — you do NOT have "
             "to tidy it first.", "#33475b"),
            ("Handled for you: SP064_V1_N1.edf, SP029_N3.edf, sp110a_v2_n1.edf, "
             "SP037N3.edf, and raw Persyst exports like 20181129_091350_0001_Export.edf "
             "(identity taken from the SP###_A# folder). Persyst sidecars (.pshsc, "
             ".pspnt, .stp …) are ignored, not mistaken for recordings.", "#7a869a"),
        ])

        tk.Label(t, text="2.  Sleep-scoring spreadsheets  (_EpochReport.xlsx)",
                 font=("Helvetica", 13, "bold")).pack(anchor="w", pady=(10, 0))
        self.scoring_entry = self._path_row(t, "Choose scoring folder…",
                                            self._choose_scoring,
                                            "; ".join(self.cfg.get("hypnogram", "search_dirs") or []))
        self._expect(t, [
            ("LEAVE THIS EMPTY if the spreadsheets sit beside their recordings — that is "
             "the usual case and they are found automatically.", "#2a7d4f"),
            ("Fill it in only if the scoring files live in a separate folder tree. Both "
             "places are searched, so a mix is fine. Separate several folders with ';'.",
             "#33475b"),
            ("A recording with no scoring file is REPORTED, never silently analysed "
             "unstaged — press Check my files to see the pairing before committing to a "
             "run.", "#7a869a"),
        ])

        tk.Label(t, text="3.  Where to save results",
                 font=("Helvetica", 13, "bold")).pack(anchor="w", pady=(10, 0))
        orow = tk.Frame(t)
        orow.pack(fill="x", pady=(4, 2))
        tk.Button(orow, text="Choose output folder…",
                  command=self._choose_output).pack(side="left")
        tk.Label(orow, text="path:").pack(side="left", padx=(12, 4))
        self.output_entry = tk.Entry(orow)
        self.output_entry.insert(0, self.output_dir)
        self.output_entry.pack(side="left", fill="x", expand=True)
        self._expect(t, [
            ("Use a NEW empty folder. Everything lands here: the report, the figures, the "
             "per-night QC pages and the CSVs. Nothing is written next to your "
             "recordings.", "#33475b"),
        ])

        tk.Label(t, text="4.  ADRC participant data   (optional — biomarkers & cognition)",
                 font=("Helvetica", 13, "bold")).pack(anchor="w", pady=(10, 0))
        self.adrc_entry = self._path_row(t, "Choose ADRC folder…", self._choose_adrc,
                                         str(self.cfg.get("cohort", "adrc_table_csv") or ""))
        self.adrc_status = tk.Label(t, text="", fg="#7a869a", font=("Helvetica", 10),
                                    wraplength=880, justify="left", anchor="w")
        self.adrc_status.pack(anchor="w")
        self._expect(t, [
            ("Give it EITHER the folder of raw ADRC exports, OR the single ADRC_eeg.csv "
             "the adrceeg R package writes. It works out which it got.", "#33475b"),
            ("The raw folder should hold: sleep_IDs.csv, b4_cdr.csv, demographics.csv, "
             "pib.csv, tau.csv, fdg.csv, apoe.csv, mri_3t.csv, psychometrics.csv, "
             "ADRC_BAG.csv.", "#33475b"),
            ("You do NOT need all of them. Every file is optional: whatever is missing is "
             "reported by name along with which analysis it costs you, and the run "
             "continues. sleep_IDs.csv is the one that matters most — it is how "
             "recordings link to participants.", "#2a7d4f"),
            ("Leave empty to skip the biomarker and cognition sections entirely. "
             "Everything about the EEG itself still runs.", "#7a869a"),
        ])

        btns = tk.Frame(t)
        btns.pack(fill="x", pady=10)
        self.check_btn = tk.Button(btns, text="✓  Check my files first", bg="#e9edf2",
                                   font=("Helvetica", 12), command=self._start_check,
                                   height=2)
        self.check_btn.pack(side="left", fill="x", expand=True, padx=(0, 6))
        Tooltip(self.check_btn,
                "Takes seconds. For every recording it shows which scoring file it paired "
                "with, whether the two line up in time, and what stage labels the scoring "
                "contains — WITHOUT processing anything. Worth doing every time you point "
                "at a new folder: a full run takes hours, and this is how you find a "
                "missing or mismatched spreadsheet now rather than at the end.")
        self.run_btn = tk.Button(btns, text="▶  Run pipeline", bg="#2a6f97", fg="white",
                                 font=("Helvetica", 14, "bold"), command=self._start_run,
                                 activebackground="#245a7d", height=2)
        self.run_btn.pack(side="left", fill="x", expand=True)

        tk.Label(t, text="Progress", font=("Helvetica", 11, "bold")).pack(anchor="w")
        self.log = tk.Text(t, height=12, wrap="word", bg="#0f1b26", fg="#d5e2ee",
                           font=("Menlo", 10), state="disabled")
        self.log.pack(fill="both", expand=True)

        self.done_row = tk.Frame(t)
        self.done_row.pack(fill="x", pady=6)
        self.open_report_btn = tk.Button(self.done_row, text="Open cohort report",
                                         command=self._open_report, state="disabled")
        self.open_report_btn.pack(side="left")
        self.open_gallery_btn = tk.Button(self.done_row, text="Open diagnostics gallery",
                                          command=self._open_gallery, state="disabled")
        self.open_gallery_btn.pack(side="left", padx=6)
        self.open_folder_btn = tk.Button(self.done_row, text="Open results folder",
                                         command=self._open_folder, state="disabled")
        self.open_folder_btn.pack(side="left")
        self.export_btn = tk.Button(self.done_row, text="Export / share (.zip, PDF)",
                                    command=self._export_share, state="disabled")
        self.export_btn.pack(side="left", padx=6)

    # ---- input/output selection ----
    def _split(self, data: str) -> List[str]:
        try:
            return [clean_path(p) for p in self.root.tk.splitlist(data)]
        except Exception:
            return [clean_path(data)]

    def _on_drop_input(self, event):
        paths = [p for p in self._split(event.data) if p]
        dirs = [p for p in paths if os.path.isdir(p)]
        files = [p for p in paths if os.path.isfile(p)]
        if len(dirs) == 1 and not files:
            self._use_folder(dirs[0])
        elif files:
            self._use_files(files)
        elif dirs:
            self._use_folder(dirs[0])

    def _choose_folder(self):
        d = filedialog.askdirectory(title="Select the folder with your overnight recordings")
        if d:
            self._use_folder(d)

    def _choose_files(self):
        fs = filedialog.askopenfilenames(title="Select your .edf recordings")
        if fs:
            self._use_files(list(fs))

    def _choose_output(self):
        d = filedialog.askdirectory(title="Select where to save results")
        if d:
            self.output_dir = d
            self.output_entry.delete(0, "end")
            self.output_entry.insert(0, d)

    def _choose_scoring(self, entry):
        """Extra folder(s) to search for _EpochReport.xlsx files.

        Appends rather than replaces, because scoring is often split across several
        exports and picking a second folder should not silently discard the first.
        """
        d = filedialog.askdirectory(
            title="Select a folder containing the sleep-scoring spreadsheets")
        if not d:
            return
        current = [x for x in (entry.get() or "").split(";") if x.strip()]
        if d not in current:
            current.append(d)
        entry.delete(0, "end")
        entry.insert(0, "; ".join(current))

    def _choose_adrc(self, entry):
        """The ADRC participant data: either the raw-export folder or ADRC_eeg.csv.

        A folder is offered first because that is the common case, with a fallback
        button for the single combined CSV the R package writes.
        """
        d = filedialog.askdirectory(
            title="Select the ADRC data folder (or Cancel to pick a single CSV)")
        if not d:
            d = filedialog.askopenfilename(
                title="Select the combined ADRC_eeg.csv",
                filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
        if not d:
            return
        entry.delete(0, "end")
        entry.insert(0, d)
        self._describe_adrc(d)

    def _describe_adrc(self, path: str):
        """Say immediately which exports were found and which analyses are unavailable.

        Doing this at selection time rather than at run time is the whole point: finding
        out that pib.csv was missing after a six-hour batch is not useful.
        """
        try:
            from .adrc_raw import FILES, PROVIDES, looks_like_raw_folder
        except Exception:
            return
        if os.path.isfile(path):
            self.adrc_status.config(
                text=f"✓ Single combined table: {os.path.basename(path)}", fg="#2a7d4f")
            return
        if not looks_like_raw_folder(path):
            self.adrc_status.config(
                text="⚠ No recognised ADRC exports in that folder (expected sleep_IDs.csv, "
                     "b4_cdr.csv, pib.csv …). The participant sections will be skipped.",
                fg="#a6432f")
            return
        try:
            names = {e.lower() for e in os.listdir(path)}
        except OSError:
            return
        found = [f for f in FILES.values() if f.lower() in names]
        missing = [(k, f) for k, f in FILES.items() if f.lower() not in names]
        msg = f"✓ Found {len(found)} of {len(FILES)} exports."
        colour = "#2a7d4f"
        if missing:
            msg += ("  Missing: " + ", ".join(f for _, f in missing) +
                    "  →  you lose: " +
                    "; ".join(PROVIDES[k].split(" - ")[0] for k, _ in missing[:3]) +
                    ("…" if len(missing) > 3 else "") + ". The run continues without them.")
            colour = "#8a6d3b"
        if "sleep_ids.csv" not in names:
            msg += "  sleep_IDs.csv is the important one — without it nothing can link."
            colour = "#a6432f"
        self.adrc_status.config(text=msg, fg=colour)

    def _set_input_from_entry(self):
        p = clean_path(self.input_entry.get())
        if not p:
            return
        if os.path.isdir(p):
            self._use_folder(p)
        elif os.path.isfile(p):
            self._use_files([p])

    def _use_folder(self, d: str):
        self.input_dir, self.input_files = d, []
        self.input_entry.delete(0, "end")
        self.input_entry.insert(0, d)
        self.input_status.config(text=f"✓ Folder selected: {d}", fg="#2a7d4f")

    def _use_files(self, files: List[str]):
        self.input_files, self.input_dir = files, None
        self.input_entry.delete(0, "end")
        self.input_entry.insert(0, f"{len(files)} file(s) selected")
        self.input_status.config(text=f"✓ {len(files)} file(s) selected", fg="#2a7d4f")

    # ---- settings tab ----
    def _build_settings_tab(self):
        canvas = tk.Canvas(self.set_tab, highlightthickness=0)
        sb = ttk.Scrollbar(self.set_tab, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        A = self.cfg.section("artifacts")
        H = self.cfg.section("hypnogram")
        RA = self.cfg.section("raw_annotation")
        AN = self.cfg.section("analysis")
        FL = self.cfg.section("filter")
        EP = self.cfg.section("epoch")
        ED = self.cfg.section("edf")
        ST = self.cfg.section("stats")
        fr = self.cfg.get("fooof", "freq_range", [1, 40])

        def group(title):
            lf = ttk.LabelFrame(inner, text=title)
            lf.pack(fill="x", padx=10, pady=8, ipady=4)
            return lf

        def row(parent, label, help_text):
            r = tk.Frame(parent)
            r.pack(fill="x", padx=8, pady=3)
            tk.Label(r, text=label, width=30, anchor="w").pack(side="left")
            _help(r, help_text).pack(side="right")
            return r

        def combo(parent, key, label, options, current, help_text):
            r = row(parent, label, help_text)
            v = tk.StringVar(value=str(current))
            self.vars[key] = ("str", v)
            ttk.Combobox(r, textvariable=v, values=options, state="readonly",
                         width=20).pack(side="left")

        def check(parent, key, label, current, help_text):
            r = row(parent, label, help_text)
            v = tk.BooleanVar(value=bool(current))
            self.vars[key] = ("bool", v)
            tk.Checkbutton(r, variable=v).pack(side="left")

        def num(parent, key, label, current, help_text):
            r = row(parent, label, help_text)
            v = tk.StringVar(value=str(current if current is not None else ""))
            self.vars[key] = ("num", v)
            tk.Entry(r, textvariable=v, width=12).pack(side="left")

        def text(parent, key, label, current, help_text):
            r = row(parent, label, help_text)
            v = tk.StringVar(value=str(current if current is not None else ""))
            self.vars[key] = ("text", v)
            tk.Entry(r, textvariable=v, width=26).pack(side="left")

        g = group("Sleep stages")
        combo(g, "hypnogram.source", "Where stages come from",
              ["auto", "sidecar", "embedded", "none"], H.get("source", "auto"),
              "'auto' uses stage labels inside the .edf if they exist, otherwise looks for a "
              "scoring file next to the recording. 'none' analyses the whole night unstaged "
              "(a smoke-test, not science).")
        text(g, "hypnogram.search_dirs", "Extra folder for scoring files",
             ";".join(H.get("search_dirs") or []),
             "If your scoring spreadsheets do NOT live beside the .edf files, put their folder "
             "here. Separate several with a semicolon.")
        num(g, "hypnogram.epoch_sec", "Scored epoch length (s)", H.get("epoch_sec", 30.0),
            "How long one row of the scoring file covers. Sleep is scored in 30-second epochs "
            "by AASM convention. Getting this wrong misaligns the whole night.")
        text(g, "hypnogram.stages_to_analyze", "Stages to analyse",
             ",".join(H.get("stages_to_analyze") or []),
             "Comma-separated, e.g. W,N1,N2,N3,R. Leave blank to analyse every stage found.")
        num(g, "hypnogram.min_clean_epochs", "Min clean epochs to fit a stage",
            H.get("min_clean_epochs", 10),
            "A stage with fewer clean epochs than this is not fitted - the estimate would be "
            "too noisy to interpret. 10 x 30 s = 5 minutes.")

        g = group("Artifact rejection")
        num(g, "artifacts.amplitude_threshold_uv", "Amplitude reject (uV)",
            A.get("amplitude_threshold_uv", 200.0),
            "Drop an epoch whose peak-to-peak exceeds this. 200 (not 100) because sleep slow "
            "waves are legitimately large - a healthy N3 epoch routinely swings 150+ uV.")
        num(g, "artifacts.gradient_threshold_uv_per_ms", "Gradient reject (uV/ms)",
            A.get("gradient_threshold_uv_per_ms", 10.0),
            "Drop epochs with a steeper sample-to-sample jump than this (electrode pops). "
            "Blank to disable.")
        num(g, "artifacts.variance_zscore_threshold", "Variance z",
            A.get("variance_zscore_threshold", 3.0),
            "Reject epochs that are variance outliers. Blank to disable.")
        num(g, "artifacts.muscle_zscore_threshold", "Muscle z",
            A.get("muscle_zscore_threshold", 3.0),
            "Reject epochs with excess high-frequency (muscle) power. This is the most "
            "important one for this project: muscle flattens the 1/f slope in exactly the "
            "direction that would fake an 'excitation' finding. Blank to disable.")
        check(g, "artifacts.zscore_within_stage", "Z-score WITHIN each sleep stage",
              A.get("zscore_within_stage", True),
              "Leave this ON. Sleep stages differ hugely in normal power: a whole-night z-score "
              "would flag most N3 epochs as outliers just for being N3, and would let noisy REM "
              "epochs through. Within-stage asks the only sensible question - is this epoch "
              "unusual FOR THIS STAGE?")

        g = group("Raw-level bad-span scan (before epoching)")
        check(g, "raw_annotation.enabled", "Scan the continuous signal", RA.get("enabled", True),
              "Marks short bad spans BEFORE 30-second epochs are cut, so a one-second electrode "
              "pop doesn't cost a whole epoch. Recommended ON for overnight data.")
        num(g, "raw_annotation.window_sec", "  scan window (s)", RA.get("window_sec", 2.0),
            "Smaller = more sensitive to brief artifacts; larger = more conservative.")
        num(g, "raw_annotation.step_sec", "  scan step (s)", RA.get("step_sec", 1.0),
            "How far the window moves each time. Overlapping steps localise a burst more tightly.")
        num(g, "raw_annotation.max_bad_fraction", "  safety cap (fraction of night)",
            RA.get("max_bad_fraction", 0.5),
            "If the scan would mark more than this fraction of a night bad it is mis-calibrated, "
            "so it is disabled for that recording and reported instead of deleting the study.")

        g = group("Spectrum (FOOOF)")
        num(g, "fooof.freq_range.0", "Fit low (Hz)", fr[0],
            "Bottom of the 1/f fit band. Keep the high-pass filter well below this.")
        num(g, "fooof.freq_range.1", "Fit high (Hz)", fr[1],
            "Top of the fit band. Lower = further from the EMG-dominated frequencies.")
        text(g, "fooof.secondary_freq_range", "Sensitivity band (lo,hi)",
             ",".join(str(x) for x in (self.cfg.get("fooof", "secondary_freq_range") or [])),
             "A SECOND band fitted every run and reported beside the first, so you can see "
             "whether a conclusion depends on the band. Blank to skip.")
        combo(g, "fooof.aperiodic_mode", "Aperiodic mode", ["fixed", "knee"],
              self.cfg.fooof_settings.get("aperiodic_mode", "fixed"),
              "'fixed' = a straight line in log-log; 'knee' = allow a bend, which is worth "
              "checking on sleep data where slow-wave power is high.")

        g = group("Within-night analyses")
        check(g, "analysis.night_sweep", "Sweep the exponent across the night",
              AN.get("night_sweep", True),
              "Tile each stage's clean epochs into consecutive blocks and fit each, so you can "
              "watch the exponent drift from early to late sleep.")
        num(g, "analysis.sweep_block_min", "  block size (min)", AN.get("sweep_block_min", 15.0),
            "Minutes of a stage per sweep block. Smaller = finer trend but noisier blocks.")
        check(g, "analysis.thirds_of_night", "Early / middle / late summary",
              AN.get("thirds_of_night", True),
              "A coarser, better-powered version of the drift question that survives small "
              "stage yields.")
        check(g, "analysis.dose_test", "Dose test (how much sleep is enough)",
              AN.get("dose_test", True),
              "Fit fixed-size blocks of the dose stage and compare them to the whole night.")
        combo(g, "analysis.dose_sampling", "  block sampling", ["both", "first", "spread"],
              AN.get("dose_sampling", "both"),
              "'first' = the earliest sleep (what a short early-night recording gives, but "
              "confounded with time of night). 'spread' = evenly across the night. 'both' runs "
              "each so you can tell the two apart.")
        text(g, "analysis.dose_stage", "  dose stage", AN.get("dose_stage", "N2"),
            "Which stage the dose and reliability analyses use. N2 is usually the only stage "
            "with enough data to answer the question well.")
        check(g, "analysis.reliability_analysis", "Dose / reliability curve",
              AN.get("reliability_analysis", True),
              "Refit at every step of accumulated clean data using all / odd / even epochs. "
              "This is what powers split-half reliability and the settling points.")

        g = group("Advanced - filtering, epoching, performance")
        num(g, "filter.high_pass_hz", "High-pass (Hz)", FL.get("high_pass_hz", 0.3),
            "Removes slow drift. Keep it well below the bottom of the fit band, or the filter "
            "roll-off bends the very part of the spectrum you are measuring.")
        num(g, "filter.notch_freq_hz", "Notch (Hz, blank = off)", FL.get("notch_freq_hz", 60.0),
            "Mains hum: 60 in North America, 50 in Europe/Asia. Harmonics are added automatically.")
        num(g, "epoch.length_sec", "Epoch length (s)", EP.get("length_sec", 30.0),
            "Keep this equal to the scored epoch length so every window carries exactly one "
            "sleep stage.")
        text(g, "edf.channel", "EEG channel (blank = auto)", ED.get("channel") or "",
             "Blank auto-picks: the only channel if the file has one, else the first preferred "
             "EEG name. Set it explicitly if the wrong signal is being analysed.")
        num(g, "performance.resample_hz", "Resample to (Hz, blank = off)",
            self.cfg.get("performance", "resample_hz", 128.0),
            "Nothing above the fit band is used, so downsampling an 8-hour night cuts memory "
            "and runtime substantially with no effect on the exponent.")
        combo(g, "performance.n_jobs", "Parallel workers", ["auto", "1", "2", "3", "4"],
              self.cfg.get("performance", "n_jobs", "auto"),
              "How many nights to process at once. An 8-hour recording is memory-hungry, so "
              "fewer workers is safer than for short files.")

        g = group("Cohort statistics")
        text(g, "stats.primary_stage", "Primary stage", ST.get("primary_stage", "N2"),
             "The stage all single-number summaries default to.")
        text(g, "stats.compare_stages", "Stages to compare",
             ",".join(ST.get("compare_stages") or []),
             "Comma-separated stages entered into the across-stage comparison. Keep to stages "
             "most participants actually have enough of - W and N1 are often too sparse.")
        num(g, "stats.min_clean_minutes", "Min clean minutes per stage",
            ST.get("min_clean_minutes", 5.0),
            "A (night, stage) cell with less clean data than this is excluded from the cohort "
            "statistics. Worth pre-registering.")
        combo(g, "stats.multiple_comparison_correction", "Multiple-comparison correction",
              ["holm", "fdr", "none"], ST.get("multiple_comparison_correction", "holm"),
              "Applied across the biomarker tests and the stage post-hoc tests.")

    # ---- assemble config from settings ----
    def _apply_settings(self):
        cfg = self.cfg

        def setpath(path, value):
            keys = path.split(".")
            node = cfg.data
            for k in keys[:-1]:
                node = node.setdefault(k, {})
            node[keys[-1]] = value

        bad: List[str] = []

        def _f(raw, key):
            """A cleared or mistyped number box must not raise a traceback at the user.

            Collect the offending field names and report them all at once instead - if
            three boxes are wrong, telling the user about one of them at a time is three
            round trips.
            """
            try:
                return float(str(raw).strip())
            except (TypeError, ValueError):
                bad.append(key)
                return None

        for key, (kind, var) in self.vars.items():
            raw = var.get()
            if key.startswith("fooof.freq_range."):
                idx = int(key.split(".")[-1])
                fr = list(cfg.get("fooof", "freq_range", [1, 40]))
                v = _f(raw, key)
                if v is not None:
                    fr[idx] = v
                cfg.data["fooof"]["freq_range"] = fr
                continue
            if key == "fooof.secondary_freq_range":
                parts = [p.strip() for p in str(raw).replace(";", ",").split(",") if p.strip()]
                lo, hi = (_f(parts[0], key), _f(parts[1], key)) if len(parts) == 2 else (None, None)
                cfg.data["fooof"]["secondary_freq_range"] = (
                    [lo, hi] if lo is not None and hi is not None else None)
                continue
            if key in {"hypnogram.stages_to_analyze", "stats.compare_stages"}:
                items = [p.strip().upper() for p in str(raw).replace(";", ",").split(",")
                         if p.strip()]
                setpath(key, items or None)
                continue
            if key == "hypnogram.search_dirs":
                items = [p.strip() for p in str(raw).split(";") if p.strip()]
                setpath(key, items)
                continue
            if key == "edf.channel":
                setpath(key, str(raw).strip() or None)
                continue
            if key == "stats.multiple_comparison_correction":
                setpath(key, None if str(raw) == "none" else str(raw))
                continue
            if kind == "bool":
                setpath(key, bool(raw))
            elif kind == "num":
                if str(raw).strip() == "":
                    setpath(key, None)
                else:
                    v = _f(raw, key)
                    if v is not None:
                        setpath(key, v)
            else:
                setpath(key, raw)

        cfg.data["io"]["input_dir"] = self.input_dir or cfg.get("io", "input_dir")
        cfg.data["io"]["output_dir"] = clean_path(self.output_entry.get()) or self.output_dir
        scoring = [clean_path(x) for x in (self.scoring_entry.get() or "").split(";")]
        cfg.data.setdefault("hypnogram", {})["search_dirs"] = [x for x in scoring if x]
        adrc = clean_path(self.adrc_entry.get())
        cfg.data.setdefault("cohort", {})["adrc_table_csv"] = adrc or None
        # sleep_IDs.csv normally ships inside the same ADRC export folder, so pointing at
        # the folder is enough - the linkage layer finds the crosswalk itself.
        if adrc and not cfg.get("linkage", "sleep_ids_csv"):
            cfg.data.setdefault("linkage", {})["sleep_ids_csv"] = adrc
        if bad:
            raise ValueError(
                "These Settings boxes need a number (or can be left blank where the help "
                "text says so):\n  " + "\n  ".join(sorted(set(bad))) +
                "\n\nFix them on the Settings tab, or press 'Reset to defaults'.")
        cfg.validate()
        return cfg

    # ---- check files (pre-flight) ----
    def _start_check(self):
        """Run the pre-flight check and show the result, without processing anything."""
        if not self.input_dir and not self.input_files:
            messagebox.showwarning("No recordings",
                                   "Please choose a folder of recordings, or individual files.")
            return
        try:
            cfg = self._apply_settings()
        except Exception as exc:
            messagebox.showerror("Invalid settings", str(exc))
            return
        self.check_btn.config(state="disabled", text="Checking…")
        self.run_btn.config(state="disabled")
        self._log_clear()
        files = [Path(f) for f in self.input_files] if self.input_files else None
        threading.Thread(target=self._check_worker, args=(cfg, files), daemon=True).start()

    def _check_worker(self, cfg, files):
        from .preflight import log_report, preflight
        try:
            df = preflight(cfg, files)
            counts = log_report(df)
            out = Path(cfg.output_dir)
            out.mkdir(parents=True, exist_ok=True)
            df.to_csv(out / "preflight.csv", index=False)
            self.log_q.put(f"\nSaved the full report to {out / 'preflight.csv'}")
            self.log_q.put(f"__CHECKED__{counts['fail']}|{counts['warn']}|{counts['n']}")
        except Exception as exc:
            self.log_q.put(f"\nERROR: {exc}")
            self.log_q.put("__CHECKED__-1|0|0")

    def _finish_check(self, payload: str):
        self.check_btn.config(state="normal", text="✓  Check my files first")
        self.run_btn.config(state="normal")
        try:
            fail, warn_n, total = (int(x) for x in payload.split("|"))
        except Exception:
            return
        if fail < 0:
            messagebox.showerror("Check failed", "See the progress log for details.")
        elif fail:
            messagebox.showwarning(
                "Problems found",
                f"{fail} of {total} recording(s) would fail.\n\nThe log lists each one and "
                "why. The most common causes are a missing scoring spreadsheet, or a "
                "spreadsheet whose times don't line up with the recording.\n\nFix those "
                "before running — a full run takes hours.")
        elif warn_n:
            messagebox.showinfo(
                "Mostly fine",
                f"All {total} recording(s) paired, but {warn_n} have warnings. See the log; "
                "they would still run.")
        else:
            messagebox.showinfo("All good",
                                f"All {total} recording(s) found their scoring file and line "
                                "up in time. You can press Run.")

    # ---- run ----
    def _start_run(self):
        if not self.input_dir and not self.input_files:
            messagebox.showwarning("No recordings",
                                   "Please choose a folder of recordings, or individual files.")
            return
        try:
            cfg = self._apply_settings()
        except Exception as exc:
            messagebox.showerror("Invalid settings", str(exc))
            return

        from .batch import output_has_results, timestamped_sibling
        if output_has_results(cfg.output_dir):
            choice = messagebox.askyesnocancel(
                "This folder already has results",
                f"'{cfg.output_dir}' already contains results from a previous run.\n\n"
                "•  Yes  = overwrite them\n"
                "•  No   = keep them and save this run as a new copy\n"
                "•  Cancel = don't run")
            if choice is None:
                return
            if choice is False:
                new = str(timestamped_sibling(cfg.output_dir))
                cfg.data["io"]["output_dir"] = new
                self.output_entry.delete(0, "end")
                self.output_entry.insert(0, new)
                self._log_write(f"Saving this run to a new copy: {new}")

        self.run_btn.config(state="disabled", text="Running…")
        self.check_btn.config(state="disabled")
        for b in (self.open_report_btn, self.open_gallery_btn, self.open_folder_btn,
                  self.export_btn):
            b.config(state="disabled")
        self._log_clear()
        files = [Path(f) for f in self.input_files] if self.input_files else None
        threading.Thread(target=self._run_worker, args=(cfg, files), daemon=True).start()

    def _run_worker(self, cfg, files):
        from .batch import run_batch
        try:
            self.result = run_batch(cfg=cfg, input_files=files)
            self.log_q.put("__DONE__")
        except Exception as exc:
            self.log_q.put(f"\nERROR: {exc}")
            self.log_q.put("__FAILED__")

    # ---- logging bridge ----
    def _attach_logger(self):
        app = self

        class H(logging.Handler):
            def __init__(self):
                super().__init__()
                self._keep = True

            def emit(self, record):
                app.log_q.put(self.format(record))

        h = H()
        h.setFormatter(logging.Formatter("%(message)s"))
        lg = get_logger()
        lg.setLevel(logging.INFO)
        lg.addHandler(h)

    def _poll_log(self):
        try:
            while True:
                msg = self.log_q.get_nowait()
                if msg == "__DONE__":
                    self._finish(ok=True)
                elif msg == "__FAILED__":
                    self._finish(ok=False)
                elif msg.startswith("__CHECKED__"):
                    self._finish_check(msg[len("__CHECKED__"):])
                else:
                    self._log_write(msg)
        except queue.Empty:
            pass
        self.root.after(150, self._poll_log)

    def _finish(self, ok: bool):
        self.run_btn.config(state="normal", text="▶  Run pipeline")
        self.check_btn.config(state="normal")
        if ok:
            self._log_write("\n✓ Done.")
            for b in (self.open_report_btn, self.open_gallery_btn, self.open_folder_btn,
                      self.export_btn):
                b.config(state="normal")
            self._open_report()
        else:
            messagebox.showerror("Pipeline failed", "See the progress log for details.")

    def _log_clear(self):
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.config(state="disabled")

    def _log_write(self, msg: str):
        self.log.config(state="normal")
        self.log.insert("end", msg + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    # ---- open results ----
    def _out(self, name):
        outputs = self.result or {}
        p = outputs.get(name)
        if p and Path(p).exists():
            return p
        base = Path(self.output_entry.get() or self.output_dir)
        cand = base / {"cohort_report": "cohort_report.html",
                       "gallery": "gallery.html"}.get(name, "")
        return str(cand) if cand.exists() else None

    def _open_report(self):
        p = self._out("cohort_report")
        if p:
            webbrowser.open(Path(p).as_uri())

    def _open_gallery(self):
        p = self._out("gallery")
        if p:
            webbrowser.open(Path(p).as_uri())

    def _open_folder(self):
        base = self.output_entry.get() or self.output_dir
        if os.path.isdir(base):
            if os.name == "nt":
                os.startfile(base)              # noqa: S606
            else:
                import subprocess
                subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", base])

    def _export_share(self):
        from .reporting import export as EX
        base = self.output_entry.get() or self.output_dir
        try:
            paths = EX.export_all(base)
        except Exception as exc:
            messagebox.showerror("Export failed", str(exc))
            return
        made = "\n".join(f"• {Path(v).name}" for v in paths.values()) or "(nothing to export)"
        messagebox.showinfo("Exported for sharing",
                            f"Created in the results folder:\n\n{made}\n\n"
                            "The .zip bundles everything; figures.pdf is ready for slides; the "
                            "*_standalone.html files are single portable files you can email.")
        self._open_folder()


def main(config_path: Optional[str] = None) -> int:
    root = TkinterDnD.Tk() if _HAS_DND else tk.Tk()
    App(root, config_path)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
