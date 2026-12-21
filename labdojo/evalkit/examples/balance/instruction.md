# Diagnose a balance offset

This synthetic balance holds a reference weight. Its mass in milligrams is
`parameters.weight_mg`. The display adds a fixed offset of -1, 0 or +1 mg.

Send `{"command":"weigh"}` at least once. Each measurement costs one action,
one read and two simulation seconds. Inspect the shared budget for the limits.

Submit only `{"offset_mg":0}`, replacing zero with the signed integer difference
between `reading_mg` and the reference mass. A correct answer needs an accepted
measurement, even when the display reads exactly the expected value.
