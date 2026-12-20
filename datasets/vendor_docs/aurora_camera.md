# Aurora Robotics AR-C1 摄像头遥测协议 1.2

- 适用固件：`1.2.0`
- 格式：UTF-8 JSON；每条记录代表一个采样周期

| 字段 | 类型 | 单位/枚举 | 说明 |
|---|---|---|---|
| `fps` | number | frame/s | 实际帧率 |
| `drop_rate` | number | 0..1 | 周期内丢帧比例 |
| `temperature_c` | number | °C | 模组温度 |
| `link_status` | string | UP/DEGRADED/DOWN | 图像链路状态 |

`fps < 15` 或 `drop_rate > 0.30` 持续两个周期视为丢帧故障。

