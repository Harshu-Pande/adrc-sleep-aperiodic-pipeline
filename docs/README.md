# Documentation

**The easiest way to read all of this: open
[`ADRC_Sleep_Pipeline_Documentation.html`](ADRC_Sleep_Pipeline_Documentation.html) in any
browser.** It contains everything below in one file — searchable, with diagrams, and
completely self-contained (no internet, no other files, nothing to install). You can email
that single file to anyone.

Prefer plain text or reading on GitHub? The same content lives in these four documents:

| # | Document | Read it for |
|---|---|---|
| 1 | [Methods & Literature](1_METHODS_AND_LITERATURE.md) | Why every setting is what it is, with the papers behind each one. Why sleep changes the design, the within-stage z-score rule, the EMG caveat, and what this study can and cannot support. |
| 2 | [Setup & Running](2_SETUP_AND_RUNNING.md) | Installing and running it — **Track A** needs no coding, **Track B** is for whoever maintains the code. Includes the full troubleshooting list. |
| 3 | [Code Walkthrough](3_CODE_WALKTHROUGH.md) | Every module and function: what it does, why, and whether it is **ON or OFF by default**. |
| 4 | [Outputs & Analysis](4_OUTPUTS_AND_ANALYSIS.md) | Every output file, every cohort analysis, and the complete `master_everything.csv` data dictionary. |

---

### Common questions → where to look

| Question | Go to |
|---|---|
| How do I just run this? | 2 → *Track A* |
| My scoring file won't load / doesn't line up | 2 → *Troubleshooting* |
| Why 200 µV and not 100? Why 0.3 Hz? | 1 → *Acquisition & preprocessing settings* |
| Why are the z-scores computed per sleep stage? | 1 → §1.4 (the most important sleep-specific decision) |
| What does this setting do? | 3 (grouped by module) |
| What is this column in the CSV? | 4 → *data dictionary* |
| Why did this night lose so many epochs? | 4 → §4.2 D, then 2 → *Troubleshooting* |
| Is this measuring E/I balance? | 1 → §1.1 (short answer: putative, and debated) |
| How much of a night do we need? | 1 → §1.10 and 4 → *How much sleep is enough* |
| How do I attach my biomarker data? | 2 → *A4*, then 4 → *Biomarkers & cognition* |

---

### Notes

- **`build_site.py`** regenerates the single-file HTML from the four markdown documents:
  ```bash
  python3 docs/build_site.py
  ```
  Edit the markdown, re-run that, and the HTML updates. Don't hand-edit the HTML.
- Any numbers used as worked examples come from **synthetic demo data** — they are there to
  show how to read each output. **Your runs will differ.**
