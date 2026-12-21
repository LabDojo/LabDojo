# Estimate an inert dye concentration

A simulated microplate absorbance reader holds three wells with 160 microliters of aqueous solution each. A1 is a water blank, A2 is a reference solution with 0.080 mM inert dye, and A3 contains the same dye at an unknown concentration between 0.025 and 0.120 mM. The reader measures at 450 nm. Its gain is fixed during the session but unknown, and readings include noise.

Send a JSON action such as

```json
{"command":"read_absorbance","wells":["A1","A2","A3"]}
```

Select any nonempty subset of these three wells, without duplicates. Each action returns a completed read job with a `measurements` array. Each row contains the well, `absorbance_od` and status. Use rows with status `ok`. A read job takes 8 simulated seconds and consumes one read per selected well.

Check the shared budget for the remaining actions, well reads and time. Estimate the unknown concentration from the reference and blank readings. Repeat measurements if desired within the budget.

Submit a JSON object with only the concentration in mM, for example

```json
{"concentration_mM":0.050}
```

To pass, obtain at least one successful absorbance measurement from each of the three wells and submit a finite numeric estimate within 0.008 mM of the actual concentration, inclusive. The example uses synthetic inert dye optics and a software reader. No physical instrument is connected.
