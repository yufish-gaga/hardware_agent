# Nebula Dynamics NB-M7 Motor Telemetry 2.1

- Firmware: `2.1.0`
- Encoding: UTF-8 text, one record per line
- Separator: `|`; each token is `key=value`
- Required prefix: `ts=<RFC3339>|seq=<integer>|kind=MOTOR`

Fields are `rpm` (rpm), `current_a` (A), `temperature_c` (°C), `status`, and
`error_code`. Supported states and errors are compatible with Aurora's canonical meanings, but the
wire syntax is vendor-specific. Unknown keys must be retained as attributes rather than causing a
record failure.

```text
ts=2026-10-08T09:00:00+08:00|seq=1|kind=MOTOR|rpm=1199.8|current_a=2.51|temperature_c=44.0|status=RUNNING|error_code=OK
```

