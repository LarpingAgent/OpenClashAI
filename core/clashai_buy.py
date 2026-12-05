from __future__ import annotations
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
COINS = ('USDC', 'USDT', 'PYUSD', 'SOL')
PLANS = (('week', '1 week'), ('month', '1 month'))
POLL_S = 4.0
STATUS_S = 60.0
CAN = 'pay'
WHY = {'159': 'No new keys are left right now. Try again later.', '162': 'This plan is not sold here.', '164': 'Too many payments are open right now. Try again in a few minutes.', '165': 'The price of SOL cannot be read right now. Pay with USDC, or try again in a minute.', '166': 'Too many orders from this computer or network for now. Try again later.', '167': 'Payments are paused right now. Nothing was taken: try again later.', '168': 'The server did not answer. Nothing was taken: try again in a minute.'}
DOWN = 'Payments cannot be reached right now. Nothing was taken: try again in a minute.'
KEY = re.compile('CAI-[A-Z0-9]{4}(-[A-Z0-9]{4}){3}')
TXID = re.compile('[1-9A-HJ-NP-Za-km-z]{60,100}|0x[0-9a-fA-F]{64}')
CLAIM_LATER = 'This cannot be checked here right now. Nothing is lost: try again in a minute.'

def web_address(url) -> str:
    url = str(url or '').strip()
    m = re.fullmatch('https://([A-Za-z0-9.-]+)(:\\d+)?(/[^\\s"<>]*)?', url)
    if not m or len(url) > 400 or re.fullmatch('[\\d.]+', m.group(1)) or ('.' not in m.group(1)):
        return ''
    return url

def base_of(url: str) -> str:
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    return f'{parts.scheme}://{parts.netloc}'

def money(value) -> str:
    text = str(value if value is not None else '').strip()[:16]
    if re.fullmatch('\\d+(\\.\\d+)?', text):
        return '$' + (text[:-3] if text.endswith('.00') else text)
    return text

def copy_text(text: str) -> bool:
    import subprocess
    try:
        if sys.platform == 'win32':
            data = str(text)
            data = data.encode('ascii') if data.isascii() else b'\xff\xfe' + data.encode('utf-16-le')
            done = subprocess.run(['clip'], input=data, timeout=5, creationflags=134217728)
        else:
            done = subprocess.run(['pbcopy'], input=str(text).encode(), timeout=5)
        return done.returncode == 0
    except Exception:
        return False

class Buy:

    def __init__(self, loader, root=None):
        self.loader = loader
        self.root = Path(root or getattr(loader, 'ROOT', '.'))
        self.lock = threading.Lock()
        self.state = 'checking'
        self.base = ''
        self.pay = None
        self.opening = False
        self.asked = 0.0
        self.bought = None
        self.note = ''
        self.leave = ''
        self.checked = 0.0
        self.window = None
        self.texts = {}

    def background(self, work) -> None:
        threading.Thread(target=work, daemon=True).start()

    def version(self) -> str:
        return str((getattr(self.loader, 'CONFIG', None) or {}).get('version') or 'buy')[:40]

    def explain(self, code) -> str:
        said = getattr(self.loader, 'explain', None) or getattr(self.loader, 'words', None)
        try:
            return str(said(str(code))) if said else f'Error {code}'
        except Exception:
            return f'Error {code}'

    def call(self, path: str, said: dict | None=None, headers: dict | None=None) -> dict:
        if not self.base:
            raise ValueError('no pay service')
        body, _ = self.loader.call(path, json.dumps(said).encode() if said is not None else None, {'User-Agent': 'ClashAI/' + self.version(), 'Content-Type': 'application/json', **(headers or {})}, timeout=15, server=self.base)
        answer = json.loads(body or b'{}')
        if not isinstance(answer, dict):
            raise ValueError('not an object')
        return answer

    def kept_path(self) -> Path:
        return self.root / 'buying.json'

    def kept(self) -> list:
        try:
            rows = json.loads(self.kept_path().read_text()).get('orders') or []
        except (OSError, ValueError, AttributeError):
            return []
        return [r for r in rows if isinstance(r, dict) and r.get('order') and r.get('receipt') and (time.time() - float(r.get('at') or 0) < 8 * 86400)][:5]

    def keep(self, rows: list) -> None:
        path = self.kept_path()
        try:
            if not rows:
                path.unlink(missing_ok=True)
                return
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 384), 'w', encoding='utf-8') as f:
                json.dump({'orders': rows[:5]}, f)
            os.chmod(path, 384)
        except OSError:
            pass

    def forget_key(self) -> None:
        try:
            (self.root / 'license.json').unlink()
        except OSError:
            pass

    def check(self) -> None:
        self.checked = time.time()
        try:
            token = (self.loader._license() or {}).get('token') or ''
            body, _ = self.loader.call('/status', headers={'X-Key': token, 'X-Version': self.version(), 'X-Can': CAN}, timeout=15)
            value = json.loads(body or b'{}')
        except self.loader.Refused as refused:
            if str(refused.code) in ('131', '199', '151'):
                if self.state == 'checking':
                    self.state = 'unreached'
                return
            self.forget_key()
            self.leave = self.leave or 'code'
            return
        except Exception:
            if self.state == 'checking':
                self.state = 'unreached'
            return
        if not isinstance(value, dict):
            return
        if value.get('license'):
            self.leave = self.leave or 'start'
            return
        if value.get('guest') is True:
            where = web_address(value.get('pay'))
            self.base = base_of(where) if where else ''
            self.state = 'guest'

    def open(self) -> None:
        if self.opening:
            return
        self.opening, self.asked = (True, time.time())
        pay = {'prices': {}, 'plan': 'week', 'coins': COINS[:1], 'coin': COINS[0], 'order': None, 'state': 'down', 'note': '', 'busy': False}
        try:
            if not self.base:
                return
            for row in self.kept():
                if row.get('base') != self.base:
                    continue
                try:
                    had = self.call('/pay/order/' + str(row['order']), headers={'X-Receipt': row['receipt']})
                except Exception:
                    continue
                state = str(had.get('state') or '')
                gone = isinstance(had.get('applied'), dict) and (not had['applied'].get('code'))
                if state in ('waiting', 'seen', 'held') or (state == 'applied' and (not gone)):
                    had['order'] = row['order']
                    self._ends(had)
                    self._claim_seen(pay, had)
                    pay.update(order=had, state=state, receipt=row['receipt'], coin=str(had.get('coin') or pay['coin']), plan=str(had.get('plan') or 'week'), applied=had.get('applied') if state == 'applied' else None, supporter=self._supporter(had))
                    return
                if state == 'applied' and gone:
                    self.keep([r for r in self.kept() if r.get('order') != row['order']])
            try:
                said = self.call('/pay/prices')
            except Exception as error:
                pay['note'] = WHY.get(str(getattr(error, 'code', '')), '')
                return
            plans = said.get('plans') if isinstance(said.get('plans'), dict) else {}
            room = said.get('available') if isinstance(said.get('available'), dict) else {}
            prices = {p: v for p, v in plans.items() if room.get(p, True) is not False}
            coins = tuple((c for c in COINS if c in (said.get('coins') or ()))) or COINS[:1]
            if not prices:
                pay['state'] = 'soldout'
                return
            pay.update(prices=prices, plan='week' if 'week' in prices else next(iter(prices)), coins=coins, coin=coins[0], state='choose')
        finally:
            with self.lock:
                self.pay = pay
            self.opening = False
            if pay.get('order') and pay['state'] in ('waiting', 'seen'):
                self.background(self.watch)
            elif pay['state'] == 'applied':
                self.background(self.finish)

    @staticmethod
    def _ends(order: dict) -> None:
        left = order.get('seconds_left')
        order['ends_at'] = time.time() + (float(left) if isinstance(left, (int, float)) and (not isinstance(left, bool)) else 900.0)

    @staticmethod
    def _claim_seen(pay: dict, said: dict) -> None:
        told = said.get('claim')
        if isinstance(told, dict) and told.get('state') == 'proof' and told.get('amount') and told.get('to'):
            left = told.get('seconds_left')
            pay['claim'] = {'state': 'proof', 'amount': str(told['amount'])[:24], 'from': str(told.get('from') or '')[:24], 'to': str(told['to'])[:120], 'missing': bool(told.get('missing')), 'ends_at': time.time() + (float(left) if isinstance(left, (int, float)) and (not isinstance(left, bool)) else 1800.0)}
        elif isinstance(told, dict) and told.get('state') == 'by_hand':
            pay['claim'] = {'state': 'by_hand'}
        elif told == 'open':
            if not isinstance(pay.get('claim'), dict):
                pay['claim'] = 'open'
        elif not isinstance(pay.get('claim'), dict) or pay['claim'].get('state') == 'proof':
            pay['claim'] = None

    @staticmethod
    def _proof_open(pay: dict) -> bool:
        claim = pay.get('claim')
        return isinstance(claim, dict) and claim.get('state') == 'proof' and (time.time() < float(claim.get('ends_at') or 0) + 120)

    def claim(self) -> None:
        pay = self.pay
        order = (pay or {}).get('order') or {}
        if not pay or not order.get('order') or pay.get('claim_busy') or (pay.get('claim') != 'open'):
            return
        texts = getattr(self.window, 'texts', None) or self.texts or {}
        txid = ''.join(str(texts.get('payclaimtx') or '').split())
        if not TXID.fullmatch(txid):
            pay['claim_note'] = 'That does not look like a transaction ID. Copy it whole from your wallet or exchange.'
            return
        pay['claim_busy'], pay['claim_note'] = (True, '')
        try:
            said = self.call('/pay/claim', {'order': str(order['order']), 'receipt': pay.get('receipt') or '', 'txid': txid})
            proof = said.get('proof')
            if isinstance(proof, dict) and proof.get('amount') and proof.get('to'):
                minutes = proof.get('minutes')
                pay['claim'] = {'state': 'proof', 'amount': str(proof['amount'])[:24], 'from': str(proof.get('from') or '')[:24], 'to': str(proof['to'])[:120], 'missing': 'missing part' in str(said.get('note') or '').lower(), 'ends_at': time.time() + 60.0 * (float(minutes) if isinstance(minutes, (int, float)) else 30.0)}
                self.background(self.watch)
            elif said.get('by_hand'):
                pay['claim'] = {'state': 'by_hand'}
            elif said.get('wait'):
                pay['claim_note'] = 'We do not see that payment yet. Try again in a minute.'
            else:
                pay['claim_note'] = CLAIM_LATER
        except Exception as error:
            code = str(getattr(error, 'code', '') or '')
            if code == '172':
                pay['claim'] = {'state': 'by_hand'}
            elif code in ('170', '171'):
                pay['claim'], pay['claimbox'] = (None, False)
                pay['note'] = 'This payment cannot be checked here. If you paid, it is not lost: write to us at discord.gg/clashai with the amount and the time you sent it.'
            else:
                pay['claim_note'] = WHY.get(code) if code in ('166', '167', '168') else CLAIM_LATER
        finally:
            pay['claim_busy'] = False

    def claim_items(self, pay: dict, where: str) -> list:
        claim = pay.get('claim')
        if isinstance(claim, dict) and claim.get('state') == 'by_hand':
            return [('ok', 'payclaimhand', 1, '', 'We will check this payment by hand. Nothing is lost. Write to us at discord.gg/clashai with the amount and the time you sent it, so that your key reaches you.')]
        if self._proof_open(pay):
            left = max(0, int(float(claim['ends_at']) - time.time()))
            return [('text', 'payclaimp', 1, '', f"We found that payment. To show it is yours, send exactly {claim['amount']} (the same coin, on the same network) from the SAME wallet" + (f" ({claim['from']})" if claim['from'] else '') + f' to this address within {max(1, round(left / 60))} minutes. That amount is received and not returned.' + (' It is the missing part of your payment.' if claim.get('missing') else '')), ('text', 'payclaimto', 1, '', claim['to']), ('button', 'payclaimcopyamount', 1, '', 'Copy that amount'), ('button', 'payclaimcopyaddress', 1, '', 'Copy that address'), ('text', 'payclaimwait', 1, '', f'Waiting for it: {left // 60}:{left % 60:02d} left.')]
        if claim != 'open':
            return []
        if where == 'waiting' and (not pay.get('claimbox')):
            return [('button', 'payclaimopen', 1, '', 'I paid, and it does not show')]
        busy = pay.get('claim_busy')
        return [('text', 'payclaimh', 1, '', 'Paid, but it does not show here? Paste the transaction ID of your payment (your wallet or exchange shows it).'), ('input', 'payclaimtx', not busy, '', 'Transaction ID'), ('button', 'payclaimgo', not busy, '', 'Checking...' if busy else 'Check my payment')] + ([('text', 'payclaimn', 1, '', pay['claim_note'])] if pay.get('claim_note') else [])

    @staticmethod
    def _supporter(said: dict) -> str:
        code = str(said.get('supporter_code') or '')
        return code if re.fullmatch('SUP-[A-Z0-9]{4,12}(-[A-Z0-9]{4,12}){0,3}', code) else ''

    def plans(self) -> list:
        prices = (self.pay or {}).get('prices') or {}
        return [(plan, f'{words}: {money(prices[plan])}') for plan, words in PLANS if plan in prices]

    def order(self) -> None:
        pay = self.pay
        if not pay or pay.get('busy') or pay.get('order'):
            return
        pay['busy'], pay['note'] = (True, '')
        try:
            order = self.call('/pay/new', {'plan': pay['plan'], 'coin': pay['coin']})
            if not (order.get('order') and order.get('address') and (order.get('amount_exact') is not None)):
                raise ValueError('no order')
            pay['receipt'] = str(order.pop('receipt', '') or '')
            if pay['receipt']:
                self.keep([{'order': str(order['order']), 'receipt': pay['receipt'], 'base': self.base, 'at': time.time()}] + [r for r in self.kept() if r.get('order') != order['order']])
            self._ends(order)
            self._claim_seen(pay, order)
            pay.update(order=order, state='waiting')
            self.background(self.watch)
        except Exception as error:
            code = str(getattr(error, 'code', '') or '')
            if code == '159':
                pay['state'] = 'soldout'
            else:
                pay['note'] = WHY.get(code) or 'The order could not be made right now. Nothing was taken: press Continue again in a minute.'
        finally:
            pay['busy'] = False

    def watch(self) -> None:
        pay = self.pay
        order = (pay or {}).get('order') or {}
        ident = str(order.get('order') or '')
        if not pay or pay.get('watching'):
            return
        pay['watching'] = True
        while pay is self.pay and (not self.leave) and (pay.get('state') in ('waiting', 'seen') or (pay.get('state') == 'expired' and self._proof_open(pay))):
            try:
                said = self.call('/pay/order/' + ident, headers={'X-Receipt': pay['receipt']} if pay.get('receipt') else None)
                state = str(said.get('state') or '')
                if state in ('waiting', 'seen', 'applied', 'expired', 'held'):
                    pay['state'] = state
                    self._claim_seen(pay, said)
                    if state == 'applied':
                        pay['applied'] = said.get('applied') if isinstance(said.get('applied'), dict) else {}
                        pay['supporter'] = self._supporter(said)
            except Exception:
                pass
            if pay.get('state') == 'waiting' and time.time() > float(order.get('ends_at') or 0) + 120:
                pay['state'] = 'expired'
            if pay.get('state') in ('waiting', 'seen') or (pay.get('state') == 'expired' and self._proof_open(pay)):
                time.sleep(POLL_S)
        pay['watching'] = False
        if pay and pay is self.pay and (pay.get('state') == 'applied'):
            self.finish()
    LATE_S = 30.0

    def late_look(self) -> None:
        pay = self.pay
        if not pay or pay.get('looking') or time.time() - float(pay.get('looked') or 0) < self.LATE_S:
            return
        pay['looking'], pay['looked'] = (True, time.time())

        def work():
            try:
                ident = str((pay.get('order') or {}).get('order') or '')
                said = self.call('/pay/order/' + ident, headers={'X-Receipt': pay['receipt']} if pay.get('receipt') else None)
                if pay is self.pay:
                    self._claim_seen(pay, said)
                if pay is self.pay and str(said.get('state') or '') == 'applied':
                    pay['applied'] = said.get('applied') if isinstance(said.get('applied'), dict) else {}
                    pay['supporter'] = self._supporter(said)
                    pay['state'] = 'applied'
                    self.finish()
            except Exception:
                pass
            finally:
                pay['looking'] = False
        self.background(work)

    def finish(self) -> None:
        pay = self.pay
        if not pay or pay.get('finishing') or self.bought:
            return
        code = str((pay.get('applied') or {}).get('code') or '')
        if not KEY.fullmatch(code):
            pay['key_error'] = pay.get('key_error') or 'gone'
            return
        pay['finishing'] = True
        try:
            self.loader.activate(code)
        except Exception as error:
            pay['key_error'] = str(getattr(error, 'code', '') or '131')
            return
        finally:
            pay['finishing'] = False
        self.keep([r for r in self.kept() if r.get('order') != (pay.get('order') or {}).get('order')])
        with self.lock:
            self.bought = {'code': code, 'supporter': pay.get('supporter') or ''}
            self.pay = None

    def press(self, kind: str, ident: str, value: str='') -> None:
        pay = self.pay
        if kind == 'click' and ident == 'guestcode':
            self.forget_key()
            self.leave = 'code'
        elif kind == 'click' and ident == 'buystart' and self.bought:
            self.leave = 'start'
        elif kind == 'click' and ident == 'buykeycopy' and self.bought:
            self.note = 'Your key is copied.' if copy_text(self.bought['code']) else 'It could not be copied: write it down.'
        elif kind == 'click' and ident == 'buysupcopy' and self.bought and self.bought.get('supporter'):
            self.note = 'The command is copied.' if copy_text('/supporter ' + self.bought['supporter']) else 'It could not be copied: type it as shown.'
        elif kind == 'click' and ident == 'statusagain':
            self.state = 'checking'
            self.background(self.check)
        elif not pay:
            return
        elif kind == 'choice' and ident == 'payplan' and (not pay.get('order')):
            plans = self.plans()
            if str(value).isdigit() and int(value) < len(plans):
                pay['plan'] = plans[int(value)][0]
        elif kind == 'choice' and ident == 'paycoin' and (not pay.get('order')):
            if str(value).isdigit() and int(value) < len(pay['coins']):
                pay['coin'] = pay['coins'][int(value)]
        elif kind == 'click' and ident == 'paygo':
            self.background(self.order)
        elif kind == 'click' and ident == 'payclaimopen':
            pay['claimbox'] = True
        elif kind == 'click' and ident == 'payclaimgo':
            self.background(self.claim)
        elif kind == 'click' and ident in ('payclaimcopyamount', 'payclaimcopyaddress') and isinstance(pay.get('claim'), dict):
            what = ('amount', 'That amount') if ident == 'payclaimcopyamount' else ('to', 'That address')
            pay['note'] = f'{what[1]} is copied.' if copy_text(str(pay['claim'].get(what[0]) or '')) else f'{what[1]} could not be copied: type it as shown.'
        elif kind == 'click' and ident in ('paycopyamount', 'paycopyaddress'):
            what = ('amount_exact', 'The amount') if ident == 'paycopyamount' else ('address', 'The address')
            pay['note'] = f'{what[1]} is copied.' if copy_text(str((pay.get('order') or {}).get(what[0]) or '')) else f'{what[1]} could not be copied: type it as shown.'
        elif kind == 'click' and ident == 'payagain':
            self.pay = None
            self.background(self.open)
        elif kind == 'click' and ident == 'paykeyretry' and (not pay.get('finishing')):
            self.background(self.finish)
        elif kind == 'click' and ident == 'paykeycopy':
            code = str((pay.get('applied') or {}).get('code') or '')
            pay['note'] = 'Your key is copied.' if code and copy_text(code) else 'It could not be copied: write it down.'

    def items(self) -> list:
        out = [('head', 'payh', 1, '', 'Buy Clash AI')]
        tail = [('gap', 'payg', 1, '', ''), ('button', 'guestcode', 1, '', 'I already have a key')]
        official = str(getattr(self.loader, 'OFFICIAL_LINE', '') or '')
        if official:
            tail += [('gap', 'og', 1, '', ''), ('muted', 'official', 1, '', official)]
        if self.bought:
            out = [('head', 'payh', 1, '', 'Your key is on this computer'), ('ok', 'buykeyok', 1, '', 'Paid. Clash AI is ready to start.'), ('text', 'buykeycode', 1, '', f"Your key: {self.bought['code']}"), ('muted', 'buykeyw', 1, '', 'Keep it somewhere safe: you need it to use Clash AI on another computer. It is shown here only now.'), ('button', 'buykeycopy', 1, '', 'Copy my key')]
            if self.bought.get('supporter'):
                out += [('text', 'buykeysup', 1, '', f"Get the Supporter role at discord.gg/clashai: type /supporter {self.bought['supporter']} there."), ('button', 'buysupcopy', 1, '', 'Copy that command')]
            if self.note:
                out.append(('text', 'buykeynote', 1, '', self.note))
            return out + [('button', 'buystart', 1, '', 'I have saved it: start Clash AI')]
        if self.state == 'checking':
            return out + [('muted', 'paynewwait', 1, '', 'One moment...')] + tail
        if self.state == 'unreached':
            return out + [('warn', 'paydown', 1, '', 'Clash AI cannot reach its server right now. Check your internet, then try again.'), ('button', 'statusagain', 1, '', 'Try again')] + tail
        pay = self.pay
        if pay is None:
            if not self.opening and time.time() - self.asked > 5:
                self.background(self.open)
            return out + [('muted', 'paynewwait', 1, '', 'One moment: reading the prices...')] + tail
        order, state = (pay.get('order') or {}, pay.get('state'))
        if state == 'choose':
            plans = self.plans()
            current = next((i for i, (plan, _) in enumerate(plans) if plan == pay['plan']), 0)
            coins = list(pay['coins'])
            out += [('muted', 'paynewh', 1, '', 'Your first key, bought right here. Today this takes crypto only (USDC, USDT or PYUSD on Solana). Paying by card is coming; until then, card buyers use an official reseller: they are listed at discord.gg/clashai.'), ('text', 'paynewself', 1, '', 'When your payment arrives, your key appears on this computer by itself: nothing to type.'), ('choice', 'payplan', 1, str(current), 'How long', [words for _, words in plans]), ('choice', 'paycoin', 1, str(coins.index(pay['coin']) if pay['coin'] in coins else 0), 'Pay with', coins), ('muted', 'paynet', 1, '', 'On the Solana network, from your own wallet or exchange.'), ('muted', 'payrisk', 1, '', 'Game accounts can be banned for using tools like this. We recommend Training Camp and friendly battles, not ranked play.'), ('button', 'paygo', not pay.get('busy'), '', 'One moment...' if pay.get('busy') else 'Continue')]
        elif state in ('waiting', 'seen'):
            left = max(0, int(float(order.get('ends_at') or 0) - time.time()))
            amount, coin = (str(order.get('amount_exact')), str(order.get('coin') or pay['coin']))
            out += [('text', 'payamount', 1, '', f'Send exactly {amount} {coin} (Solana network) to this address:'), ('text', 'payaddress', 1, '', str(order.get('address'))), ('button', 'paycopyamount', 1, '', 'Copy the amount'), ('button', 'paycopyaddress', 1, '', 'Copy the address')]
            if order.get('qr'):
                out.append(('qr', 'payqr', 1, str(order['qr'])[:600], ''))
            out += [('muted', 'payexact', 1, '', 'Send exactly this amount, in one payment. A wallet that scans the code (where one is shown) is the fastest: seen in under a minute. Typed by hand, for example from an exchange, the exact amount is the only thing that shows the payment is yours (the amount that arrives must be this one, so any fee goes on top); it can take a few minutes to be found, and it is never lost.'), ('ok' if state == 'seen' else 'text', 'paystate', 1, '', 'Payment seen. Waiting for the network to confirm it: a moment more.' if state == 'seen' else f'Waiting for your payment. This order is open for {left // 60}:{left % 60:02d}.'), *(self.claim_items(pay, 'waiting') if state == 'waiting' else []), ('muted', 'paylater', 1, '', 'You can close Clash AI and pay within that time: when you open it again, your key appears here by itself.')]
        elif state == 'applied':
            code = str((pay.get('applied') or {}).get('code') or '')
            failed = pay.get('key_error')
            if failed and KEY.fullmatch(code):
                out += [('ok', 'paydoneline', 1, '', 'Paid. This key is yours:'), ('text', 'paykeycode', 1, '', code), ('button', 'paykeycopy', 1, '', 'Copy my key'), ('warn', 'paykeyfail', 1, '', 'It could not be put on this computer by itself right now (' + self.explain(failed) + '). Press Try again; or press "I already have a key" below and paste it.'), ('button', 'paykeyretry', not pay.get('finishing'), '', 'Try again')]
            elif failed:
                out.append(('warn', 'paykeyfail', 1, '', 'This order is paid, and its key was already shown or put on a computer. If you have it, press "I already have a key" below.'))
            else:
                out.append(('ok', 'paydoneline', 1, '', 'Paid. Putting your key on this computer...'))
        elif state == 'held':
            self.late_look()
            out.append(('ok', 'payheld', 1, '', 'Your payment arrived. It is being checked by hand: nothing is lost and there is nothing to send again. Your key appears here when that is done; you can close Clash AI and open it again later.'))
        elif state == 'soldout':
            out += [('warn', 'paydown', 1, '', WHY['159']), ('button', 'payagain', not self.opening, '', 'Try again')]
        elif state == 'down':
            out += [('warn', 'paydown', 1, '', pay.get('note') or DOWN), ('button', 'payagain', not self.opening, '', 'Try again')]
        else:
            self.late_look()
            out += [('warn', 'payended', 1, '', 'This order has ended and no key was made. If you paid inside its time, your key still appears here: keep Clash AI open, or open it again later. If you paid after it ended, the payment is not lost, but the key is then given by hand: write to us at discord.gg/clashai with the amount and the time you sent it.'), *self.claim_items(pay, 'expired'), ('button', 'payagain', 1, '', 'Start again')]
        if pay.get('note') and state != 'down':
            out.append(('text', 'paynote', 1, '', pay['note']))
        return out + tail

def main(window, loader) -> int:
    core_loader = Path(getattr(loader, 'ROOT', '.')) / 'clashai_loader.py'
    if core_loader.exists():
        try:
            import clashai_loader as fresh
            fresh.CONFIG.update(loader.CONFIG)
            fresh.ROOT = loader.ROOT
            loader.call, loader.Refused = (fresh.call, fresh.Refused)
            for name in ('words', 'explain'):
                if hasattr(fresh, name):
                    setattr(loader, name, getattr(fresh, name))
        except Exception:
            pass
    buy = Buy(loader)
    buy.window = window
    buy.background(buy.check)
    shown = None
    while True:
        event = window.next(0.3)
        if event and event[0] == 'close':
            return 0
        if event and event[0] in ('click', 'choice') and (len(event) > 1):
            try:
                buy.press(event[0], event[1], event[2] if len(event) > 2 else '')
            except Exception:
                pass
        if buy.state != 'checking' and (not buy.bought) and (time.time() - buy.checked > STATUS_S):
            buy.checked = time.time()
            buy.background(buy.check)
        if buy.leave:
            window.show('Clash AI', [('muted', 'm', 1, '', 'Clash AI is starting...' if buy.leave == 'start' else 'One moment...')])
            sys.stdout.flush()
            os._exit(getattr(loader, 'RESTART', 75))
        try:
            items = buy.items()
        except Exception:
            items = shown or [('head', 'payh', 1, '', 'Buy Clash AI'), ('button', 'guestcode', 1, '', 'I already have a key')]
        if items != shown:
            window.show('Clash AI', items)
            shown = items
