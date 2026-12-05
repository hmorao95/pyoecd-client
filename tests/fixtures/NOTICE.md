# Test fixtures: source and terms

**Source.** Except where noted below, these files are answers of the OECD
Data Explorer API (https://sdmx.oecd.org/public/rest), saved on 5 December
2026:

- `dataflows_stubs.xml`: `dataflow/all?detail=allstubs`, **trimmed** to six
  dataflows.
- `structure_cli.xml`: `dataflow/OECD.SDD.STES/DSD_STES@DF_CLI/latest?references=all`,
  **trimmed**: the category scheme and categorisations, the dataflow's
  annotations and description, and the per-code annotations are removed;
  most code lists and the constraints' code lists are cut to a few codes.
- `constraint_cli.xml`: `contentconstraint/OECD.SDD.STES/CR_A_DSD_STES@DF_CLI`,
  whole.
- `cli_monthly.csv` and `cli_monthly_codes.csv`: the composite leading
  indicator for the United States and Germany from June 2026
  (`format=csvfilewithlabels` and `format=csvfile`), whole.
- `no_records.txt`, `not_enough_keys.txt`, `no_dataflow.txt`: three error
  answers, whole.

**Adapted files.** `cli_revised.csv` is `cli_monthly.csv` with one value
changed and one month added, to test revisions. `cli_mixed.csv` uses the same
layout with made-up quarterly and annual rows, units and multipliers; its
values are not OECD statistics.

**Terms.** OECD data may be extracted, copied, adapted and distributed for
any purpose, with credit, under the OECD's Terms and Conditions
(https://www.oecd.org/en/about/terms-conditions.html, section 3 "Data").
Credit: OECD (2026), Composite leading indicators (DSD_STES@DF_CLI), OECD
Data Explorer, https://data-explorer.oecd.org/ (accessed on 5 December 2026).
These files are not covered by the MIT License of the code, and anyone
reusing them must keep this acknowledgment.
