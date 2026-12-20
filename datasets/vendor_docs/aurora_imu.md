# Aurora Robotics AR-I1 IMU 日志协议 1.2

- 适用固件：`1.2.0`
- 格式：UTF-8 JSON；时间和序号语义与 AR-M1 一致

| 字段 | 类型 | 单位/枚举 | 说明 |
|---|---|---|---|
| `accel_x_mps2` / `accel_y_mps2` / `accel_z_mps2` | number | m/s² | 三轴加速度 |
| `gyro_z_rps` | number | rad/s | Z 轴角速度 |
| `drift_bias` | number | m/s² | 在线零偏估计 |
| `status` | string | OK/DRIFT/IMPACT/VIBRATION | 设备状态 |

当 `drift_bias >= 0.4` 时报告漂移；短时间加速度绝对值超过 12 m/s² 时报告冲击。

