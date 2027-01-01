import unittest
import os
from playwright.sync_api import sync_playwright
from renewal_core import StopRenewal
from renew import offer_container, contract_row, control, expiry, login_controls, confirm_extension


class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(channel=os.environ.get('TEST_BROWSER_CHANNEL'))

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.page = self.browser.new_page()

    def tearDown(self):
        self.page.close()

    def test_legacy_form_controls_outside_form(self):
        self.page.set_content('''<table><form name="step1_anmeldung"><tr>
        <td><input name="email" type="text"></td>
        <td><input name="password" type="password"></td>
        <td><input name="Submit" type="submit" value="Login"></td>
        </tr></form></table>''')
        self.assertEqual(self.page.locator('form input').count(), 0)
        account, password, button = login_controls(self.page)
        account.fill('test-account')
        password.fill('test-password')
        self.assertEqual(account.input_value(), 'test-account')
        self.assertEqual(button.count(), 1)

    def test_final_confirmation_and_paid_guard(self):
        markup = '''<div id="kc2_customer_contract_details_extend_contract_confirmation_dialog">
        <p>Contract ID: 123 vServer VS2-free v2.1 {fee} EUR</p>
        <button onclick="this.parentElement.style.display='none'">Confirm</button>
        <button>Cancel</button></div>'''
        self.page.set_content(markup.format(fee='0.00'))
        confirm_extension(self.page, '123')
        self.assertFalse(self.page.get_by_role('button', name='Confirm', exact=True).is_visible())
        self.page.set_content(markup.format(fee='10.08'))
        with self.assertRaises(StopRenewal):
            confirm_extension(self.page, '123')
        self.page.set_content(markup.format(fee='0.00'))
        with self.assertRaises(StopRenewal):
            confirm_extension(self.page, '999')

    def test_free_offer_isolated_from_paid_options(self):
        self.page.set_content('''<div><h3>Keep existing contract</h3>
        <div><input type="radio" name="offer" checked><b>vServer VS2-free v2.1</b>
        <p>One-time extension fee: 0.00 EUR<br>per month: 0.00 EUR</p><button>Extend</button></div>
        <div><input type="radio" name="offer"><b>vServer VS2-cloud</b>
        <p>One-time extension fee: 0.00 EUR<br>per year: 10.08 EUR</p><button>Extend</button></div></div>''')
        offer = offer_container(self.page)
        self.assertEqual(control(offer, 'Extend').count(), 1)
        self.assertNotIn('10.08', offer.inner_text())
        self.page.locator('input').last.check()
        with self.assertRaises(StopRenewal):
            offer_container(self.page)

    def test_exact_contract_and_expiry(self):
        self.page.set_content('''<table><tr><td>123</td><td><a href="#">Extend contract</a></td></tr>
        <tr><td>1234</td><td><a href="#">Extend contract</a></td></tr></table>
        <table><tr><td>Contract end:</td><td>2026-12-24</td></tr></table>''')
        self.assertEqual(control(contract_row(self.page, '123'), 'Extend contract').count(), 1)
        self.assertEqual(str(expiry(self.page)), '2026-12-24')
        with self.assertRaises(StopRenewal):
            contract_row(self.page, '999')

    def test_hidden_duplicate_and_script_in_visible_cell(self):
        self.page.set_content('''<div style="display:none"><table><tr><td>123</td></tr></table></div>
        <table><tr><td><table><tr><td>123<script>void 0;</script></td>
        <td><button>Extend contract</button></td></tr>
        <tr><td>1234</td></tr></table></td></tr></table>''')
        self.assertEqual(control(contract_row(self.page, '123'), 'Extend contract').count(), 1)

    def test_contract_number_in_row_header(self):
        self.page.set_content('<table><tr><th>123</th><td><button>Extend contract</button></td></tr></table>')
        self.assertEqual(control(contract_row(self.page, '123'), 'Extend contract').count(), 1)

    def test_contract_term_active_and_shutdown(self):
        self.page.set_content('<table><tr><td>Contract term:</td><td>Your contract will end on 2027-01-03.</td></tr></table>')
        self.assertEqual(str(expiry(self.page)), '2027-01-03')
        self.page.set_content('<table><tr><td>Contract term:</td><td>Your contract is currently in shutdown phase.</td></tr></table>')
        self.assertIsNone(expiry(self.page))
        self.page.set_content('<table><tr><td>Contract term extension:</td><td>The contract is in shutdown phase.</td></tr></table>')
        self.assertIsNone(expiry(self.page))
        self.page.set_content('<table><tr><td>Contract term:</td><td>Unknown status</td></tr></table>')
        with self.assertRaises(StopRenewal):
            expiry(self.page)

    def test_server_tab_loaded_after_contract_navigation(self):
        self.page.set_content('''<div id="tabs"></div><table id="contracts" style="display:none">
        <tr><td>123</td><td><button>Extend contract</button></td></tr></table>
        <script>setTimeout(() => {
        const tab=document.createElement('button'); tab.textContent='vServer';
        tab.onclick=()=>document.getElementById('contracts').style.display='table';
        document.getElementById('tabs').appendChild(tab); }, 200);</script>''')
        self.assertEqual(control(contract_row(self.page, '123'), 'Extend contract').count(), 1)

    def test_active_extension_row_and_proposed_date(self):
        self.page.set_content('''<table>
        <tr><td>Contract term:</td><td>1 month(s)</td></tr>
        <tr><td>Contract term extension:</td><td>The contract<br>ends on
        <b>2027-01-04</b> and can be extended.</td></tr></table>
        <div>Running time likely from 2027-01-04 to 2027-02-04</div>''')
        self.assertEqual(str(expiry(self.page)), '2027-01-04')
        self.page.set_content('''<table><tr><td>Contract term extension:</td>
        <td>Contract extension possible from 2026-12-24</td></tr></table>''')
        with self.assertRaises(StopRenewal):
            expiry(self.page)
