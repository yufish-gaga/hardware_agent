# Nebula Dynamics NB-I7 IMU Telemetry 2.1

Records use pipe-delimited UTF-8 `key=value` tokens. Required prefix:
`ts=<RFC3339>|seq=<integer>|kind=IMU`.

Payload keys: `accel_x_mps2`, `accel_y_mps2`, `accel_z_mps2`, `gyro_z_rps`, `drift_bias`,
and `status`. Valid status values are `OK`, `DRIFT`, `IMPACT`, and `VIBRATION`. Firmware 2.1.0
reports SI units; older 2.0 firmware is not compatible with this document.

