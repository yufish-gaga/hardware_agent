# Nebula Dynamics NB-C7 Camera Telemetry 2.1

Records use pipe-delimited UTF-8 `key=value` tokens. Required prefix:
`ts=<RFC3339>|seq=<integer>|kind=CAMERA`.

Payload keys are `fps`, `drop_rate`, `temperature_c`, and `link_status`. `drop_rate` is a ratio in
the closed interval `[0, 1]`. `link_status` is one of `UP`, `DEGRADED`, or `DOWN`. Firmware 2.1.0
is the only supported release in the Week 1 fixture.

