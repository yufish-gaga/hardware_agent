# Aurora Robotics AR-M1 电机日志协议 1.2

- 适用固件：`1.2.0`（同一 1.x 主版本向后兼容）
- 传输格式：UTF-8 JSON 对象
- 时间字段：`timestamp`，RFC 3339，必须包含时区
- 序号字段：`sequence`，设备启动后单调递增

| 字段 | 类型 | 单位/枚举 | 说明 |
|---|---|---|---|
| `rpm` | number | rpm | 电机转速 |
| `current_a` | number | A | 相电流 |
| `temperature_c` | number | °C | 绕组温度 |
| `status` | string | RUNNING/STALLED/DERATED | 工作状态 |
| `error_code` | string | OK/E_STALL/E_OVERHEAT | 错误码 |

`E_STALL` 表示堵转，通常伴随转速低于 50 rpm 且电流高于 10 A；`E_OVERHEAT`
表示温度保护，建议将告警级别设为 error。

```json
{"timestamp":"2026-10-08T09:00:00+08:00","sequence":1,"device_type":"motor","rpm":1201.2,"current_a":2.48,"temperature_c":44.1,"status":"RUNNING","error_code":"OK"}
```

