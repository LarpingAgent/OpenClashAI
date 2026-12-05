from __future__ import annotations
import base64
import builtins
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import socket
import ssl
import stat as _stat
import subprocess
import sys
import tarfile
import threading
import time
import zlib
BOOT = "import sys;r=sys.stdin.buffer;_clashai_src=r.read(int(r.readline()));exec(compile(_clashai_src,'clashai','exec'))"
RESTART = 75
WIN = sys.platform == 'win32'
NO_WINDOW = 134217728 if WIN else 0
_IN = sys.stdin.buffer

def _chunk() -> bytes:
    return _IN.read(int(_IN.readline()))
SOURCE = globals().get('_clashai_src', b'')
CONFIG = json.loads(_chunk()) if SOURCE else {}
ROOT = os.path.abspath(CONFIG.get('root') or os.getcwd())
_out_lock = threading.Lock()

def _clean(value) -> str:
    return str(value if value is not None else '').replace('\t', ' ').replace('\r', '').replace('\n', '\\n')

class Window:

    def __init__(self):
        self.events: list = []
        self.cond = threading.Condition()
        self.closed = False
        self.texts: dict[str, str] = {}
        self.shown = None
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for raw in iter(_IN.readline, b''):
            parts = raw.decode('utf-8', 'replace').rstrip('\r\n').split('\t')
            if parts[0] == 'text' and len(parts) >= 3:
                self.texts[parts[1]] = parts[2]
                continue
            with self.cond:
                self.events.append(parts)
                self.cond.notify_all()
        with self.cond:
            self.closed = True
            self.cond.notify_all()

    def next(self, timeout: float):
        with self.cond:
            if not self.events and (not self.closed):
                self.cond.wait(timeout)
            if self.events:
                return self.events.pop(0)
            return ['close'] if self.closed else None

    def show(self, title: str, items: list) -> None:
        lines = [f'view\t{_clean(title)}']
        for it in items:
            kind, ident, enabled, value, text, *rest = (*it, '')[:6] if len(it) < 6 else it
            options = rest[0] if rest else ''
            if isinstance(options, (list, tuple)):
                options = '|'.join((_clean(o).replace('|', '/') for o in options))
            lines.append('\t'.join(['item', kind, _clean(ident), '1' if enabled else '0', _clean(value), _clean(text), _clean(options)]))
        lines.append('end')
        text = '\n'.join(lines) + '\n'
        if text == self.shown:
            return
        self.shown = text
        with _out_lock:
            sys.stdout.write(text)
            sys.stdout.flush()

class HardwareError(RuntimeError):
    pass

def _hardware_facts() -> list[str]:
    try:
        if WIN:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, 'SOFTWARE\\Microsoft\\Cryptography', 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                guid = str(winreg.QueryValueEx(key, 'MachineGuid')[0]).strip()
            bios = subprocess.run(['powershell', '-NoProfile', '-Command', '(Get-CimInstance Win32_ComputerSystemProduct).UUID'], capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW).stdout.strip()
            facts = ['win', guid, bios]
        else:
            out = subprocess.run(['ioreg', '-rd1', '-c', 'IOPlatformExpertDevice'], capture_output=True, text=True, timeout=10).stdout
            value = lambda name: next((line.split('"')[3] for line in out.splitlines() if f'"{name}"' in line), '')
            facts = ['mac', value('IOPlatformUUID'), value('IOPlatformSerialNumber')]
    except Exception:
        raise HardwareError('140') from None
    blank = ('', '00000000-0000-0000-0000-000000000000', 'FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF', 'Not Available')
    if any((f.strip() in blank for f in facts[1:])):
        raise HardwareError('140')
    return facts
_device: dict = {}

def device_id() -> str:
    if 'id' not in _device:
        _device['id'] = hashlib.sha256(('clash-ai-device/2:' + '|'.join(_hardware_facts())).encode()).hexdigest()[:32]
    return _device['id']

def _path(*parts: str) -> str:
    return os.path.join(ROOT, *parts)

def _license() -> dict:
    try:
        with open(_path('license.json'), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}
HOME: dict = {'url': ''}

def _home_url(value) -> str:
    import re
    v = value[0] if isinstance(value, (list, tuple)) and value else value
    v = str(v or '').strip().rstrip('/')
    return v if re.fullmatch('https://[a-z0-9-]+\\.clashais\\.com', v) else ''

def set_home(value) -> bool:
    url = _home_url(value)
    if not url:
        return False
    changed = url != HOME['url'] or str(CONFIG.get('server', '')).rstrip('/') != url
    HOME['url'], CONFIG['server'] = (url, url)
    if changed:
        ROUTE['via'] = None
        lic = _license()
        if lic.get('token') and lic.get('home') != url:
            lic['home'] = url
            path = _path('license.json')
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 384), 'w', encoding='utf-8') as f:
                json.dump(lic, f)
        try:
            prepare_folder()
        except OSError:
            pass
    return True

def load_home() -> None:
    set_home(_license().get('home'))

def prepare_folder() -> None:
    os.makedirs(ROOT, exist_ok=True)
    cert = CONFIG.get('cert', '')
    if cert:
        with open(_path('server-cert.pem'), 'w', encoding='utf-8') as f:
            f.write(cert)
    with open(_path('servers.json'), 'w', encoding='utf-8') as f:
        json.dump({'servers': [{'url': CONFIG['server'], 'cert': 'server-cert.pem'}], **({'only': True} if HOME['url'] else {})}, f, indent=2)
    if not os.path.exists(_path('devices.json')):
        with open(_path('devices.json'), 'w', encoding='utf-8') as f:
            json.dump({'devices': [{'mumu': 0, 'name': 'Device 1', 'console': 8851}]}, f, indent=2)

class Refused(Exception):

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code
TRUST_ROOTS_HEX = '3082056b30820353a0030201020211008210cfb0d240e3594463e0bb63828b00300d06092a864886f70d01010b0500304f310b300906035504061302555331293027060355040a1320496e7465726e65742053656375726974792052657365617263682047726f7570311530130603550403130c4953524720526f6f74205831301e170d3135303630343131303433385a170d3335303630343131303433385a304f310b300906035504061302555331293027060355040a1320496e7465726e65742053656375726974792052657365617263682047726f7570311530130603550403130c4953524720526f6f7420583130820222300d06092a864886f70d01010105000382020f003082020a0282020100ade82473f41437f39b9e2b57281c87bedcb7df38908c6e3ce657a078f775c2a2fef56a6ef6004f28dbde68866c4493b6b163fd14126bbf1fd2ea319b217ed1333cba48f5dd79dfb3b8ff12f1219a4bc18a8671694a66666c8f7e3c70bfad292206f3e4c0e680aee24b8fb7997e94039fd347977c99482353e838ae4f0a6f832ed149578c8074b6da2fd0388d7b0370211b75f2303cfa8faeddda63abeb164fc28e114b7ecf0be8ffb5772ef4b27b4ae04c12250c708d0329a0e15324ec13d9ee19bf10b34a8c3f89a36151deac870794f46371ec2ee26f5b9881e1895c34796c76ef3b906279e6dba49a2f26c5d010e10eded9108e16fbb7f7a8f7c7e50207988f360895e7e237960d36759efb0e72b11d9bbc03f94905d881dd05b42ad641e9ac0176950a0fd8dfd5bd121f352f28176cd298c1a80964776e4737baceac595e689d7f72d689c50641293e593edd26f524c911a75aa34c401f46a199b5a73a516e863b9e7d72a712057859ed3e5178150b038f8dd02f05b23e7b4a1c4b730512fcc6eae050137c439374b3ca74e78e1f0108d030d45b7136b407bac130305c48b7823b98a67d608aa2a32982ccbabd83041ba2830341a1d605f11bc2b6f0a87c863b46a8482a88dc769a76bf1f6aa53d198feb38f364dec82b0d0a28fff7dbe21542d422d0275de179fe18e77088ad4ee6d98b3ac6dd27516effbc64f533434f0203010001a3423040300e0603551d0f0101ff040403020106300f0603551d130101ff040530030101ff301d0603551d0e0416041479b459e67bb6e5e40173800888c81a58f6e99b6e300d06092a864886f70d01010b05000382020100551f58a9bcb2a850d00cb1d81a6920272908ac61755c8a6ef882e5692fd5f6564bb9b8731059d321977ee74c71fbb2d260ad39a80bea17215685f1500e59ebcee059e9bac915ef869d8f8480f6e4e99190dc179b621b45f06695d27c6fc2ea3bef1fcfcbd6ae27f1a9b0c8aefd7d7e9afa2204ebffd97fea912b22b1170e8ff28a345b58d8fc01c954b9b826cc8a8833894c2d843c82dfee965705ba2cbbf7c4b7c74e3b82be31c822737392d1c280a43939103323824c3c9f86b255981dbe29868c229b9ee26b3b573a82704ddc09c789cb0a074d6ce85d8ec9efceabc7bbb52b4e45d64ad026cce572ca086aa595e315a1f7a4edc92c5fa5fbffac28022ebed77bbbe3717b9016d3075e46537c3707428cd3c4969cd599b52ae0951a8048ae4c3907cecc47a452952bbab8fbadd233537de51d4d6dd5a1b1c7426fe64027355ca328b7078de78d3390e7239ffb509c796c46d5b415b3966e7e9b0c963ab8522d3fd65be1fb08c284fe24a8a389daac6ae1182ab1a843615bd31fdc3b8d76f22de88d75df17336c3d53fb7bcb415fffdca2d06138e196b8ac5d8b37d775d533c09911ae9d41c1727584be0241425f67244894d19b27be073fb9b84f817451e17ab7ed9d23e2bee0d52804133c31039edd7a6c8fc60718c67fde478e3f289e0406cfa5543477bdec899be91743df5bdb5ffe8e1e57a2cd409d7e6222dade18273082021b308201a1a003020102021041d29dd172eaeea780c12c6ce92f8752300a06082a8648ce3d040303304f310b300906035504061302555331293027060355040a1320496e7465726e65742053656375726974792052657365617263682047726f7570311530130603550403130c4953524720526f6f74205832301e170d3230303930343030303030305a170d3430303931373136303030305a304f310b300906035504061302555331293027060355040a1320496e7465726e65742053656375726974792052657365617263682047726f7570311530130603550403130c4953524720526f6f742058323076301006072a8648ce3d020106052b8104002203620004cd9bd59f80830aec094af3164a3e5ccf77acde67050d1d07b6dc16fb5a8b14dbe27160c4ba459511898eea06dff72a161ca4b9c5c532e003e01e8218388bd745d80a6a6ee60077fb02517d22d80a6e9a5b77dff0fa41ec39dc75ca68070c1feaa3423040300e0603551d0f0101ff040403020106300f0603551d130101ff040530030101ff301d0603551d0e041604147c4296aede4b483bfa92f89e8ccf6d8ba9723795300a06082a8648ce3d040303036800306502307b794e465084c24487461b4570ff5899def4fda4d255a6202d74d634bc41a3505f012756b4be277506af122e75988dfc0231008bf5776cd4c865aae00b2cee149d2737a4f953a551e42983d7f890315b429f0af5feae0068e78c490fb66f5b5b15f2e7308205573082033fa003020102020d0203e5936f31b01349886ba217300d06092a864886f70d01010c05003047310b300906035504061302555331223020060355040a1319476f6f676c65205472757374205365727669636573204c4c43311430120603550403130b47545320526f6f74205231301e170d3136303632323030303030305a170d3336303632323030303030305a3047310b300906035504061302555331223020060355040a1319476f6f676c65205472757374205365727669636573204c4c43311430120603550403130b47545320526f6f7420523130820222300d06092a864886f70d01010105000382020f003082020a0282020100b611028b1ee3a1779b3bdcbf943eb795a7403ca1fd82f97d32068271f6f68c7ffbe8dbbc6a2e9797a38c4bf92bf6b1f9ce841db1f9c597deefb9f2a3e9bc12895ea7aa52abf82327cba4b19c63dbd7997ef00a5eeb68a6f4c65a470d4d1033e34eb113a3c8186c4becfc0990df9d6429252307a1b4d23d2e60e0cfd20987bbcd48f04dc2c27a888abbbacf5919d6af8fb007b09e31f182c1c0df2ea66d6c190eb5d87e261a45033db079a49428ad0f7f26e5a808fe96e83c689453ee833a882b159609b2e07a8c2e75d69ceba756648f964f68ae3d97c2848fc0bc40c00b5cbdf687b3356cac18507f84e04ccd92d320e933bc5299af32b529b3252ab448f972e1ca64f7e682108de89dc28a88fa38668afc63f901f978fd7b5c77fa7687faecdfb10e799557b4bd26efd601d1eb160abb8e0bb5c5c58a55abd3acea914b29cc19a432254e2af16544d002ceaace49b4ea9f7c83b0407be743aba76ca38f7d8981fa4ca5ffd58ec3ce4be0b5d8b38e45cf76c0ed402bfd530fb0a7d53b0db18aa203de31adcc77ea6f7b3ed6df912212e6befad832fc1063145172de5dd61693bd296833ef3a66ec078a26df13d757657827de5e491400a2007f9aa821b6a9b195b0a5b90d1611dac76c483c40e07e0d5acd563cd19705b9cb4bed394b9cc43fd255136e24b0d671faf4c1bacced1bf5fe8141d800983d3ac8ae7a98371805950203010001a3423040300e0603551d0f0101ff040403020186300f0603551d130101ff040530030101ff301d0603551d0e04160414e4af2b26711a2b4827852f52662ceff08913713e300d06092a864886f70d01010c050003820201009faa4226db0b9bbeff1e96922e3ea2654a6a98ba22cb7dc13ad8820a06c6f6a5dec04e876679a1f9a6589caaf9b5e660e7e0e8b11e4241330b373dce897015cab524a8cf6bb5d2402198cf2234cf3bc52284e0c50e8a7c5d88e43524ce9b3e1a541e6edbb287a7fcf3fa815514620a59a92205313e82d6eedb5734bc3395d3171be827a28b7b4e261a7a5a64b6d1ac37f1fda0f338ec72f011759dcb34528de6766b17c6df86ab278e492b7566811021a6ea3ef4ae25ff7c15dece8c253fca62700af72f096607c83f1cfcf0db4530df6288c1b50f9dc39f4ade595947c5872236e682a7ed0ab9e207a08d7b7a4a3c71d2e203a11f3207dd1be442ce0c00456180b50b20592978bdf955cb63c53c4cf4b6ffdb6a5f316b999e2cc16b50a4d7e61814bd853f67ab469fa0ff42a73a7f5ccb5db0701d2b34f5d476090ceb784c5905f33342c36115101b774dce228cd485f2457db753eaef405a940a5c205f4e405d622276dfffce61bd8c2378d23702e08eded1113789f6bfed490762ae92ec401aaf1409d9d04eb2a2f7beeeeed8ffdc1a2ddeb83671e2fc79b79425d148735ba135e7b3996775c1193a2b474ed3428efd31c81666dad20c3cdbb38ec9a10d800f7b167714bfffdb0994b293bc205815e9db7143f3de10c300dca82a95b6c2d63f906b76db6cfe8cbcf270350cdc991935dcd7c84663d53671ae57fbb7826ddc308205573082033fa003020102020d0203e5aec58d04251aab1125aa300d06092a864886f70d01010c05003047310b300906035504061302555331223020060355040a1319476f6f676c65205472757374205365727669636573204c4c43311430120603550403130b47545320526f6f74205232301e170d3136303632323030303030305a170d3336303632323030303030305a3047310b300906035504061302555331223020060355040a1319476f6f676c65205472757374205365727669636573204c4c43311430120603550403130b47545320526f6f7420523230820222300d06092a864886f70d01010105000382020f003082020a0282020100cedefda6fbecec14343c07065a6c59f71935ddf7c19d55aad3cd3ba49372ef0afa6d9df6f085805ba148529f39c5b7ee28acefcb766814b9dfad016c991fc4221d9ffe7277e02c5bafe404bf4f72a01a3498e83968ec95257b76a1e669b98519bd898cfeaded36ea73bcff83e2cb7dc1d2ce4ab38d059e8b4993dfc15bd06e5ef02e302e82fcfabcb4170a48e5889bc59b6bdeb0cab403f0daf490b86564f75c4cade87e665e99d7b8c23ec8d0139dadeee4457b8955f78a1f62528412b3c24097e38a1f4791a6745ad2f8b1632810b8b309b8567740a2269879c6fedf25ee3ee5a07fd4610f514b3c3f8cdae17074d8c268a1f9c10ce9a1e27fbb553c7606ee6a4ecc9288304d9abd4f0b489a84b598a3d5fb73c15761dd28567513ae878ee70c51091075884cbc8df97b3cd422481f2adceb6bbb44b1cb33713246afad4af18ce8743aace71a227380d230f72542c7223b3b12ad962ec6c37607aa20b7354957e99249e876167231672b967e8aa3c7945622bf6a4b7e0121b22332dfe49a446d595b5df500a01c9bc678978d90ff9bc8aab4af1151395ed9fb67add55b119d329a1bbdd5ba5ba5c9cb25695355275ce0ca36cb8861fb1eb7d0cbee16fbd3a64cde92a5d4e2dff50654de2e9d4bb49330aa81cedd1adc51730d4f70e9e5b616211979b2e6890b7564cad5abbc09c118a1ffd454a1853cfd142403b287d3a4b70203010001a3423040300e0603551d0f0101ff040403020186300f0603551d130101ff040530030101ff301d0603551d0e04160414bbffca8e239f4f99cadbe268a6a51527171ed90e300d06092a864886f70d01010c050003820201001fcaceddc7bea19fd9274c0bdc1798116a88de3de6715672b29e1a4e9cd52b98245d9b6b7bb0338209bddf2546ea989eb61bfe833cd26261c104edcee0c5c9c8131355e7a863ad8c7b01fe7730e1ce689b05f812ee7931a0414535280a71a4244f8cdc3c82075f66dc7d10fe0c61b30595eee1ae810fa8f8c78f4da82302266b1d835255ceb52f00ca8040e0e174ac60f587809dae3664915db06818ea8a61c977a897c4c9c7a5fc554bf3f07fb9653d2768d0cc6bfa539de1911ac95d1a966d3287ed0320c802ce5abed9eafdb24dc42f1bdf5f7af5f88bc6ee313a255155678d64327be99ec382ba2a2de91eb4e04806a2fc67af1f220273fb200aaf9d544ba1cdff6047b03f5def1b56bd9721962d0ad15e9d3802476cb9f4f62325b8a06a9a2b7708fac4b128902658083ce27eaad73d6fba31880a05eb27b5a149eea045547be62765992021a8a3bcfb1896bb526f0ced83514ce959e22060c5c26592828cf3101f0e8a97be77826d3f8f1d5dbc4927bdcc4f0fe1ce76860423c5c08c125bfddb84a024f148ff647cd0be5c16d1ef99adc01ffbcbaebc3822062664dada970e3f281544a84f00caf09acccf746ab43e3ceb95ecb5d35ad88199e9431837ebb3bbd1586241f366d28faa78955420c35a2e742bd5d1be1869c0acd5a4cf39ba51840365e962c062fed84d5596e2d011fa483411ec9eed051de4c8d61d86cb308202093082018ea003020102020d0203e5b882eb20f825276d3d66300a06082a8648ce3d0403033047310b300906035504061302555331223020060355040a1319476f6f676c65205472757374205365727669636573204c4c43311430120603550403130b47545320526f6f74205233301e170d3136303632323030303030305a170d3336303632323030303030305a3047310b300906035504061302555331223020060355040a1319476f6f676c65205472757374205365727669636573204c4c43311430120603550403130b47545320526f6f742052333076301006072a8648ce3d020106052b81040022036200041f4f338733298aa184decbc721584189ea569d2b4b85c61d4c27bc7f2651726fe29fd6a3cacc4514468badef7e868cecb17e2fffa9719d1884450441556e2bea267fbb9001e34b19bae454964509b1d56c9144ad84138e9a8c0d800c32f6e027a3423040300e0603551d0f0101ff040403020186300f0603551d130101ff040530030101ff301d0603551d0e04160414c1f126baa02dae8581cfd3f12a12bdb80a67fdbc300a06082a8648ce3d0403030369003066023100f6e12095147b54a3901611bf84c8ea6f6b179e1e4698209b9fd30dd9acd32fcd7cf85b2e55bbbfdd92f7a40cdc31e1a2023100fc976666e543161383ddc7df2fbe1438ed01ceb1171a1175e9bd038f267e84e5c960a695d75459b7e7112c89d4b9ee17308202093082018ea003020102020d0203e5c068ef631a9c72905052300a06082a8648ce3d0403033047310b300906035504061302555331223020060355040a1319476f6f676c65205472757374205365727669636573204c4c43311430120603550403130b47545320526f6f74205234301e170d3136303632323030303030305a170d3336303632323030303030305a3047310b300906035504061302555331223020060355040a1319476f6f676c65205472757374205365727669636573204c4c43311430120603550403130b47545320526f6f742052343076301006072a8648ce3d020106052b8104002203620004f37473a7688b60ae43b835c581307b4b499dfbc161cee6de46bd6bd5611835ae40dd73f78991305aeb3cee857ca240763ba9c6b847d82ae792916a73e9b172399f299fa298d35f5e5886650fa1846506d1dc8bc9c773c88c6a2fe5c4abd11d8aa3423040300e0603551d0f0101ff040403020186300f0603551d130101ff040530030101ff301d0603551d0e04160414804cd6eb74ff4936a3d5d8fcb53ec56af0941d8c300a06082a8648ce3d0403030369003066023100e840ff83de03f49fae1d7aa72eb9af4ff6831d0e2d85011dd1d96aec0fc2afc75e565e5cd51c5822280bf730b62fb17c023100f0613ca7f4a082e321d5841d73869c2dafca349bf19fb92336e2bc60039d80b39a56c8e1e2bb1479cacd21d494b54943'

def _domain_context():
    ctx = ssl.create_default_context()
    try:
        ctx.load_verify_locations(cadata=bytes.fromhex(''.join(TRUST_ROOTS_HEX)))
    except (ssl.SSLError, ValueError):
        pass
    return ctx

def _context():
    import ipaddress
    from urllib.parse import urlsplit as _split
    try:
        ipaddress.ip_address(_split(CONFIG['server']).hostname or '')
    except ValueError:
        return _domain_context()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cadata=CONFIG['cert'])
    ctx.check_hostname = False
    return ctx
ROUTE: dict = {'via': None}

def system_proxy():
    try:
        import urllib.request
        found = urllib.request.getproxies()
        proxy = found.get('https') or found.get('http')
    except Exception:
        return None
    if not proxy:
        return None
    from urllib.parse import urlsplit
    parts = urlsplit(proxy if '://' in proxy else 'http://' + proxy)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        return None
    return (parts.hostname, parts.port or 8080)
CLOUDFLARE_V4 = ('104.21.25.106', '172.67.134.5')

def _ours(host: str) -> bool:
    return host == 'clashais.com' or host.endswith('.clashais.com')

def _resolve(host: str, port: int, wait: float=5.0) -> list:
    import socket
    import threading
    found = []

    def work():
        try:
            found.extend(((info[0], info[4]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
        except OSError:
            pass
    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(wait)
    return list(found)

def _create_connection(address, timeout=None, source_address=None, *args, **kwargs):
    import socket
    host, port = (address[0], address[1])
    tries = sorted(_resolve(host, port), key=lambda a: a[0] != socket.AF_INET)
    if _ours(host):
        tries += [(socket.AF_INET, (ip, port)) for ip in CLOUDFLARE_V4 if (socket.AF_INET, (ip, port)) not in tries]
    per = min(5.0, timeout) if timeout else 5.0
    last = None
    for family, where in tries:
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.settimeout(per)
            if source_address:
                sock.bind(source_address)
            sock.connect(where)
            sock.settimeout(timeout)
            return sock
        except OSError as error:
            last = error
            sock.close()
    raise last or OSError(f'{host}: no address')

def connection(url, timeout: float, via, context):
    import http.client
    port = url.port or (443 if url.scheme == 'https' else 80)
    host, hport = via if via else (url.hostname, port)
    conn = http.client.HTTPSConnection(host, hport, timeout=min(timeout, 15), context=context) if url.scheme == 'https' else http.client.HTTPConnection(host, hport, timeout=min(timeout, 15))
    if via:
        conn.set_tunnel(url.hostname, port)
    else:
        conn._create_connection = _create_connection
    conn.connect()
    conn.sock.settimeout(timeout)
    return conn
BACKUP = {'https://api.clashais.com': 'https://eu-api.clashais.com', 'https://eu-api.clashais.com': 'https://api.clashais.com'}
PREFER = {'url': '', 'until': 0.0}
REACHED = {'at': 0.0}

class _Away(Exception):
    pass

def call(path: str, body: bytes | None=None, headers: dict | None=None, timeout: float=30, server: str | None=None):
    if server:
        try:
            return _call_one(server, path, body, headers, timeout)
        except _Away:
            raise Refused('131') from None
    try:
        return _call_order(path, body, headers, timeout)
    except Refused as refused:
        if refused.code == '150' and set_home(getattr(refused, 'use', '')):
            return _call_order(path, body, headers, timeout)
        raise

def _call_order(path: str, body: bytes | None, headers: dict | None, timeout: float):
    main = str(CONFIG.get('server', '')).rstrip('/')
    other = None if HOME['url'] else BACKUP.get(main)
    order = [main] + ([other] if other else [])
    if other and PREFER['url'] == other and (time.time() < PREFER['until']):
        order.reverse()
    said = None
    for url in order:
        try:
            result = _call_one(url, path, body, headers, timeout, pinned=url == main)
        except _Away:
            continue
        except Refused as refused:
            if url != main and main in order[order.index(url) + 1:]:
                said = refused
                continue
            raise
        if url == main:
            PREFER.update(url='', until=0.0)
        else:
            PREFER.update(url=url, until=time.time() + 600)
        return result
    if said is not None:
        raise said
    raise Refused('131')

def _call_one(server: str, path: str, body: bytes | None, headers: dict | None, timeout: float, pinned: bool=False):
    from urllib.parse import urlsplit
    url = urlsplit(server)
    try:
        sent = {'X-Device': device_id(), 'X-Platform': CONFIG.get('platform', 'win' if WIN else 'mac'), **(headers or {})}
    except HardwareError:
        raise Refused('140') from None
    routes = [ROUTE['via']]
    if ROUTE['via'] is not None:
        routes.append(None)
    elif (proxy := system_proxy()) is not None:
        routes.append(proxy)
    reply = data = None
    for via in routes:
        try:
            conn = connection(url, timeout, via, (_context() if pinned else _domain_context()) if url.scheme == 'https' else None)
            conn.request('POST' if body is not None else 'GET', path, body=body, headers=sent)
            reply = conn.getresponse()
            data = reply.read()
            conn.close()
            ROUTE['via'] = via
            break
        except Exception:
            reply = None
            continue
    if reply is not None and reply.status >= 500 and (not data.lstrip().startswith(b'{')):
        reply = None
    if reply is None:
        raise _Away(server)
    REACHED['at'] = time.time()
    if reply.status >= 400:
        use = ''
        try:
            said = json.loads(data)
            code = str(said.get('code') or '199')
            use = said.get('use') or '' if code == '150' else ''
        except (ValueError, AttributeError):
            code = '199'
        refused = Refused(code)
        refused.use = use
        raise refused
    return (data, reply.headers)

def activate(code: str) -> None:
    body = json.dumps({'code': code.strip().upper(), 'device_id': device_id(), 'device_name': socket.gethostname()})
    answer = json.loads(call('/activate', body.encode(), {'Content-Type': 'application/json'})[0])
    path = _path('license.json')
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 384), 'w', encoding='utf-8') as f:
        json.dump({'token': answer['token'], 'device_id': device_id(), 'license': answer.get('license'), 'activated': time.strftime('%Y-%m-%d %H:%M'), **({'home': HOME['url']} if HOME['url'] else {})}, f)
    try:
        os.chmod(path, 384)
    except OSError:
        pass
    if answer.get('home'):
        set_home(answer['home'])

def fetch_core() -> bytes:
    token = _license().get('token') or ''
    if not token:
        raise Refused('101')
    data, headers = call('/core', headers={'X-Key': token}, timeout=300)
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    try:
        manifest = base64.b64decode(headers.get('X-Manifest', ''))
        Ed25519PublicKey.from_public_bytes(base64.b64decode(CONFIG['release_key'])).verify(base64.b64decode(headers.get('X-Signature', '')), manifest)
        facts = json.loads(manifest)
        key = HKDF(hashes.SHA256(), 32, b'clash-ai-core/1', manifest).derive(token.encode())
        archive = AESGCM(key).decrypt(data[:12], data[12:], manifest)
    except Exception:
        raise Refused('130') from None
    if facts.get('platform') != CONFIG.get('platform') or facts.get('size') != len(archive) or facts.get('sha256') != hashlib.sha256(archive).hexdigest():
        raise Refused('130')
    return archive
FILES: dict[str, bytes] = {}
DIRS: dict[str, set] = {}
LOWER: dict[str, str] = {}

def unpack(archive: bytes) -> None:
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar.getmembers():
            name = member.name.lstrip('./')
            if not member.isfile() or '..' in name.split('/') or '__pycache__' in name:
                continue
            FILES[name] = tar.extractfile(member).read()
    for name in FILES:
        parts = name.split('/')
        for i in range(len(parts)):
            DIRS.setdefault('/'.join(parts[:i]), set()).add(parts[i])
    LOWER.update({n.lower(): n for n in (*FILES, *DIRS)})
    os.environ['CLASHAI_IN_MEMORY'] = '1'
_ROOTS: dict = {}

def _roots() -> tuple:
    if _ROOTS.get('for') != ROOT:
        given = os.path.normpath(ROOT)
        _ROOTS.update({'for': ROOT, 'roots': (given,)})
        real = os.path.normpath(os.path.realpath(ROOT))
        if real != given:
            _ROOTS['roots'] = (given, real)
    return _ROOTS['roots']

def _rel(path) -> str | None:
    try:
        path = os.fspath(path)
    except TypeError:
        return None
    if isinstance(path, bytes):
        path = path.decode('utf-8', 'surrogateescape')
    if not isinstance(path, str):
        return None
    full = os.path.normpath(path if os.path.isabs(path) else os.path.join(os.getcwd(), path))
    for root in _roots():
        if full.lower().startswith(root.lower()) if WIN else full.startswith(root):
            break
    else:
        return None
    rest = full[len(root):].replace('\\', '/').strip('/')
    if rest in FILES or rest in DIRS:
        return rest
    return LOWER.get(rest.lower()) if WIN else None
_real = {'open': builtins.open, 'stat': os.stat, 'lstat': os.lstat, 'listdir': os.listdir, 'scandir': os.scandir, 'access': os.access}

def _disk_stat(path):
    try:
        return _real['stat'](path)
    except (OSError, ValueError, TypeError):
        return None

def _on_disk(path) -> bool:
    return _disk_stat(path) is not None

def _fake_stat(rel: str) -> os.stat_result:
    if rel in FILES:
        return os.stat_result((_stat.S_IFREG | 292, 0, 0, 1, 0, 0, len(FILES[rel]), 0, 0, 0))
    return os.stat_result((_stat.S_IFDIR | 365, 0, 0, 1, 0, 0, 0, 0, 0, 0))

def _open(file, mode='r', buffering=-1, encoding=None, errors=None, newline=None, closefd=True, opener=None):
    rel = _rel(file) if isinstance(file, (str, bytes, os.PathLike)) else None
    if rel is not None and rel in FILES and (not any((c in mode for c in 'wax+'))):
        raw = io.BytesIO(FILES[rel])
        if 'b' in mode:
            return raw
        return io.TextIOWrapper(raw, encoding=encoding or 'utf-8', errors=errors, newline=newline)
    return _real['open'](file, mode, buffering, encoding, errors, newline, closefd, opener)

def _os_stat(path, *args, **kw):
    rel = _rel(path) if not isinstance(path, int) else None
    if rel is not None and (not _on_disk(path)):
        return _fake_stat(rel)
    return _real['stat'](path, *args, **kw)

def _os_lstat(path, *args, **kw):
    rel = _rel(path) if not isinstance(path, int) else None
    if rel is not None and (not _on_disk(path)):
        return _fake_stat(rel)
    return _real['lstat'](path, *args, **kw)

def _virtual_names(path) -> list[str]:
    rel = _rel(path)
    return sorted(DIRS.get(rel, ())) if rel is not None and rel in DIRS else []

def _listdir(path='.'):
    names = _virtual_names(path)
    try:
        real = _real['listdir'](path)
    except OSError:
        if not names:
            raise
        real = []
    return sorted(set(real) | set(names)) if names else real

class _Entry:

    def __init__(self, folder: str, name: str):
        self.name = name
        self.path = os.path.join(folder, name)

    def is_dir(self, *, follow_symlinks=True):
        return os.path.isdir(self.path)

    def is_file(self, *, follow_symlinks=True):
        return os.path.isfile(self.path)

    def is_symlink(self):
        return False

    def is_junction(self):
        return False

    def stat(self, *, follow_symlinks=True):
        return os.stat(self.path)

    def inode(self):
        return 0

    def __fspath__(self):
        return self.path

class _Scan:

    def __init__(self, entries):
        self.entries = iter(entries)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self.entries)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass

def _scandir(path='.'):
    names = _virtual_names(path)
    if not names:
        return _real['scandir'](path)
    folder = os.fspath(path)
    try:
        real = _real['listdir'](path)
    except OSError:
        real = []
    return _Scan([_Entry(folder, n) for n in sorted(set(real) | set(names))])

def _exists(path):
    return _rel(path) is not None or _on_disk(path)

def _isfile(path):
    rel = _rel(path)
    if rel is not None and rel in FILES:
        return True
    st = _disk_stat(path)
    return st is not None and _stat.S_ISREG(st.st_mode)

def _isdir(path):
    rel = _rel(path)
    if rel is not None and rel in DIRS and (rel not in FILES):
        return True
    st = _disk_stat(path)
    return st is not None and _stat.S_ISDIR(st.st_mode)

def _access(path, mode, *args, **kw):
    rel = _rel(path) if not isinstance(path, int) else None
    if rel is not None and (not mode & os.W_OK) and (not _on_disk(path)):
        return True
    return _real['access'](path, mode, *args, **kw)

def _getsize(path):
    rel = _rel(path)
    if rel is not None and rel in FILES and (not _on_disk(path)):
        return len(FILES[rel])
    st = _disk_stat(path)
    if st is None:
        raise FileNotFoundError(path)
    return st.st_size

def _makedirs(name, mode=511, exist_ok=False):
    name = os.fspath(name)
    head, tail = os.path.split(name)
    if not tail:
        head, tail = os.path.split(head)
    if head and tail and (not _on_disk(head)):
        _makedirs(head, exist_ok=True)
    try:
        os.mkdir(name, mode)
    except OSError:
        st = _disk_stat(name)
        if not exist_ok or st is None or (not _stat.S_ISDIR(st.st_mode)):
            raise

class Finder:

    @staticmethod
    def _candidates(fullname: str, path):
        tail = fullname.rpartition('.')[2]
        for entry in path if path is not None else sys.path:
            rel = _rel(entry) if isinstance(entry, str) else None
            if rel is None:
                continue
            base = f'{rel}/{tail}' if rel else tail
            yield base

    def find_spec(self, fullname, path=None, target=None):
        for base in self._candidates(fullname, path):
            if f'{base}/__init__.py' in FILES:
                spec = importlib.util.spec_from_loader(fullname, Loader(f'{base}/__init__.py'), is_package=True)
                spec.origin = _path(*f'{base}/__init__.py'.split('/'))
                spec.has_location = True
                spec.submodule_search_locations = [_path(*base.split('/'))]
                return spec
            if f'{base}.py' in FILES:
                spec = importlib.util.spec_from_loader(fullname, Loader(f'{base}.py'))
                spec.origin = _path(*f'{base}.py'.split('/'))
                spec.has_location = True
                return spec
        return None

class Namespaces(Finder):

    def find_spec(self, fullname, path=None, target=None):
        for base in self._candidates(fullname, path):
            if base in DIRS and base not in FILES:
                spec = importlib.machinery.ModuleSpec(fullname, None, is_package=True)
                spec.submodule_search_locations = [_path(*base.split('/'))]
                return spec
        return None

class Loader:

    def __init__(self, rel: str):
        self.rel = rel

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        module.__file__ = _path(*self.rel.split('/'))
        code = compile(FILES[self.rel], module.__file__, 'exec', dont_inherit=True)
        exec(code, module.__dict__)

    def get_source(self, fullname):
        return FILES[self.rel].decode('utf-8', 'replace')

def install() -> None:
    _roots()
    builtins.open = io.open = _open
    os.stat, os.lstat, os.listdir, os.scandir, os.access = (_os_stat, _os_lstat, _listdir, _scandir, _access)
    os.makedirs = _makedirs
    os.path.exists, os.path.isfile, os.path.isdir, os.path.getsize = (_exists, _isfile, _isdir, _getsize)
    sys.meta_path.insert(0, Finder())
    sys.meta_path.append(Namespaces())
    import linecache
    real_get = linecache.getlines

    def getlines(filename, module_globals=None):
        rel = _rel(filename)
        if rel in FILES:
            return FILES[rel].decode('utf-8', 'replace').splitlines(True)
        return real_get(filename, module_globals)
    linecache.getlines = getlines
    os.chdir(ROOT)
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)

def run_file(rel: str, argv: list[str]) -> None:
    import types
    main = types.ModuleType('__main__')
    main.__file__ = _path(*rel.split('/'))
    main.__builtins__ = builtins
    sys.modules['__main__'] = main
    sys.argv = [main.__file__, *argv]
    sys.path.insert(0, os.path.dirname(main.__file__))
    exec(compile(FILES[rel], main.__file__, 'exec', dont_inherit=True), main.__dict__)

def spawn(rel: str, argv: list[str] | None=None, env: dict | None=None, archive: bytes=b''):
    config = json.dumps({**CONFIG, 'mode': 'run', 'target': rel, 'argv': argv or []}).encode()
    python = sys.executable
    if WIN and python.lower().endswith('python.exe') and os.path.exists(python[:-10] + 'pythonw.exe'):
        python = python[:-10] + 'pythonw.exe'
    process = subprocess.Popen([python, '-I', '-c', BOOT], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=ROOT, env={**os.environ, **(env or {})}, creationflags=NO_WINDOW | (512 if WIN else 0))
    for part in (SOURCE, config, archive or ARCHIVE[0]):
        process.stdin.write(b'%d\n' % len(part) + part)
    process.stdin.flush()
    return process
ARCHIVE: list = [b'']

def _watch_parent() -> None:
    try:
        while _IN.read(65536):
            pass
    finally:
        os._exit(0)
WORDS = {'116': 'Updating Clash AI...', '117': "Clash Royale just updated to a new version. We're updating Clash AI for it; it will start working again by itself once our update is out. Nothing to do on your side.", '146': 'Game is outdated. Please update Clash Royale (Google Play Store), then press Start consoles.', '102': 'Error 102: This key belongs to another computer. One key works on one computer.', '104': 'Error 104: This key is in use on another computer right now.', '105': 'Error 105: The player in the game is not one linked to this key. Log in with a linked player, or switch the key to the player in the game.', '108': 'Error 108: A player ID can only be linked in a Training Camp battle.', '109': 'Error 109: This subscription is switched off.', '110': 'Error 110: Your subscription has ended.', '111': 'Error 111: This model is not part of your subscription.', '112': "Error 112: Today's play time is used up. It starts again at 00:00 UTC.", '113': "Error 113: Today's limit is reached. It starts again at 00:00 UTC.", '115': 'Error 115: Too many consoles at once for this subscription.', '118': 'Error 118: The server is full right now. Try again in a few minutes.', '123': 'Error 123: This code is already in use on as many computers as it allows.', '141': 'Less than 10 minutes of Clash AI time left.', '142': 'Error 142: The test time is used up.', '143': 'Error 143: This computer already used a test code.', '144': 'Error 144: This player ID already used a test code.', '145': 'Error 145: This code was already used. A code works once, on one computer.', '150': 'Error 150: This key plays on its own Clash AI server. Close Clash AI and open it again.', '207': 'Running a little slow right now.', '210': 'The game has frozen: Clash Royale lost its connection to its own servers (your internet or VPN), not Clash AI. It goes on by itself when the game reconnects.'}

def words(code: str) -> str:
    return WORDS.get(code) or f'Error {code}'
HELP = {'101': 'Your key is not valid on this computer (never activated here, or the computer was removed). Enter your activation code again.', '102': 'This key is on another computer now. One key works on one computer; it can be moved once a day.', '104': 'The internet address of this computer changed while it was playing (a VPN that switched, a phone hotspot beside your home line, a second line). Keep one connection while Clash AI plays, wait a minute, then start the next battle. If the key is open on a second computer, close Clash AI there.', '105': 'The player in the game is not the one linked to your key. Log in with the linked player, or switch your key to the player in the game.', '106': 'No player linked yet: play one Training Camp battle with Clash AI open.', '107': 'Your player could not be read yet, or the console has not checked in yet. It usually passes by itself within a minute.', '108': 'A player ID can only be linked in a Training Camp battle - a normal (ladder) battle was started. Keep Clash AI open with the consoles running, then in Clash Royale start Training Camp from the battle menu (not the big Battle button). Clash AI links your player in its first seconds; after that it plays your normal battles.', '109': 'Your subscription is switched off. To ask why, send a report from the Help page.', '110': 'Your subscription has ended. Renew it (your player and this computer stay as they are), or enter a new code.', '111': 'That model is not part of your subscription. Pick another one.', '112': "Today's play time for your subscription is used up. It starts again at 00:00 UTC.", '113': "Today's play limit for this computer is reached (it counts all your emulators together). It starts again at 00:00 UTC. We are raising this limit - sorry about that.", '114': 'The console has not checked in. Stop the consoles and start them again.', '115': 'Too many consoles at once for your subscription. Close one.', '116': 'Clash AI is updating itself. Wait a minute.', '117': 'Clash Royale was updated and Clash AI is being updated for it. Nothing to do but wait: this line goes away when Clash AI is ready.', '118': 'The server is full right now. Try again in a few minutes.', '119': 'Too many decisions at once from your computer: some moves were skipped. It passes by itself.', '120': 'Too many wrong keys from your internet address: wait 10 minutes.', '121': 'Wrong activation code. Check it: after CAI- a code never contains 0, O, 1 or I.', '122': 'Too many activation tries from your internet address: wait a minute, then try again.', '123': 'This key is on as many computers as it allows. On the computer that has the key, open Clash AI and go to Account: press "Use this key on another computer", then enter the key here again. No such button there? Go to Help, press Check my Clash AI and send us one line that you want the key on your new computer.', '124': 'Too many downloads or starts in an hour. Wait an hour and try again.', '125': 'Clash AI could not be downloaded right now. Try again later.', '130': 'Clash AI could not check the files it downloaded. Download Clash AI again from discord.gg/clashai and install it over the old one; if it repeats, open a Technical issue ticket at discord.gg/clashai.', '132': 'Python or its libraries could not be downloaded. Try again in a few minutes; if it repeats, open a Technical issue ticket at discord.gg/clashai.', '133': 'The downloaded Python did not pass its check. Delete the runtime folder (Windows: %LOCALAPPDATA%\\Clash AI\\runtime, Mac: ~/Library/Application Support/Clash AI/runtime) and start Clash AI again; if it repeats, download Clash AI again.', '134': 'Python or its libraries could not be unpacked. You need Windows 10 version 1803 or newer and free disk space; an antivirus may be blocking it.', '136': 'Clash AI stopped unexpectedly. Press Continue and it starts again. It was reported to us automatically: nothing to send us.', '141': 'Less than 10 minutes of Clash AI time left (your subscription or test time ends soon). A subscription is renewed on the Account page.', '142': 'The test time is used up. Buy a week or a month in the shop.', '143': 'This computer already used a test code: there is one test per computer.', '144': 'This Clash Royale player already used a test code: there is one test per player.', '145': 'This code no longer works here: it was already used, or a newer code replaced it. Copy your newest key from your ticket at discord.gg/clashai. If that one says 145 too, open a Technical issue ticket at discord.gg/clashai.', '146': 'Your Clash Royale is older than the version Clash AI supports. Update Clash Royale from the Google Play Store in MuMu, then press Start consoles.', '147': 'Usually this means a short server update (maintenance): your code and key are fine. Wait a few minutes and restart Clash AI. (Only if you just typed a code: that text is not a test code.)', '148': 'That test code was already used (each test code works once). Test codes from giveaways are often taken within minutes. To keep playing, buy a week or month key at discord.gg/clashai.', '149': 'A test is already running on your subscription. Wait until it ends.', '151': "Clash AI's check with the server is taking too long. It tries again by itself. Check your internet, turn off VPN or allow Clash AI in your firewall; if it stays, close and reopen Clash AI.", '155': "This isn't the official Clash AI. Get the official app at clashais.com.", '199': 'Something went wrong on our server. Clash AI tries again by itself; nothing to send us.', '201': 'Your MuMu device is not reachable (closed or restarting). Clash AI reconnects by itself; if it stays like that, restart the MuMu device.', '202': 'Another program already reads this MuMu device. Close any other bot, console or script that uses this device.', '203': 'Clash Royale is not running on the device. Wait: Clash AI opens the game by itself.', '204': 'Clash AI cannot read the game right now and is reconnecting. Wait; if it stays, restart Clash Royale.', '205': 'The game has not answered for a few seconds (the device may be frozen). Restart the MuMu device.', '206': 'The reader could not start on your MuMu device. Restart the MuMu device, then press Start consoles. It was reported to us automatically: nothing to send us.', '207': 'Playing, but moves arrive late: the connection between this computer and our server is slow (often a VPN or a busy network). Clash AI keeps playing. With a VPN, choose a server near you or turn it off.', '208': 'Something in this battle could not be shown to the AI. Nothing to do. It was reported to us automatically: nothing to send us.', '209': 'The MuMu screen is not 900 x 2000. In MuMu: Display, Custom 900 x 2000, DPI 300, then restart the device.', '221': 'MuMu Player is not installed. Install MuMu Player (Windows: MuMu Player 12 or newer; Mac: MuMu Player Pro), then press Start consoles.', '222': 'The MuMu device is not running. Open MuMu, start the device (or choose the right one under MuMu device), then press Start consoles.', '223': "Your MuMu device is not rooted. In MuMu, open the device's settings, turn Root permission on, restart the device, then press Start consoles.", '224': 'The MuMu screen is not 900 x 2000. Close Clash Royale on the device and press Start consoles (Clash AI then sets the screen itself), or set it in MuMu: Display, Custom 900 x 2000, DPI 300.', '225': 'Clash Royale is not installed on this MuMu device. Install it from Google Play (not the MuMu App Store) and log in, then press Start consoles.', '226': "Clash AI's tools could not be copied to the MuMu device. Restart the MuMu device, then press Start consoles.", '227': "A console could not start. On a Mac: tonight's update had a bug, fixed in Mac 2026.11.19.0911 - quit Clash AI fully (Cmd+Q) and open it again. On Windows: press Stop consoles, quit Clash AI, open it again and press Start consoles; still 227? restart the computer, open MuMu first, then Clash AI.", '228': 'No MuMu device is ready. Fix the error shown above it, or choose a device under MuMu device.', '229': 'Another program already reads this MuMu device. Close it, or choose another device under MuMu device.', '230': 'No free port for the console. Restart the computer, then press Start consoles.', '231': 'MuMu did not take the new screen size. Set it by hand in MuMu: Display, Custom 900 x 2000, DPI 300, then restart the device.', '236': 'Starting took too long twice. Restart MuMu, then press Start consoles. It was reported to us automatically: nothing to send us.', '237': 'The console cannot reach the Clash AI server. Check your internet, allow Clash AI in your firewall or antivirus, then press Stop consoles and Start consoles.'}

def explain(code: str) -> str:
    code = str(code or '')
    if code == '131':
        return 'Error 131: ' + NET['text'] if NET['text'] else 'Error 131: Clash AI cannot reach its server. Checking why...'
    text = HELP.get(code)
    if not text:
        return words(code)
    said = WORDS.get(code, '')
    return text if said and (not said.startswith('Error')) else f'Error {code}: {text}'
SERVER_NAMES = ('https://api.clashais.com', 'https://eu-api.clashais.com')
INTERNET_CHECK = 'https://www.cloudflare.com/cdn-cgi/trace'
NET = {'kind': '', 'text': '', 'at': 0.0, 'states': {}}
_NET_LOCK = threading.Lock()
NET_WORDS = {'down': "Our server is down right now; we're on it. Nothing to send us: Clash AI reconnects by itself.", 'switched': 'One of our servers is down; Clash AI is moving to the other one. It reconnects by itself in a few seconds.', 'blocked': 'Our servers are up, but Clash AI cannot connect to them from this computer. Check your internet, turn off VPN, or allow Clash AI in your firewall / antivirus, then press Try again.', 'in_the_way': "Something on this computer is in the way of Clash AI's connection (an antivirus web shield, a VPN or a proxy). Allow Clash AI in it or turn it off, then press Try again.", 'not_reached': 'Your internet works, but our server cannot be reached from this computer. If a VPN, firewall or antivirus is on, turn it off or allow Clash AI. Clash AI keeps trying by itself.', 'offline': 'This computer is not connected to the internet. Check your connection (and turn off VPN if one is on). Clash AI keeps trying by itself.'}

def _probe(url: str, path: str='/ping', timeout: float=6.0, pinned: bool=False) -> str:
    from urllib.parse import urlsplit
    parts = urlsplit(url + path)
    routes = [ROUTE['via']]
    if ROUTE['via'] is not None:
        routes.append(None)
    elif (proxy := system_proxy()) is not None:
        routes.append(proxy)
    found = 'none'
    for via in routes:
        try:
            conn = connection(parts, timeout, via, (_context() if pinned else _domain_context()) if parts.scheme == 'https' else None)
            conn.request('GET', parts.path or '/')
            reply = conn.getresponse()
            data = reply.read(4096)
            conn.close()
        except ssl.SSLCertVerificationError:
            found = 'tls'
            continue
        except Exception:
            continue
        return 'away' if reply.status >= 500 and (not data.lstrip().startswith(b'{')) else 'ok'
    return found

def why_131(max_age: float=60.0) -> str:
    with _NET_LOCK:
        if NET['kind'] and time.time() - NET['at'] < max_age and (NET['at'] > REACHED['at']):
            return NET['kind']
        main = str(CONFIG.get('server', '')).rstrip('/')
        ours = [main] + [u for u in (BACKUP.get(main),) + SERVER_NAMES if u and u != main]
        ours = list(dict.fromkeys(ours))
        states: dict = {}
        threads = [threading.Thread(target=lambda u=u: states.__setitem__(u, _probe(u, pinned=u == main)), daemon=True) for u in ours]
        for t in threads:
            t.start()
        for t in threads:
            t.join(15)
        states = {u: states.get(u, 'none') for u in ours}
        usable = [u for u in (main, BACKUP.get(main)) if u and states.get(u) == 'ok']
        if all((s == 'ok' for s in states.values())) or states.get(main) == 'ok':
            kind = 'blocked'
        elif usable:
            kind = 'switched'
            PREFER.update(url=usable[0], until=time.time() + 600)
        elif 'away' in states.values() or 'ok' in states.values():
            kind = 'down'
        elif 'tls' in states.values():
            kind = 'in_the_way'
        else:
            kind = 'not_reached' if _probe(INTERNET_CHECK, '', 6.0) in ('ok', 'away') else 'offline'
        NET.update(kind=kind, text=NET_WORDS[kind], at=time.time(), states=states)
        return kind

def server_down(within: float=600.0) -> bool:
    return NET['kind'] == 'down' and time.time() - NET['at'] < within and (NET['at'] > REACHED['at'])
OFFICIAL_LINE = 'Official Clash AI: discord.gg/clashai · 1 week $30 · 1 month $70 · Official resellers are listed there.'

def key_page(window: Window, error: str='') -> bool:
    busy = False
    while True:
        items = [('head', 'h', 1, '', 'Enter your activation code'), ('muted', 'm', 1, '', 'The code you received with your subscription. It works once, on this computer.'), ('input', 'code', not busy, '', 'Activation code'), ('button', 'activate', not busy, '', 'Checking...' if busy else 'Activate')]
        if error:
            items.append(('error', 'e', 1, '', error))
        if OFFICIAL_LINE:
            items += [('gap', 'og', 1, '', ''), ('muted', 'official', 1, '', OFFICIAL_LINE)]
        window.show('Clash AI', items)
        event = window.next(1.0)
        if event is None:
            continue
        if event[0] == 'close':
            return False
        if event[0] == 'click' and event[1] == 'activate':
            code = (window.texts.get('code') or '').strip()
            if not code:
                continue
            busy, error = (True, '')
            window.show('Clash AI', [('head', 'h', 1, '', 'Enter your activation code'), ('muted', 'm', 1, '', 'Checking the code...')])
            try:
                activate(code)
                return True
            except Refused as refused:
                if refused.code == '131':
                    window.show('Clash AI', [('head', 'h', 1, '', 'Enter your activation code'), ('muted', 'm', 1, '', 'Clash AI cannot reach its server. Checking why...')])
                    why_131(max_age=0)
                error = explain(refused.code)
            busy = False

def _detach_stdin() -> None:
    if not WIN:
        return
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL('kernel32')
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.SetStdHandle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
    nul = kernel32.CreateFileW('NUL', 2147483648 | 1073741824, 3, None, 3, 0, None)
    if nul and nul != ctypes.c_void_p(-1).value:
        kernel32.SetStdHandle(4294967286, nul)

def app() -> int:
    _detach_stdin()
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
    window = Window()
    load_home()
    prepare_folder()
    error = ''
    while True:
        if not _license().get('token'):
            if not key_page(window, error):
                return 0
            error = ''
        window.show('Clash AI', [('head', 'h', 1, '', 'Starting Clash AI...'), ('muted', 'm', 1, '', 'Checking your key and this computer.')])
        try:
            archive = fetch_core()
            break
        except Refused as refused:
            code = refused.code
            if code not in KEY_GONE:
                if code != '131':
                    report('handshake', f'refused {code}; the key is kept')
                again = 0.0
                if code == '131':
                    window.show('Clash AI', [('head', 'h', 1, '', 'Starting Clash AI...'), ('muted', 'm', 1, '', 'Clash AI cannot reach its server. Checking why...')])
                    again = 3.0 if why_131(max_age=0) == 'switched' else 30.0
                window.show('Clash AI', [('error', 'e', 1, '', explain(code)), ('button', 'retry', 1, '', 'Try again')] + ([('gap', 'og', 1, '', ''), ('muted', 'official', 1, '', OFFICIAL_LINE)] if OFFICIAL_LINE else []))
                until = time.time() + again if again else None
                while until is None or time.time() < until:
                    event = window.next(1.0)
                    if event and event[0] == 'close':
                        return 0
                    if event and event[0] == 'click':
                        break
                continue
            report('handshake', f'refused {code}: the key is dropped')
            _forget_key()
            error = explain(code)
    ARCHIVE[0] = archive
    unpack(archive)
    install()
    import clashai_hub
    return clashai_hub.main(window, sys.modules[__name__])
KEY_GONE = ('101', '102', '103', '110', '142')

def _forget_key() -> None:
    try:
        os.remove(_path('license.json'))
    except OSError:
        pass
_HOME_RE = None

def private_paths(text):
    import os
    import re
    global _HOME_RE
    if not isinstance(text, str) or not text:
        return text
    home = os.path.expanduser('~')
    if home and home not in ('~', '/', '\\'):
        for form in {home, home.replace('\\', '/'), home.replace('\\', '\\\\')}:
            text = text.replace(form, '~')
    if _HOME_RE is None:
        _HOME_RE = re.compile('(?i)(?:[a-z]:)?(?:\\\\\\\\|\\\\|/)(?:users|documents and settings)(?:\\\\\\\\|\\\\|/)[^\\\\/\\r\\n"\\\'<>|:*?]+|/hom[e]/[^/\\s"\\\']+|/var/roo[t]')
    return _HOME_RE.sub('~', text)

def report(where: str, text: str) -> None:
    try:
        body = json.dumps({'where': private_paths(where), 'error': private_paths(text)[-6000:], 'version': CONFIG.get('version', '')}).encode()
        call('/report', body, {'X-Key': _license().get('token') or '', 'Content-Type': 'application/json'}, timeout=10)
    except Exception:
        pass

def console() -> int:
    archive = _chunk()
    _detach_stdin()
    load_home()
    started = time.time()
    try:
        if CONFIG.get('numpy_first', True) is False:
            raise ImportError('skipped')
        import numpy
    except Exception:
        pass
    took = time.time() - started
    if took > 5:
        report('console: numpy slow to load', f'{took:.1f} s')
    ARCHIVE[0] = archive
    unpack(archive)
    install()
    threading.Thread(target=_watch_parent, daemon=True).start()
    run_file(CONFIG['target'], CONFIG.get('argv') or [])
    return 0
if __name__ == '__main__' and SOURCE:
    sys.modules.setdefault('clashai_loader', sys.modules[__name__])
    sys.exit(console() if CONFIG.get('mode') == 'run' else app())
