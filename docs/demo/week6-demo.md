# Week 6 三分钟 Demo

## 0:00～0:30 一键启动

运行 `docker compose up --build`，打开 `http://localhost:8000/`。说明 API、Worker 和 PostgreSQL
由同一条 Compose 命令启动，控制台不需要额外构建。

## 0:30～1:10 算子控制面

在 `/docs` 上传 Vendor B 文档并启动 Agent A。展示字段证据、自测报告和 `review_required`
状态；人工批准后，再单独激活版本，强调 Agent 本身没有发布权限。

## 1:10～2:10 数据面与证据链

提交正常日志和跨部件故障日志。回到控制台观察标准日志、候选事件数和单个 critical Incident，
展开事故查看 motor、IMU、camera 的 CandidateEvent 与 CanonicalLog。断开模型配置后再次提交，
展示规则降级仍能产生证据化 Incident。

## 2:10～3:00 固定评测

运行 `make eval-replay`，打开生成的 `eval-summary.md`。依次说明数据集版本和 SHA-256、实际机器
环境、10 万条回放吞吐、非 LLM P95、解析率、字段准确率、检测 F1、跨部件合并率和模型成本。
最后强调内存回放指标不冒充 HTTP/PostgreSQL 端到端压测，失败样例也保留在 JSON 报告中。
