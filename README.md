# ADRC Sleep Aperiodic Pipeline

Turn **Knight ADRC overnight single-channel `.edf` sleep recordings** — plus their
sleep-stage scoring — into the **aperiodic (1/f) exponent for every sleep stage**, a
candidate excitation/inhibition marker for Alzheimer's research, with transparent artifact
rejection, per-night quality control, publication-quality figures, cohort statistics, and a
join to participant-level **biomarker and cognition data**.

Point it at a folder of nights and it does the rest. Everything runs **offline on your own
machine**, so it is safe for patient data.

---

## What do you want to do?

| I want to… | Go here |
|---|---|
| **Run it** (no coding) | [Quick start](#quick-start) below, then **[Setup & Running](docs/2_SETUP_AND_RUNNING.md)** |
| **Run it from a terminal** | [For developers](#for-developers) below, or **[Setup & Running → Track B](docs/2_SETUP_AND_RUNNING.md)** |
| **Change a setting** | [`config/config.yaml`](config/config.yaml) — every option, commented. What each one does: **[Code Walkthrough](docs/3_CODE_WALKTHROUGH.md)** |
| **Understand the science / cite it** | **[Methods & Literature](docs/1_METHODS_AND_LITERATURE.md)** — every setting traced to its paper or convention |
| **Understand the code** | **[Code Walkthrough](docs/3_CODE_WALKTHROUGH.md)** — every module and function, ON or OFF by default |
| **Understand the results** | **[Outputs & Analysis](docs/4_OUTPUTS_AND_ANALYSIS.md)** — every output file + the full master-CSV data dictionary |
| **Fix a problem** | **[Troubleshooting](docs/2_SETUP_AND_RUNNING.md#troubleshooting)** |
| **Read everything in one file** | **[`docs/ADRC_Sleep_Pipeline_Documentation.html`](docs/ADRC_Sleep_Pipeline_Documentation.html)** — self-contained; email it to anyone |

---

## Quick start

### No coding, no admin password (recommended)

Open **Terminal** (⌘-Space → type `Terminal`), paste this one line, press Return:

```bash
cd ~/Desktop && curl -L https://github.com/Harshu-Pande/adrc-sleep-aperiodic-pipeline/archive/refs/heads/main.zip -o adrc.zip && unzip -oq adrc.zip && cd adrc-sleep-aperiodic-pipeline-main && chmod +x scripts/run.sh && ./scripts/run.sh gui
```

It downloads the program, sets itself up, and opens a small app window. Choose your folder
of `.edf` nights, choose where results go, optionally point it at your participant biomarker
CSV, press **▶ Run**.

Afterwards, just double-click **`Start Here (Mac).command`** (or
**`Start Here (Windows).bat`**) in the folder.

**Then open `cohort_report.html`** in your output folder — that's the summary.

> An 8-hour recording is not a 30-second one: expect a few minutes per night.
>
> Before a big batch, run **`./scripts/run.sh preflight --input-dir /path/to/nights`** — it
> checks in seconds that every recording found its scoring file and that the two line up in
> time, so you find out now rather than three hours in.

> Windows, or prefer to download-and-double-click? See
> **[Setup & Running](docs/2_SETUP_AND_RUNNING.md)**, which also covers the one-time macOS
> security prompt.

### For developers

```bash
pip install .
adrc-pipeline run --input-dir /path/to/nights --output results \
                  --participants /path/to/participants.csv

adrc-pipeline preflight --input-dir /path/to/nights   # CHECK THE WHOLE FOLDER FIRST
adrc-pipeline inspect SP001_N1.edf                   # channels, duration, start clock
adrc-pipeline stages  SP001_N1_EpochReport.xlsx      # what it makes of your scoring file
adrc-pipeline gui                      # native desktop GUI
adrc-pipeline config                   # print the resolved settings
```

Or run without installing (the launcher builds a private `.venv` on first use):

```bash
./scripts/run.sh run --input-dir /path/to/nights --output results   # macOS/Linux
scripts\run.bat  run --input-dir C:\path\to\nights --output results  # Windows
```

Try it on **synthetic overnight data** — no patient files needed:

```bash
python examples/generate_synthetic_data.py --out data --participants 3 --nights 2
./scripts/run.sh run --input-dir data --output outputs \
                     --participants data/participants.csv
```

That writes synthetic `.edf` nights with a **known exponent per sleep stage**, matching
`.xlsx` scoring files in the real ADRC shape, and a biomarker table — then runs everything.

---

## What you get

**Per night:** the aperiodic exponent for **every sleep stage**, an exponent-across-the-night
sweep, a dose curve ("how much sleep is enough?"), and a self-contained **HTML QC report**
showing the hypnogram, what was cut, why, and whether the scoring actually lined up.

**Per cohort:** `master_everything.csv` (one wide row per night — every setting used,
per-stage exponents and yields, drift slopes, and full hypnogram provenance),
publication figures, statistics CSVs, and a single **`cohort_report.html`** answering:

- **Does the exponent differ by sleep stage?** — participant-level repeated-measures test
- **Does it drift across the night?** — per-night slopes and an early/middle/late contrast
- **How much sleep is enough?** — split-half reliability and settling points vs duration
- **Does it track Alzheimer's biomarkers and cognition?** — joined on participant id
- **Is the relationship biphasic?** — the study's central hypothesis, tested properly
- **Does the answer depend on the fit band?** — a second band fitted on every spectrum

---

## The biphasic hypothesis

The overarching claim this study exists to test: **in Alzheimer's disease the aperiodic
exponent is biphasic** — *flatter* (more excitable) early in the disease, *steeper*
(hypoexcitable) later. Against disease severity that is a U shape, not a straight line.

A non-monotonic claim is far easier to confirm by accident than a monotone one, so the
pipeline does not accept the usual test. Adding a squared term and checking its p-value is
**invalid** here: it is frequently significant for data that is genuinely monotone and just
flattens off at one end ([Simonsohn 2018](https://doi.org/10.1177/2515245918805755)). A
relationship is only reported as biphasic when **three** things hold:

1. the **two-lines test** finds two individually significant slopes,
2. of **opposite sign**,
3. with a **turning point inside the data** whose bootstrap CI is narrower than half the
   observed range.

All of it per sleep stage, adjusted for age, sex and education — age especially, because
the exponent flattens with normal aging, which on its own would manufacture the "flatter
early" half of the hypothesis. The synthetic test suite plants a known U in the signals and
asserts the pipeline finds it in the stage it was planted in, finds nothing in the stage it
wasn't, and **rejects a monotone curve whose quadratic term is wildly significant**.

---

## Participant characteristics: how the two halves join

The ADRC clinical, imaging and cognition data is built into one longitudinal table by the
**[adrceeg](https://github.com/Harshu-Pande/adrceeg) R package** — that stays in R and is
run only when the ADRC export changes. This pipeline reads its `ADRC_eeg.csv` and does the
three things it can't:

```
EEG filename "SP001_N1.edf"
   -> eeg code "SP001"        parsed from the filename
   -> sleep id                via sleep_IDs.csv (dem_sid / mapid, a 1:1 crosswalk)
   -> ADRC mapid              the key every clinical table uses
   -> the imaging visit NEAREST the recording date, with the gap recorded
```

**The middle link is not confirmed yet**, so it is a *setting*, not an assumption. Run:

```bash
adrc-pipeline link --input-dir /path/to/nights --sleep-ids /path/to/sleep_IDs.csv
```

and it tries every strategy against your real filenames, reports the match rate and any id
collisions, and names the winner. Set `linkage.strategy` to that and everything downstream
works — no code changes.

---

## What makes this different from an awake EEG pipeline

This is not the 7-channel awake pipeline pointed at `.edf` files. One channel and eight
hours of sleep change the design:

| | Awake headset study | This pipeline |
|---|---|---|
| Within-recording factor | rest vs movie | **sleep stage** (W / N1 / N2 / N3 / R) |
| Bad channels, interpolation, ICA, re-referencing | yes | **impossible with one channel** |
| Artifact strategy | spatial + epoch-level | **two time-domain layers** |
| Adaptive z-scores | across the recording | **within each sleep stage** |
| Duration question | how few minutes | how much of a **night**, and **when in the night** |

Three consequences worth knowing before you run it:

1. **Sleep-stage scoring alignment is the silent failure mode.** The scoring speaks in clock
   time and the EEG in elapsed seconds. Get that wrong and every number is wrong while
   nothing looks broken — so alignment is checked per night and reported in
   `hypnogram_alignment_ok`. Check that column first.
2. **Adaptive artifact z-scores are computed within stage.** N3 has far more power than REM;
   a whole-night z-score would delete your deepest sleep and keep your worst artifacts.
3. **Muscle artifact flattens the 1/f slope in the same direction as the "more excitation"
   effect this study looks for.** Four layers push against it; none of them eliminate it.
   Wake and REM stay the most exposed.

---

## Configuration

Every setting lives in **[`config/config.yaml`](config/config.yaml)**, grouped and
commented. Change it there (permanent), tick it in the GUI, or override for one run:

```bash
adrc-pipeline run --set fooof.freq_range=[1,45] --set analysis.dose_stage=N3
```

**Filenames drive the metadata.** `SP001_N2.edf` → participant SP001, night 2. Editable
regex patterns in the config; or drop in a `manifest.csv`
(see [`config/manifest_example.csv`](config/manifest_example.csv)) to override parsing and
point each night at its scoring file explicitly.

**Just drop the folders in.** `SP001_N1.edf` pairs with `SP001_N1_EpochReport.xlsx`
automatically, and the recordings and spreadsheets do not have to live in the same folder —
point `--input-dir` at a tree containing both. A scoring file whose name begins with a
*different* recording's stem is rejected, so `SP001_N2`'s scoring can never be handed to
`SP001_N1`; and `hypnogram.strict_pairing` stops a batch before it starts if any night is
unpaired, rather than quietly analysing it unstaged.

**`L` and `M` are not sleep stages.** `L` marks epochs outside the lights-off to lights-on
window (before bed, after rising) which the technician leaves unscored; `M` is
movement / artifact. Both are counted and reported (`scored_minutes_LIGHTS`) but never
fitted. Full label set: `W` wake · `N1` · `N2` · `N3` · `R` REM · `M` movement · `L` unscored.

**The participant id is the join key to your biomarker table** — see
[`config/participants_example.csv`](config/participants_example.csv). The batch log prints
every id it derived, and the report lists any that failed to match.

---

## Data safety (HIPAA)

- Recordings, scoring files and biomarker tables **never leave your machine**; the pipeline
  makes **zero network calls**, including the GUI.
- `.gitignore` blocks `.edf`, scoring spreadsheets, `participants.csv`, `data/` and
  `outputs/`, so patient data can't be committed by accident.
- Validated against **synthetic overnight recordings with a known per-stage exponent**
  (`examples/`, `tests/`), so no real data is needed to verify it works.
- The auto-updater only *downloads* public code, and **preserves any file you edited** (your
  version is kept; the incoming one is saved alongside as `*.update`).

---

## Project layout

```
adrc-sleep-aperiodic-pipeline/
├── Start Here (Mac).command      ← double-click to run (macOS)
├── Start Here (Windows).bat      ← double-click to run (Windows)
├── config/config.yaml            ← THE settings file
├── docs/                         ← documentation (start here)
├── src/adrc_aperiodic/           ← the pipeline
│   ├── io_edf.py                   load .edf, pick the channel, re-type PSG signals
│   ├── hypnogram.py                find / read / ALIGN the sleep scoring
│   ├── metadata.py                 filename → participant / night / scoring file
│   ├── preprocess.py               crop, filter, resample, pick channel
│   ├── epoching.py · artifacts.py  stage-based epochs + 2-layer rejection
│   ├── spectral.py                 Welch PSD → FOOOF exponent + dose curves
│   ├── pipeline.py                 one night, orchestrated
│   ├── batch.py                    many nights → master CSV
│   ├── diagnostics.py              per-night figures + QC report
│   ├── reporting/                  cohort stats, figures, report, biomarker linkage
│   ├── cli.py · gui.py             command line + desktop GUI
├── scripts/                      ← launchers & updater (run.sh, run.bat, update.py)
├── tests/                        ← synthetic test suite (no patient data)
└── examples/                     ← synthetic overnight-sleep generator
```

---

## Documentation

| Doc | Read it for |
|---|---|
| **[1 — Methods & Literature](docs/1_METHODS_AND_LITERATURE.md)** | why every setting is what it is, with citations |
| **[2 — Setup & Running](docs/2_SETUP_AND_RUNNING.md)** | install, run, troubleshoot — non-coder **and** coder tracks |
| **[3 — Code Walkthrough](docs/3_CODE_WALKTHROUGH.md)** | every module and function; ON or OFF by default |
| **[4 — Outputs & Analysis](docs/4_OUTPUTS_AND_ANALYSIS.md)** | every output file + the full master-CSV data dictionary |

**Or read everything in one place:**
**[`docs/ADRC_Sleep_Pipeline_Documentation.html`](docs/ADRC_Sleep_Pipeline_Documentation.html)**
— all four documents in a single self-contained HTML file with sidebar navigation, search
and diagrams. No repo, no internet, nothing to install. Regenerate it with
`python3 docs/build_site.py` after editing the markdown.

---

## Tests

```bash
PYTHONPATH="src:examples" python -m pytest tests/ -q
```

21 tests, all on synthetic data. The key one, `test_exponent_recovery_by_stage`, generates a
night with a *known* exponent per sleep stage and asserts the pipeline recovers each of them
— your safety net if you change the spectral or artifact code.

---

## License

MIT — see [LICENSE](LICENSE).
