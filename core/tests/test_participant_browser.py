# 在临时 Core 用两个隔离 Chromium 页面验证邀请、回复、同步与撤权。
# 先在 web/ 构建中文产物，再在 core/ 执行 PAM_TEST_PARTICIPANT_WEB=1 python -m pytest -n0 tests/test_participant_browser.py。
# 依赖 Playwright Chromium 与 conftest 的隔离 app、合成模型，测试只连接回环地址。
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from aiohttp.test_utils import TestServer

from pam.entry.gateway import Gateway


@pytest.mark.skipif(os.getenv('PAM_TEST_PARTICIPANT_WEB') != '1', reason='需显式选择本次构建的 web/dist 和 Chromium')
async def test_owner_and_participant_click_roundtrip(app, fake_llm):
    from playwright.async_api import async_playwright, expect

    dist = Path(__file__).resolve().parents[2] / 'web' / 'dist'
    assert (dist / 'index.html').is_file()
    app.session_store.add_message('main', 'user', '合成历史甲')
    app.session_store.new_session(kind='side', title='独立会话乙', session_id='participant-other', notify=False)
    app.session_store.add_message('participant-other', 'user', '未分享的历史乙')
    fake_llm.responder = lambda *_: '合成模型回复丙'
    gateway = Gateway(app, dist)
    await gateway.rpc.call('onboarding.complete', {'version': 2}, None)
    async with TestServer(gateway.make_app(), host='127.0.0.1') as server, async_playwright() as pw:
        base = f'http://127.0.0.1:{server.port}'
        browser = await pw.chromium.launch(channel="chromium", headless=True)
        owner = await browser.new_page(viewport={'width': 1280, 'height': 860}, locale='zh-CN')
        guest = await browser.new_page(viewport={'width': 390, 'height': 844}, locale='zh-CN', has_touch=True)
        for page in (owner, guest):
            page.set_default_timeout(7000)
            page.on('pageerror', lambda err: print('browser error', err.message[:200]))
            page.on('crash', lambda _: print('browser page crashed'))
            await page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base + '/') else route.abort())
        node = 'synthetic-owner-click'
        auth = {**app.auth.login(node, 'web', 'Browser Owner'), 'base': base, 'node_id': node}
        await owner.add_init_script(f'''localStorage.setItem('pam.disclosure_v1', '1');
            localStorage.setItem('pam.session', JSON.stringify({json.dumps(auth)}));''')
        try:
            await owner.goto(base + '/#/chat')
            await owner.get_by_role('button', name='邀请参与者').click()
            await owner.get_by_role('button', name='创建邀请链接').click()
            link = await owner.get_by_label('参与者邀请链接').input_value()
            assert link.startswith(base + '/#/participant?invite=')
            await owner.keyboard.press('Escape')
            await guest.goto(link)
            await guest.get_by_label('你的显示名称').fill('小林')
            await guest.get_by_role('button', name='加入会话').tap()
            await expect(guest.get_by_text('合成历史甲', exact=True)).to_be_visible()
            await expect(guest.get_by_text('主人', exact=True)).to_be_visible()
            await expect(guest.get_by_text('Owner', exact=True)).to_have_count(0)
            assert guest.url == base + '/#/participant'
            await expect(guest.get_by_text('未分享的历史乙')).to_have_count(0)
            await guest.get_by_placeholder('发送消息给这个会话').fill('访客发言丁')
            await guest.get_by_role('button', name='发送', exact=True).tap()
            for page in (owner, guest):
                await expect(page.get_by_text('合成模型回复丙', exact=True)).to_be_visible()
                await expect(page.get_by_text('访客发言丁', exact=True)).to_have_count(1)
            await expect(owner.locator('.msg.user bdi', has_text='小林')).to_be_visible()
            await owner.locator('.composer textarea').fill('主人发言戊')
            await owner.locator('.composer textarea').press('Enter')
            await expect(guest.get_by_text('主人发言戊', exact=True)).to_have_count(1)
            await expect(guest.get_by_text('主人', exact=True)).to_have_count(2)
            await guest.reload()
            await expect(guest.get_by_text('主人发言戊', exact=True)).to_be_visible()
            await owner.get_by_role('button', name='邀请参与者').click()
            await owner.get_by_role('button', name='移除', exact=True).click()
            await owner.get_by_role('button', name='确认移除').click()
            await expect(guest.get_by_text('你已无法访问这个会话。', exact=True)).to_be_visible()
            await expect(guest.get_by_text('合成历史甲')).to_have_count(0)
            await guest.reload()
            await expect(guest.get_by_text('需要会话邀请', exact=True)).to_be_visible()
            await expect(guest.get_by_text('合成历史甲')).to_have_count(0)
            await owner.keyboard.press('Escape')
            await owner.goto(base + '/#/chat?s=participant-other')
            await owner.get_by_role('button', name='邀请参与者').click()
            await owner.get_by_role('button', name='创建邀请链接').click()
            second_link = await owner.get_by_label('参与者邀请链接').input_value()
            await guest.goto(second_link)
            await guest.get_by_label('你的显示名称').fill('小叶')
            await guest.get_by_role('button', name='加入会话').tap()
            await expect(guest.get_by_text('未分享的历史乙', exact=True)).to_be_visible()
            await expect(guest.get_by_text('合成历史甲', exact=True)).to_have_count(0)
            await guest.get_by_placeholder('发送消息给这个会话').fill('尚未发送的乙会话草稿')
            await owner.keyboard.press('Escape')
            await owner.goto(base + '/#/chat')
            await owner.get_by_role('button', name='邀请参与者').click()
            await owner.get_by_role('button', name='创建邀请链接').click()
            third_link = await owner.get_by_label('参与者邀请链接').input_value()
            await guest.goto(third_link)
            await expect(guest.get_by_label('你的显示名称')).to_be_visible()
            await expect(guest.get_by_text('未分享的历史乙', exact=True)).to_have_count(0)
            await guest.get_by_label('你的显示名称').fill('小杨')
            await guest.get_by_role('button', name='加入会话').tap()
            await expect(guest.get_by_text('合成历史甲', exact=True)).to_be_visible()
            await expect(guest.get_by_placeholder('发送消息给这个会话')).to_have_value('')
        finally:
            await browser.close()
