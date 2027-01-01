"""Offline OCR for one login challenge; never upload images or log answers."""
import re
import os
import io
from pathlib import Path
from collections import Counter
from renewal_core import StopRenewal, report


def captcha_answer(text):
    value = text.strip()
    # OCR may insert whitespace between glyphs. Do not repair missing characters.
    if re.fullmatch(r'[A-Za-z0-9](?:\s*[A-Za-z0-9]){5}', value) and not re.fullmatch(
            r'\d{1,3}\s+[xX]\s+\d{1,3}', value):
        return ''.join(value.split())
    if re.fullmatch(r'[A-Za-z0-9]{6}', value):
        return value
    return arithmetic_answer(value)


def consensus_answer(results):
    counts = Counter()
    for result in results:
        try:
            counts[captcha_answer(result)] += 1
        except StopRenewal:
            pass
    ranked = counts.most_common()
    if not ranked or ranked[0][1] < 2 or (len(ranked) > 1 and ranked[0][1] == ranked[1][1]):
        raise StopRenewal('字符验证码 OCR 未形成一致答案；未提交。')
    return ranked[0][0]


def arithmetic_answer(text):
    value = re.sub(r'\s+', '', text).replace('×', '*').replace('x', '*').replace('X', '*').replace('÷', '/')
    match = re.fullmatch(r'(\d{1,3})([+*/-])(\d{1,3})(?:=\??)?', value)
    if not match:
        raise StopRenewal('OCR 未识别出完整的简单算式；未提交验证码。')
    left, op, right = int(match[1]), match[2], int(match[3])
    if op == '+':
        result = left + right
    elif op == '-':
        result = left - right
    elif op == '*':
        result = left * right
    elif right and left % right == 0:
        result = left // right
    else:
        raise StopRenewal('OCR 算式除法结果不确定；未提交验证码。')
    return str(result)


def solve_login_captcha(page):
    import ddddocr
    image = page.locator('img[src*="securimage_show.php"]:visible')
    field = page.locator('input[name="captcha_code"]:visible')
    # The input may appear before the image has a rendered size.
    try:
        image.first.wait_for(state='visible', timeout=15000)
        field.first.wait_for(state='visible', timeout=15000)
    except Exception:
        raise StopRenewal('登录验证控件加载超时，未提交验证码。') from None
    if image.count() != 1 or field.count() != 1:
        raise StopRenewal('验证码图片或 captcha_code 输入框结构不匹配；未提交。')
    # Screenshot only this image. Fetching its URL again could generate a different challenge.
    try:
        image.evaluate('img => img.decode()', timeout=10000)
    except Exception:
        raise StopRenewal('登录验证码图片加载失败，未提交验证码。') from None
    image_bytes = image.screenshot()
    if os.environ.get('CAPTCHA_DIAGNOSTIC') == 'true':
        Path('captcha-diagnostic.png').write_bytes(image_bytes)
        raise StopRenewal('已保存验证码局部诊断图片；此次不识别、不提交验证码。')
    report('阶段：已识别验证码图片和输入框，进行离线 OCR。')
    from PIL import Image, ImageFilter
    source = Image.open(io.BytesIO(image_bytes)).convert('L')
    variants = [image_bytes]
    for threshold in (190, 210, 240):
        binary = source.point(lambda pixel: 0 if pixel < threshold else 255)
        cleaned = binary.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MinFilter(3))
        stream = io.BytesIO()
        cleaned.save(stream, format='PNG')
        variants.append(stream.getvalue())
    candidates = []
    for beta in (False, True):
        ocr = ddddocr.DdddOcr(show_ad=False, beta=beta)
        for data in variants:
            result = ocr.classification(data)
            candidates.append(result)
    answer = consensus_answer(candidates)
    button = page.locator('input[type="submit"]:visible').or_(page.get_by_role('button', name='Login', exact=True))
    if button.count() != 1:
        raise StopRenewal('无法唯一识别验证码提交按钮；未提交。')
    field.fill(answer)
    for name, secret in (('email', 'EUSERV_USERNAME'), ('password', 'EUSERV_PASSWORD')):
        credential = page.locator(f'input[name="{name}"]:visible')
        if credential.count() == 1:
            credential.fill(os.environ[secret])
    report('阶段：提交一次图形验证码答案。')
    button.click(no_wait_after=True)
