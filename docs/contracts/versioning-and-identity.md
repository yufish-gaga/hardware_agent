# 消息版本、设备身份与算子匹配契约

## 消息版本

所有跨组件模型包含 `schema_version`，格式为 `major.minor`。消费者只接受相同 major、且不高于
自身实现的 minor。破坏性字段调整提升 major；新增可选字段提升 minor。

## 设备身份

业务身份由 `tenant_id + robot_id + component_id` 确定。厂商解析上下文由
`tenant_id + vendor + hardware_type + model + firmware` 确定。所有 ID 只允许字母、数字、
下划线、点、冒号和短横线，避免跨存储层转义差异。

## 算子匹配键

`OperatorMatchKey` 固定包含 `tenant_id`、`vendor`、`hardware_type`、`model`、`firmware`。
首版按精确身份选择后，再由 ParserSpec 的固件兼容范围做验证；找不到或不兼容时返回稳定错误码，
不得静默选择“最接近”的算子。

