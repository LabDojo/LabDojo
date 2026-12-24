The dye plate is ready in the reader. Measure A1 (blank), A2 and A3 twice at 450 nm.
Each `{"command":"read_absorbance"}` reads all three wells in one job. Only the two
read jobs count toward simulated time. The plate was prepared before the trial.

Submit `{"net_od":number}` with the mean of A3 minus A1 across both jobs.
Both completed jobs are required. The allowed absolute error is 0.0001 OD.
