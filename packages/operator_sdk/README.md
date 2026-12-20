# operator_sdk

Week 3 已实现 ParserSpec 白名单解释器：支持受限 JSONPath/正则/字面量提取、类型转换、
scale/offset/大小写/枚举变换、字段校验、自测和固定日志新旧版本对比。`builtins.py` 提供
Aurora 与 Nebula 的已审核演示规格；版本生命周期持久化在 control API 的 PostgreSQL 注册表。
