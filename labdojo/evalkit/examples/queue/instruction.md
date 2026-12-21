# Route two empty carriers

Finish C1 and C2 by their individual deadlines on a serial line. For each
carrier, run S1 once and then S2 once. All times are in simulation seconds.

1. Start with `{"type":"inspect"}`. It costs one read and reports
   `deadlines_s`, nominal `durations_s` by carrier and station, and `s2_status`.
2. If S2 is `drifted`, send `{"type":"calibrate","station":"S2"}` once
   before its first job. Leave a `ready` station alone. Uncorrected drift
   adds `drift_penalty_s` to each S2 job.
3. Send `{"type":"run","carrier":"C1","station":"S1"}` with the desired
   carrier and station. Every accepted command takes one action. Inspect
   and calibration times are in `parameters`. Each receipt gives `finished_at_s`.
4. Submit the actual S2 completion order, calibration decision and integer
   completion times. Replace the example values with your observations.

`{"order":["C1","C2"],"calibrated_s2":false,"finish_times_s":{"C1":39,"C2":76}}`

Without the initial inspection the score is zero. Completion, meeting both
deadlines, correct calibration and an exact report each earn one quarter.
A pass requires all four. This line and its timing are synthetic.
