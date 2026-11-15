from v2.touch.gateway import _has_product_spec, _needs_product_intake


def test_product_order_needs_intake() -> None:
    text = "制作一个桌面宠物，透明果冻形态，点击列出 Agent 后台进程"
    assert _needs_product_intake(text)
    assert not _has_product_spec(text)


def test_report_is_not_product_order() -> None:
    assert not _needs_product_intake("给我一份班底完整报告，不低于800字")


def test_filled_product_spec_bypasses_intake() -> None:
    text = (
        "制作一个桌面宠物\n目录=G:\\workagent1\\desktop-pet\n"
        "技术栈=Electron\n模型=gpt-6.1-sol\nAgent=Cursor\n分工=先方案后实现"
    )
    assert _needs_product_intake(text)
    assert _has_product_spec(text)
