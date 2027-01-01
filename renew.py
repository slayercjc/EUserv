"""EUserv free-contract renewal using one continuous browser session."""
import os
import re
import sys
import time
from datetime import date, datetime

from renewal_core import Mailbox, StopRenewal, report, require_free_offer

URL = 'https://support.euserv.com/index.iphp'


def required(name):
    value = os.environ.get(name, '').strip()
    if not value:
        raise StopRenewal(f'缺少 GitHub Secret：{name}')
    return value


def unique(locator, description):
    if locator.count() != 1:
        raise StopRenewal(f'无法唯一识别{description}，页面可能发生变化。')
    return locator


def control(scope, name):
    # EUserv uses a mix of links, buttons and input[type=submit].
    return scope.get_by_role('button', name=name, exact=True).or_(
        scope.get_by_role('link', name=name, exact=True)).filter(visible=True)


def login_controls(page):
    # Legacy table markup leaves the actual inputs outside the form element.
    return (
        unique(page.locator('input[name="email"]:visible'), '可见登录账号输入框'),
        unique(page.locator('input[name="password"][type="password"]:visible'), '可见登录密码输入框'),
        unique(page.locator('input[name="Submit"][type="submit"]:visible'), '可见登录按钮'),
    )


def contract_row(page, contract):
    server_tab = page.get_by_text('vServer', exact=True).filter(visible=True)
    tab_clicked = False
    if server_tab.count() == 1:
        server_tab.click()
        tab_clicked = True
        report('阶段：已点击 vServer 标签。')
    deadline = time.monotonic() + 15
    pattern = re.compile(r'(?<!\d)' + re.escape(contract) + r'(?!\d)')
    while True:
        if not tab_clicked and server_tab.count() == 1:
            server_tab.click()
            tab_clicked = True
            report('阶段：已等待并点击 vServer 标签。')
        matches = []
        for row in page.locator('tr:visible').all():
            cells = row.locator(':scope > th, :scope > td')
            if cells.count():
                first_text = cells.first.inner_text().strip()
                if pattern.search(first_text):
                    matches.append((len(first_text), row))
        if matches:
            shortest = min(length for length, _ in matches)
            matches = [row for length, row in matches if length == shortest]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1 or time.monotonic() >= deadline:
            raise StopRenewal('无法唯一匹配可见合同号；请核对 EUSERV_CONTRACT_ID 与网站合同号。')
        page.wait_for_timeout(500)

def offer_container(page):
    # Choose the nearest container holding exactly one radio and the free offer.
    # Do not select the entire modal, which also contains paid upgrades.
    radio = page.locator('input[type=radio]:visible')
    matches = []
    for item in radio.all():
        container = item.locator('xpath=ancestor::*[.//*[contains(text(), "One-time extension fee")]][1]')
        if container.count() == 1 and container.locator('input[type=radio]').count() == 1:
            if re.search(r'vServer\s+VS2-free\s+v2\.1\b', container.inner_text(), re.I):
                matches.append((item, container))
    if len(matches) != 1:
        raise StopRenewal('无法唯一识别免费原套餐区域。')
    radio, container = matches[0]
    require_free_offer(container.inner_text())
    if not radio.is_checked():
        raise StopRenewal('免费原套餐并非默认选中，停止续期。')
    return container


def parse_date(text):
    for pattern, fmt in ((r'\b\d{4}-\d{2}-\d{2}\b', '%Y-%m-%d'),
                         (r'\b\d{2}\.\d{2}\.\d{4}\b', '%d.%m.%Y')):
        match = re.search(pattern, text)
        if match:
            return datetime.strptime(match[0], fmt).date()
    raise StopRenewal('无法读取合同日期。')


def confirm_extension(page, contract):
    # The security PIN only opens this second confirmation modal.
    dialog = page.locator('#kc2_customer_contract_details_extend_contract_confirmation_dialog:visible')
    dialog.wait_for(state='visible')
    buttons = dialog.get_by_role('button', name=re.compile(
        r'^(?:Confirm|Confirm contract extension|Extend|Extend contract|Yes)$', re.I)).filter(visible=True)
    try:
        buttons.first.wait_for(state='visible', timeout=15000)
    except Exception:
        report('最终确认按钮：' + ', '.join(dialog.locator('button,input[type=submit]').evaluate_all(
            'els => els.map(e => e.innerText || e.value || "")')))
        raise StopRenewal('PIN 验证已通过，但未识别最终续期确认按钮；未执行最终提交。') from None
    text = dialog.inner_text()
    for amount in re.findall(r'([\d.,]+)\s*(?:EUR|€)', text, re.I):
        if not re.fullmatch(r'0+(?:[.,]0+)?', amount):
            raise StopRenewal('最终确认包含非零费用，停止续期。')
    if re.search(r'VS2-(?!free\b)\w+', text, re.I):
        raise StopRenewal('最终确认出现其他套餐，停止续期。')
    ids = re.findall(r'Contract\s*(?:ID|no\.?|number|#)?\s*:?\s*(\d+)', text, re.I)
    if ids and any(value != contract for value in ids):
        raise StopRenewal('最终确认合同号不匹配。')
    if dialog.locator('input[type=checkbox]:visible:not(:checked)').count():
        raise StopRenewal('最终确认包含未处理的勾选项，停止续期。')
    unique(buttons, '最终免费续期确认按钮').click(no_wait_after=True)
    report('阶段：已点击最终续期确认，等待服务端结果。')
    dialog.wait_for(state='hidden')


def expiry(page):
    body = page.locator('body').inner_text()
    if re.search(r'\bThe contract is in shutdown phase\.', body):
        return None
    current_end = re.search(r'\b(?:The |Your )?contract (?:will )?(?:end|ends|expires)(?: on| at)?\s*:?\s*(\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})', body, re.I)
    if current_end:
        return parse_date(current_end[1])
    labels = re.compile(r'^(?:Contract end|Contract end date|End of contract|Contract expires|Contract expiration|Current contract end)\s*:?$', re.I)
    cells = page.locator('td,th').filter(has_text=labels)
    if cells.count() == 1:
        return parse_date(cells.locator('xpath=ancestor::tr[1]').inner_text())
    # Read each labelled row separately. The short term row can be just "1 month".
    labels = re.compile(r'^\s*Contract\s+term(?:\s+extension)?\s*:?\s*$', re.I)
    ends = set()
    for cell in page.locator('td:visible,th:visible').filter(has_text=labels).all():
        row = cell.locator('xpath=ancestor::tr[1]')
        text = ' '.join(row.inner_text().split())
        if re.search(r'(?:currently|contract).*shutdown phase', text, re.I):
            return None
        dates = re.findall(r'\b\d{4}-\d{2}-\d{2}\b|\b\d{2}\.\d{2}\.\d{4}\b', text)
        if len(dates) != 1:
            continue
        if 'extension' in cell.inner_text().lower() and not re.search(
                r'\b(?:ends?|expires?|valid until)\b', text, re.I):
            continue
        ends.add(parse_date(dates[0]))
    if len(ends) == 1:
        return ends.pop()
    raise StopRenewal('无法从 Contract term 确认当前到期日或 shutdown 状态。')

def run():
    from playwright.sync_api import sync_playwright, TimeoutError as BrowserTimeout

    username = required('EUSERV_USERNAME')
    password = required('EUSERV_PASSWORD')
    contract = required('EUSERV_CONTRACT_ID')
    if not contract.isdigit():
        raise StopRenewal('合同号必须是数字。')
    report('合同配置核对：' + ('与用户截图 443346 一致。' if contract == '443346' else '与用户截图 443346 不一致，请核对 Secret。'))
    dry_run = os.environ.get('DRY_RUN', 'true').lower() == 'true'
    if dry_run:
        report('阶段：验证 Gmail 只读连接。')
        try:
            with Mailbox(required('GMAIL_ADDRESS'), required('GMAIL_APP_PASSWORD'), required('EUSERV_PIN_SENDER')) as mail:
                mail.checkpoint()
        except StopRenewal:
            raise
        except Exception:
            raise StopRenewal('Gmail 只读连接失败，请检查应用密码及 IMAP 登录权限。') from None
        report('Gmail 只读连接检查通过，未请求或使用 PIN。')
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(locale='en-US')
            page.set_default_timeout(30000)
            report('阶段：打开 EUserv 登录页。')
            # Only retry the initial GET; never automatically repeat a form submission.
            for attempt in range(2):
                try:
                    page.goto(URL, wait_until='commit', timeout=45000)
                    page.locator('input[name="email"]:visible').wait_for(timeout=45000)
                    break
                except BrowserTimeout:
                    if attempt:
                        raise StopRenewal('EUserv 登录页连续两次连接超时，尚未提交账号或续期。') from None
                    report('登录页连接超时，重试一次只读请求。')
            report('阶段：登录页已加载，识别登录表单。')
            form = page.locator('form[name="step1_anmeldung"]')
            unique(form, '登录表单')
            language = page.locator('select[name="form_selected_language"]:visible')
            if language.count() and language.input_value() != 'en':
                report('阶段：切换登录页面语言为英语。')
                with page.expect_navigation(wait_until='domcontentloaded'):
                    language.select_option(value='en')
            report('阶段：填写登录账号。')
            account_input, password_input, login_button = login_controls(page)
            account_input.fill(username)
            report('阶段：填写登录密码。')
            password_input.fill(password)
            report('阶段：提交登录表单。')
            login_button.click(no_wait_after=True)
            report('阶段：等待登录结果。')
            try:
                challenge = page.locator('input[name="captcha_code"]:visible')
                control(page, 'Contracts').or_(challenge).first.wait_for(state='visible')
            except BrowserTimeout:
                pass
            if not control(page, 'Contracts').is_visible():
                body = page.locator('body').inner_text()
                if re.search(r'finish the login process.*captcha|solve the following captcha', body, re.I | re.S):
                    from captcha_solver import solve_login_captcha
                    solve_login_captcha(page)
                    try:
                        control(page, 'Contracts').wait_for(state='visible')
                    except BrowserTimeout:
                        current_text = page.locator('body').inner_text()
                        if re.search(r'captcha.*(?:incorrect|invalid|wrong)|(?:incorrect|invalid|wrong).*captcha', current_text, re.I):
                            raise StopRenewal('网站明确拒绝图形验证码答案；未执行续期。') from None
                        raise StopRenewal('一次图形验证码识别未完成登录；本次不再重试，未执行续期。') from None
                    report('阶段：图形验证码通过，已登录。')
                    body = page.locator('body').inner_text()
                if re.search(r'authenticator app|two.factor|two.step', body, re.I):
                    raise StopRenewal('EUserv 登录要求身份验证器二次验证；这不是续期邮件 PIN，当前未配置。') from None
                if re.search(r'incorrect|invalid password|login failed|wrong password', body, re.I):
                    raise StopRenewal('网站返回登录错误，请检查 EUserv 用户名和密码 Secret。') from None
                if not control(page, 'Contracts').is_visible():
                    raise StopRenewal('登录未完成：请检查凭据，或网站是否要求额外登录验证。') from None
            unique(control(page, 'Contracts'), 'Contracts 入口').click()
            report('阶段：查找指定合同。')
            row = contract_row(page, contract)
            if not re.search(r'vServer\s+VS2-free\s+v2\.1\b', row.inner_text(), re.I):
                raise StopRenewal('指定合同不是预期的 VS2-free v2.1 免费套餐。')
            extend = control(row, 'Extend contract')
            if extend.count() == 0:
                # A missing button alone must never be treated as success.
                text = row.inner_text() + '\n' + row.evaluate('''element =>
                    Array.from(element.querySelectorAll('*')).flatMap(node =>
                    ['title','data-bs-original-title','data-original-title','data-bs-content','data-content']
                    .map(name => node.getAttribute(name) || '')).join('\\n')''')
                if 'Contract extension possible from' in text and parse_date(text.split('Contract extension possible from', 1)[1]) > date.today():
                    report('尚未到可续期日期：' + str(parse_date(text.split('Contract extension possible from', 1)[1])) + '，本次无需续期。')
                    return
                report('合同状态诊断：日期=' + ','.join(re.findall(r'\b\d{4}-\d{2}-\d{2}\b|\b\d{2}\.\d{2}\.\d{4}\b', text))
                       + '，按钮数=' + str(row.locator('button,input[type=submit],a').count()))
                raise StopRenewal('指定合同没有续期按钮，也无法确认未来可续期日期；需要检查页面。')
            unique(extend, '续期入口').click()
            report('阶段：检查保留原套餐弹窗。')
            page.get_by_text('Keep existing contract', exact=True).wait_for(state='visible')
            offer = offer_container(page)
            # Read current actual contract end; the modal only shows a proposed new date.
            before = expiry(page)
            report('合同当前状态：' + (str(before) if before else 'shutdown phase'))
            proposed = re.search(r'Running time likely from\s+(\d{4}-\d{2}-\d{2})\s+to\s+(\d{4}-\d{2}-\d{2})', offer.inner_text())
            if not proposed:
                raise StopRenewal('无法确认免费续期预期的新结束日期。')
            expected_end = parse_date(proposed[2])
            if before and expected_end <= before:
                raise StopRenewal('预期续期日期未延长，停止提交。')
            if expected_end <= date.today():
                raise StopRenewal('续期预期结束日期不是未来日期。')
            if dry_run:
                current = str(before) if before else 'shutdown phase'
                report(f'检查通过：找到指定免费原套餐，当前状态 {current}，预期续期至 {expected_end}。未请求 PIN、未提交续期。')
                return
            sender = required('EUSERV_PIN_SENDER')
            if not re.fullmatch(r'[^\s@]+@[^\s@]+', sender):
                raise StopRenewal('EUSERV_PIN_SENDER 必须是 PIN 邮件的完整发件地址。')
            with Mailbox(required('GMAIL_ADDRESS'), required('GMAIL_APP_PASSWORD'), sender) as mail:
                report('阶段：续期邮箱连接成功，建立新邮件检查点。')
                checkpoint = mail.checkpoint()
                requested_at = time.time()
                require_free_offer(offer.inner_text())
                report('阶段：点击免费套餐 Extend，请求本次 PIN。')
                unique(control(offer, 'Extend'), '免费套餐 Extend 按钮').click(no_wait_after=True)
                report('阶段：等待 PIN 输入框。')
                pin_input = page.get_by_placeholder(re.compile(r'^\s*Enter PIN\s*$', re.I))
                pin_input.wait_for(state='visible')
                report('阶段：PIN 输入框已出现，等待本次邮件。')
                pin = mail.wait_pin(checkpoint, requested_at)
                report('阶段：已取得本次新邮件 PIN。')
                pin_input.fill(pin)
                report('阶段：提交 PIN，确认免费续期。')
                unique(control(page, 'Continue'), 'PIN 提交按钮').click()
                pin_input.wait_for(state='hidden')
                report('阶段：PIN 窗口已关闭，等待最终续期确认。')
                confirm_extension(page, contract)
            # Never resubmit automatically after an uncertain result.
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                page.wait_for_timeout(5000)
                page.reload(wait_until='domcontentloaded')
                after = expiry(page)
                if after is not None and after >= expected_end and (before is None or after > before):
                    report(f'免费续期已确认：合同结束日期由 {before} 更新为 {after}。')
                    return
            raise StopRenewal('PIN 已提交，但未确认到期日更新。请先人工检查合同，勿立即重复提交。')
        finally:
            browser.close()


if __name__ == '__main__':
    try:
        run()
    except StopRenewal as exc:
        report('失败：' + str(exc))
        sys.exit(1)
    except Exception as exc:
        # Browser/IMAP exceptions can include page contents, credentials or PINs.
        report(f'失败：{type(exc).__name__}。连接或页面结构异常；未确认续期成功。')
        sys.exit(1)




