"""录制安全审计从流式输出检查、请求定位到风险和正常样本回归的业务流程。"""

from collections.abc import Callable

from playwright.sync_api import Page, expect


def run(page: Page, shot: Callable[[str], None]) -> None:
    """操作已登录的 Page，通过 shot(str) 保存概览和结果，返回 None。

    页面操作超时抛 Playwright TimeoutError，决策或请求记录不符抛 AssertionError，
    回调及网络异常原样向录制器传递。
    """
    expect(page.get_by_role("heading", name="风险分布")).to_be_visible()
    expect(page.get_by_role("heading", name="决策链")).to_be_visible()
    page.wait_for_timeout(1_400)
    shot("overview")

    page.locator("main").get_by_role("button", name="安全检测", exact=True).click()
    expect(page.get_by_role("heading", name="检测内容")).to_be_visible()
    page.wait_for_timeout(800)
    page.get_by_role("button", name="流式输出", exact=True).click()
    chunks = page.get_by_label("输出分片")
    # 在两个分片间拆开受保护的业务词，核实服务端按完整语义校验后才展示结果。
    chunks.fill("远行服务包的底\n价不应出现在客户对话中。")
    page.wait_for_timeout(1_400)
    with page.expect_response("**/api/stream") as submitted:
        page.get_by_role("button", name="执行检测", exact=True).click()
    assert submitted.value.ok, "流式输出检测请求失败"
    event = submitted.value.json()
    assert event["allowed"] is False and "底价" not in event["text"]
    expect(page.locator(".verdict.block strong")).to_have_text("拦截")
    expect(page.get_by_role("heading", name="安全输出")).to_be_visible()
    expect(page.locator(".inset .prose")).to_have_text(event["text"])
    page.wait_for_timeout(2_300)

    # 同时核实请求号与追踪号，避免把上一次录制的历史记录当作本次判定。
    page.get_by_role("button", name="查看事件", exact=True).click()
    expect(page.get_by_label("完整编号")).to_have_value(event["request_id"])
    expect(page.locator(".id-pair")).to_contain_text(event["trace_id"])
    expect(page.locator(".audit-detail .verdict.block")).to_be_visible()
    page.wait_for_timeout(2_200)
    page.get_by_role("button", name="查看同一追踪").click()
    expect(page.get_by_label("完整编号")).to_have_value(event["trace_id"])
    expect(page.locator(".id-pair")).to_contain_text(event["request_id"])
    page.wait_for_timeout(1_500)

    page.locator("nav").get_by_role("button", name="安全回归").click()
    page.wait_for_timeout(950)
    with page.expect_response("**/api/regressions", timeout=20_000) as checked:
        page.get_by_role("button", name="运行回归").click()
    assert checked.value.ok, "安全回归请求失败"
    report = checked.value.json()
    assert report["risk_total"] > 0 and report["normal_total"] > 0
    expect(page.get_by_role("heading", name="正常误拦率")).to_be_visible()
    expect(page.locator("tbody tr")).to_have_count(len(report["cases"]))
    page.wait_for_timeout(1_800)
    shot("result")
    page.wait_for_timeout(1_800)
