# operators

内置 ParserSpec 由 `packages/operator_sdk` 提供并在启动时幂等写入 PostgreSQL 注册表；本目录可
保存人工审核或离线评测产物，不存放生产密钥或模型凭据。版本一经注册不可修改，激活前必须通过
规格内自测；不同解析器的匹配范围重叠时拒绝激活。
