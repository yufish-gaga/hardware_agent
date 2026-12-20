import asyncio

from robolog_sentinel_control_api.routes import dashboard


def test_week8_dashboard_exposes_demo_workflows_without_unsafe_html_injection() -> None:
    async def scenario() -> None:
        page = await dashboard()
        body = bytes(page.body).decode()

        assert page.status_code == 200
        assert "Week 8 · Operations Console" in body
        assert 'id="incidentSearch"' in body
        assert 'id="severityFilter"' in body
        assert 'id="hardwareFilter"' in body
        assert 'id="autoRefresh"' in body
        assert "/v1/incidents/${encodeURIComponent(id)}/evidence" in body
        assert "/feedback" in body
        assert "候选事件时间线" in body
        assert "决策血缘" in body
        assert "textContent" in body
        assert "innerHTML" not in body

    asyncio.run(scenario())
