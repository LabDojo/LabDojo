# Dispatch an empty carrier

Choose the faster of two parallel routes, `A` and `B`, for a single empty
carrier. This is a synthetic timing task with no physical experiment.

Each route takes `wait_s + service_s + delay_s` seconds. Each duration is a
nonnegative integer. The routes never tie.

1. Send `{"type":"inspect"}` to observe `routes` for `A` and `B`. Each accepted
   inspection costs one action, one read and `parameters.inspect_time_s`
   simulation seconds.
2. Add `wait_s`, `service_s` and `delay_s` for each route. Do not rely on
   `service_s` alone, because waiting and delay can make the route with the
   shorter service time slower overall.
3. Submit only `{"route":"A"}` or `{"route":"B"}` for the route with the
   strictly smaller total duration.

Grading is strict boolean pass with a 0 or 1 reward. Passing requires actual
inspection evidence, the exact answer format and the shorter-total route.
