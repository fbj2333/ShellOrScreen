"""Connect the existing private browser apps used by the concurrent-state probes."""
import json,os,shlex,time
from pathlib import Path
from .delivery_primitives import desktop_user
from shellorscreen.paths import SCENES

def cdp(b,expression=None,target_id=None,url_contains=None,method=None,params=None):
    # Chrome's existing debugging socket is loopback-only; read through the driver identity.
    source=(SCENES/'cdp.py').read_text()+"\nimport json,time\nrows=targets(0,port_base=9222)\n"
    if expression is None and method is None:source+='print(json.dumps(rows))'
    else:
        match = 'x.get("type")=="page" and '+(('x["id"]=='+repr(target_id)) if target_id else ('('+repr(url_contains or '')+' in x.get("url",""))'))
        source+='until=time.monotonic()+30\nwhile True:\n target=next((x for x in rows if '+match+'),None)\n if target is not None:break\n if time.monotonic()>=until:raise RuntimeError("Chrome target did not become available")\n time.sleep(.5);rows=targets(0,port_base=9222)\n'
        if method:source+='print(json.dumps(call(0,target,'+repr(method)+','+repr(params or {})+',port_base=9222)))'
        else:source+='print(json.dumps(evaluate(0,target,'+repr(expression)+',port_base=9222)))'
    return json.loads(b.display_shell('python3 -c '+shlex.quote(source)))

def dismiss_browser_alerts(backend, names, *, roles=('alert',), button_names=('Close',)):
    # Reading the desktop tree enables Chrome's native accessibility controls.
    # Invoke Close directly because another browser alert may cover its pixels.
    backend.env.a11y(backend.server)
    source = "import json, pyatspi\nnames = " + repr(tuple(names)) + "\nroles = " + repr(roles) + "\n"
    source += "button_names = " + repr(button_names) + "\n" + r"""
def walk(node):
    if node.getRoleName().startswith("document"):
        return
    yield node
    for child in node:
        if child is not None:
            yield from walk(child)
closed = []
for name in names:
    alerts = [node for app in pyatspi.Registry.getDesktop(0)
              if app.name == 'Google Chrome' for node in walk(app)
              if node.getRoleName() in roles and node.name == name]
    buttons = [node for alert in alerts for node in walk(alert)
               if node.getRoleName() in ('push button', 'button') and node.name in button_names]
    if buttons:
        closed.append(bool(buttons[0].queryAction().doAction(0)))
print(json.dumps(closed))
"""
    return any(json.loads(backend.display_shell('python3 -c ' + shlex.quote(source))))


def dismiss_password_bubble(backend):
    return dismiss_browser_alerts(backend, ('Save password?',))

def open_frozen_web_app(b,app,cert):
    path='/home/user/.local/share/ca-certificates/existing-web-apps.crt';b.install_file(path,cert,mode=0o644)
    zone='172.30.180.2'
    r=b.admin_shell("printf '\\n172.30.180.2 formcraft.172.30.180.2.nip.io teamchat.172.30.180.2.nip.io\\n' >> /etc/hosts\niptables -I BENCH_CMD 1 -d 172.30.180.2 -p tcp --dport 443 -j ACCEPT")
    if r['returncode']:raise RuntimeError(r)
    desktop_user(b,'pkill -x chrome || true')
    # Import the existing private web-app CA into Chromium's native NSS trust store.
    source=r'''import ctypes,ctypes.util,pathlib
n=ctypes.CDLL(ctypes.util.find_library('nss3'))
n.NSS_InitReadWrite.argtypes=[ctypes.c_char_p];n.NSS_InitReadWrite.restype=ctypes.c_int
assert n.NSS_InitReadWrite(b'sql:/home/user/.pki/nssdb')==0
import ssl
raw=ssl.PEM_cert_to_DER_cert(pathlib.Path('/home/user/.local/share/ca-certificates/existing-web-apps.crt').read_text())
class Item(ctypes.Structure):_fields_=[('type',ctypes.c_int),('data',ctypes.POINTER(ctypes.c_ubyte)),('len',ctypes.c_uint)]
buf=(ctypes.c_ubyte*len(raw)).from_buffer_copy(raw);item=Item(0,buf,len(raw))
n.CERT_GetDefaultCertDB.restype=ctypes.c_void_p
n.CERT_NewTempCertificate.argtypes=[ctypes.c_void_p,ctypes.POINTER(Item),ctypes.c_char_p,ctypes.c_int,ctypes.c_int];n.CERT_NewTempCertificate.restype=ctypes.c_void_p
cert=n.CERT_NewTempCertificate(n.CERT_GetDefaultCertDB(),ctypes.byref(item),None,0,1);assert cert
class Trust(ctypes.Structure):_fields_=[('sslFlags',ctypes.c_uint),('emailFlags',ctypes.c_uint),('objectSigningFlags',ctypes.c_uint)]
t=Trust(24,0,0)
n.PK11_GetInternalKeySlot.restype=ctypes.c_void_p
slot=n.PK11_GetInternalKeySlot();assert slot
n.PK11_ImportCert.argtypes=[ctypes.c_void_p,ctypes.c_void_p,ctypes.c_ulong,ctypes.c_char_p,ctypes.c_int];n.PK11_ImportCert.restype=ctypes.c_int
assert n.PK11_ImportCert(slot,cert,0,b'Existing benchmark web apps',0)==0
n.CERT_ChangeCertTrust.argtypes=[ctypes.c_void_p,ctypes.c_void_p,ctypes.POINTER(Trust)];n.CERT_ChangeCertTrust.restype=ctypes.c_int
assert n.CERT_ChangeCertTrust(n.CERT_GetDefaultCertDB(),cert,ctypes.byref(t))==0
n.NSS_Shutdown()
print('CA imported')'''
    desktop_user(b,'python3 -c '+shlex.quote(source))
    if app == 'mailhub':
        b.admin_shell("printf '\\n172.30.180.2 mailhub.172.30.180.2.nip.io\\n' >> /etc/hosts")
    return f'https://{app}.172.30.180.2.nip.io'


def browser_web_access(b,app):
    if ca := os.environ.get('SOS_WEB_CA_CERT'):
        return open_frozen_web_app(b,app,Path(ca).read_bytes())
    if app == 'mailhub' and os.environ.get('SOS_MAILHUB_ADDRESS'):
        desktop_user(b,'pkill -x chrome || true')
        return 'http://mailhub.test:18132'
    setting = 'SOS_' + app.upper() + '_WEB_URL'
    if url := os.environ.get(setting):
        desktop_user(b, 'pkill -x chrome || true')
        return url.rstrip('/')
    raise RuntimeError(f'Set {setting} to the guest-visible URL for {app}')
