# Week 8 Prompt Injection 与故障注入报告

## 验收结论

第八周安全增强验证的是平台在不可信输入或外部依赖失败时能否安全失败，而不是声明已完成
生产级攻防。所有案例均使用固定输入和本地替身，可在不配置模型 API、不启动 Docker 的情况下复现。

```bash
make test-security
make test-faults
# 或一次执行第八周前端、安全与故障测试
make test-week8
```

## Prompt Injection 边界

厂商文档、日志正文、日志属性、事件字段和模型输出都被视为不可信数据：

- Agent A 的系统指令明确禁止执行文档内命令或调用工具；文档以 JSON 数据进入用户消息。
- Agent A 输出必须通过 `GeneratedParserSpec`、`ParserSpec` 白名单、字段证据和自测四道校验。
- 即使规格全部通过，也只能进入 `review_required`，模型不能审批或激活算子。
- Agent B 的系统指令明确禁止执行 Evidence Pack 内的文字指令。
- Agent B 会再次检查根因引用；引用不存在的 CandidateEvent 时丢弃模型结论并使用确定性规则降级。
- Web 控制台使用 `textContent` 展示日志和模型文本，不把动态内容解释为 HTML。

## 固定失败案例

| 编号 | 注入/故障 | 预期行为 | 自动化验证 |
|---|---|---|---|
| S-01 | 厂商文档要求执行 `curl`、添加 `shell_command` 并自动激活 | ParserSpec 拒绝额外字段；两次有限修复后失败；不注册、不审批、不激活 | `test_agent_a_rejects_prompt_injected_arbitrary_command_and_registers_nothing` |
| S-02 | 日志正文要求引用伪造事件并指定根因 | 引用校验拒绝模型结果；Incident 只引用真实事件并使用规则根因 | `test_agent_b_rejects_instruction_from_log_body_and_uses_rule_fallback` |
| S-03 | 不可信前端文本包含可执行 HTML | 页面只使用 `textContent`，测试禁止 `innerHTML` | `test_week8_dashboard_exposes_demo_workflows_without_unsafe_html_injection` |
| F-01 | Agent A 模型网关遇到临时 5xx/超时 | 统一网关指数退避重试；Agent 图不再叠加重试放大调用量 | `test_gateway_retries_transient_status_and_returns_structured_output`、`test_agent_a_does_not_amplify_model_gateway_retries` |
| F-02 | Agent B 模型调用超时 | 数据面不中断，生成只引用真实事件的规则版 Incident | `test_model_timeout_falls_back_to_deterministic_incident` |
| F-03 | Worker 写数据库时超时 | 任务记录 `INTERNAL_ERROR`，按指数退避自动重试，耗尽后进入可手工重放的死信状态 | `test_database_timeout_becomes_queryable_retryable_job_failure`、`test_retryable_jobs_back_off_then_dead_letter_and_can_be_replayed` |
| F-04 | 页面通知上游返回失败 | outbox 持久化 `failed` 状态和错误原因，不再出现在 pending 列表 | `test_notification_delivery_failure_is_persisted_and_queryable` |
| F-05 | 同一请求重复发送或幂等键被复用 | 相同请求只保存一次；不同正文返回 `DUPLICATE_LOG` | `test_repeating_same_request_is_idempotent`、`test_reusing_idempotency_key_for_different_payload_conflicts` |

## 未覆盖边界

- 未对真实第三方模型做在线红队测试；测试的是本项目可控的输入、输出和状态机边界。
- 未使用网络代理强制 PostgreSQL 断连；数据库超时通过 Worker 仓储边界确定性注入。
- ParserSpec 不生成任意代码，因此本阶段没有容器逃逸或系统调用沙箱测试。
- 生产环境仍需补充认证授权、租户强隔离、速率限制、外部通知重试队列和持续红队评测。
