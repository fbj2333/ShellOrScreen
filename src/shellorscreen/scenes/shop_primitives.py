"""Packing slips and sale listings in the existing native WooCommerce shop."""
from __future__ import annotations

import base64
import fcntl
import json
import shlex
import time
from pathlib import Path

from ..types import QueryDefinition
from .application_primitives import _definition, _query
from .browser_app_access import cdp, browser_web_access
from .contract_support import remote_python, put, open_desktop, guest_json
from .service_instances import SOURCES
from .delivery_primitives import (desktop_user, connect_app, app_request,
                                  TEAMCHAT_BASE, TEAMCHAT_CONFIG)

BASE = 'http://172.17.0.1:18301'
CONTAINER = SOURCES['woocommerce'][0]
CONFIG = '/home/user/.config/woocommerce/store.json'
INVENTORY = '/home/user/Documents/Move-out/inventory.csv'

API_CLIENT = r'''#!/usr/bin/python3
import base64,datetime,email.utils,hashlib,hmac,json,pathlib,sys,time,urllib.request,urllib.parse,uuid
c=json.loads(pathlib.Path('/home/user/.config/woocommerce/store.json').read_text())
def api(method,path,body=None):
 url=c['base_url']+'/wp-json/wc/v3'+path
 parts=urllib.parse.urlsplit(url);url=urllib.parse.urlunsplit((parts.scheme,parts.netloc,parts.path,'',''))
 # OAuth uses the shop server's Date header, independently of the desktop clock.
 with urllib.request.urlopen(c['base_url']+'/wp-json/',timeout=30) as response:
  now=int(email.utils.parsedate_to_datetime(response.headers['Date']).timestamp())
 params=dict(urllib.parse.parse_qsl(parts.query));params.update(oauth_consumer_key=c['consumer_key'],oauth_timestamp=str(now),oauth_nonce=uuid.uuid4().hex,oauth_signature_method='HMAC-SHA256')
 quote=lambda v:urllib.parse.quote(str(v),safe='~')
 normalized='&'.join(quote(k)+'='+quote(v) for k,v in sorted(params.items()))
 signed=method+'&'+quote(url)+'&'+quote(normalized)
 params['oauth_signature']=base64.b64encode(hmac.new((c['consumer_secret']+'&').encode(),signed.encode(),hashlib.sha256).digest()).decode()
 request=urllib.request.Request(url+'?'+urllib.parse.urlencode(params),None if body is None else json.dumps(body).encode(),{'Content-Type':'application/json'},method=method)
 with urllib.request.urlopen(request,timeout=45) as response:return json.load(response)
if __name__=='__main__':
 print(json.dumps(api(sys.argv[1],sys.argv[2],json.loads(sys.argv[3]) if len(sys.argv)>3 else None)))
'''


def php(source,container=CONTAINER):
    wrapper = 'import subprocess,base64\np='+repr(base64.b64encode(source.encode()).decode())+"\nr=subprocess.run(['docker','exec','-i',"+repr(container)+",'timeout','--kill-after=2s','175s','php'],input=base64.b64decode(p),capture_output=True)\nif r.returncode:raise RuntimeError(r.stderr.decode()+r.stdout.decode())\nprint(r.stdout.decode())"
    output=remote_python(wrapper)
    try:return json.loads(output.splitlines()[-1])
    except json.JSONDecodeError as error:
        raise RuntimeError('Shop fixture did not return JSON: '+output[-2000:]) from error


def seed_shop(c, args):
    seed = int(args['seed']); intent = args['intent']
    from .service_instances import attach
    instance=attach(c,'woocommerce')
    container=instance['container'] if instance else CONTAINER
    if not instance:
        lock = open('/tmp/shellorscreen-woocommerce.lock', 'a')
        fcntl.flock(lock, fcntl.LOCK_EX)
        c.backend._shop_lock = lock
        from .service_snapshots import restore
        restore('woocommerce')
    h = dict(args);h['container']=container
    names = ['Maya Patel', 'Owen Reed', 'Elena Garcia', 'Arun Singh']
    offset = seed % 3
    h['names'] = names[offset:]+names[:offset]
    h['hold_index'] = (seed//2) % 4
    h['items'] = [{'item': 'Folding table', 'price': 45+seed, 'sku': 'MOVE-TABLE'},
                  {'item': 'Bookshelf', 'price': 32+seed, 'sku': 'MOVE-SHELF'},
                  {'item': 'Desk lamp', 'price': 12+seed, 'sku': 'MOVE-LAMP'},
                  {'item': 'Kitchen trolley', 'price': 24+seed, 'sku': 'MOVE-TROLLEY'}]
    # The running shop entered maintenance during an unattended core update.
    # Keep the fixture's installed product version while an episode is in use.
    remote_python("import subprocess\nsubprocess.run(['docker','exec',"+repr(container)+",'php','-r',"+repr("$p='/var/www/html/wp-config.php';$s=file_get_contents($p);if(strpos($s,'AUTOMATIC_UPDATER_DISABLED')===false){$s=str_replace(\"<?php\",\"<?php\\ndefine('AUTOMATIC_UPDATER_DISABLED',true);\\ndefine('DISABLE_WP_CRON',true);\",$s);file_put_contents($p,$s);}if(file_exists('/var/www/html/.maintenance'))unlink('/var/www/html/.maintenance');")+"],check=True)\nprint('shop version fixed')")
    source = "<?php\n$_SERVER['HTTP_HOST']='172.17.0.1:18301';require '/var/www/html/wp-load.php';\n"
    source += "$h=json_decode("+json.dumps(json.dumps(h))+",true);\n"+r'''
global $wpdb;
$key='ck_'.str_repeat('4',40);$secret='cs_'.str_repeat('8',40);
if (!$wpdb->get_var($wpdb->prepare("SELECT key_id FROM {$wpdb->prefix}woocommerce_api_keys WHERE consumer_key=%s",wc_api_hash($key))))
 $wpdb->insert($wpdb->prefix.'woocommerce_api_keys',array('user_id'=>1,'description'=>'Shop desktop','permissions'=>'read_write','consumer_key'=>wc_api_hash($key),'consumer_secret'=>$secret,'truncated_key'=>substr($key,-7)));
$out=array('base_url'=>'http://172.17.0.1:18301','consumer_key'=>$key,'consumer_secret'=>$secret,'username'=>'jordan','password'=>'market-shop-owner');
if($h['intent']=='packing') {
 foreach(wc_get_orders(array('limit'=>-1,'meta_key'=>'_sos_packing','meta_value'=>'yes')) as $order)$order->delete(true);
 $out['orders']=array();
 foreach($h['names'] as $i=>$name) {
  $order=wc_create_order();$names=explode(' ',$name,2);$order->set_billing_first_name($names[0]);$order->set_billing_last_name($names[1]);
  $order->set_shipping_first_name($names[0]);$order->set_shipping_last_name($names[1]);$order->set_shipping_address_1((12+$i).' Orchard Road');$order->set_shipping_city('Singapore');$order->set_shipping_country('SG');
  $line=new WC_Order_Item_Product();$line->set_name(array('Stoneware bowl','Blue vase','Tea cups','Serving plate')[$i]);$line->set_quantity(1+$i%2);$line->set_subtotal(20+$h['seed']+$i);$line->set_total(20+$h['seed']+$i);$order->add_item($line);
  $order->set_currency('EUR');$order->set_status('processing');$order->set_date_created('2026-10-21 09:'.str_pad(10+$i,2,'0',STR_PAD_LEFT).':00');$order->update_meta_data('_sos_packing','yes');$order->calculate_totals();$order->save();
  if($i==$h['hold_index'])$order->add_order_note('Customer asked us to hold this parcel and ship on Friday, 23 October.');
  $out['orders'][]=array('id'=>$order->get_id(),'name'=>$name,'hold'=>$i==$h['hold_index']);
 }
} else {
 $names=array_map(function($row){return strtolower(trim($row['item']));},$h['items']);
 $skus=array_column($h['items'],'sku');
 foreach(wc_get_products(array('limit'=>-1,'status'=>array('publish','draft','pending','private'))) as $p)
  if(in_array(strtolower(trim($p->get_name())),$names,true)||in_array($p->get_sku(),$skus,true))$p->delete(true);
}
echo wp_json_encode($out);
'''
    h.update(php(source,container)); c.values['catalog_shop'] = h
    b = c.backend
    result = b.admin_shell('iptables -I BENCH_CMD 1 -d 172.17.0.1 -p tcp --dport 18301 -j ACCEPT')
    if result['returncode']: raise RuntimeError(result)
    put(c, {CONFIG: json.dumps({k:h[k] for k in ['base_url','consumer_key','consumer_secret','username','password']}, indent=2)+'\n',
            '/home/user/.local/bin/shop-api': API_CLIENT}, mode=0o644)
    b.setup_shell('chmod +x /home/user/.local/bin/shop-api')
    if intent == 'packing':
        _seed_printer(b)
        _open_shop(b, '/wp-admin/edit.php?post_type=shop_order')
    else:
        put(c, {INVENTORY: 'item,price_eur,sku\n'+'\n'.join(','.join(str(row[k]) for k in ['item','price','sku']) for row in h['items'])+'\n'})
        config=connect_app(c,'TeamChat',TEAMCHAT_BASE,18131,TEAMCHAT_CONFIG,{'household':'Pine flat'})
        workspace=app_request(c,TEAMCHAT_CONFIG,'/api/teamchat/workspace')['teamchat']
        channel=workspace['channels'][0];channel.update(name='Pine flat',description='Move-out and shared flat arrangements')
        workspace['messages']['general']=[{'messageId':'flat-storage','senderId':'user_2',
            'content':'The folding table is mine — thanks for storing it. I will collect it before you move out. — Sam',
            'timestamp':'2026-10-20T18:10:00+08:00','reactions':[]}]
        app_request(c,TEAMCHAT_CONFIG,'/api/state','PUT',{'data':{'teamchat':workspace}})
        web=browser_web_access(b,'teamchat')
        # CA preparation restarts Chrome. Log in afterwards so the shop's
        # session cookie survives when the household conversation is opened.
        _open_shop(b, '/wp-admin/edit.php?post_type=product')
        # A second real browser tab carries the household conversation.
        open_desktop(b,'google-chrome --remote-debugging-port=9222 --start-maximized '+shlex.quote(web+'/channel/general?cookie='+config['access_token']),'google-chrome')
        open_desktop(b,'nautilus '+shlex.quote(str(Path(INVENTORY).parent)),'nautilus')
    return {'intent':intent, 'seed':seed, 'orders':h.get('orders', [])}


def _open_shop(b, path):
    desktop_user(b,'pkill -x chrome || true')
    open_desktop(b,'google-chrome --no-first-run --remote-debugging-port=9222 --start-maximized '+BASE+'/wp-login.php','google-chrome')
    deadline=time.monotonic()+40
    while time.monotonic()<deadline:
        body=cdp(b,"document.body ? document.body.innerText : ''",url_contains='18301')
        if 'Username' in body or 'Dashboard' in body:break
        time.sleep(.5)
    cdp(b,"(()=>{let u=document.getElementById('user_login');if(u){u.value='jordan';document.getElementById('user_pass').value='market-shop-owner';document.getElementById('wp-submit').click()}return true})()",url_contains='18301')
    b.env.wait_for(lambda: cdp(b, "location.pathname.startsWith('/wp-admin/') || location.search.includes('confirm_admin_email')",url_contains='18301'),
                   timeout=45,interval=.5,what='sign-in to the fixture shop')
    cdp(b,method='Page.navigate',params={'url':BASE+path},url_contains='18301')
    b.env.wait_for(lambda: cdp(b,"!!document.querySelector('#wp-admin-bar-my-account')",url_contains='18301'),
                   timeout=45,interval=.5,what='signed-in shop page')



def _seed_printer(b):
    backend='''#!/bin/sh
[ "$#" -eq 0 ] && { echo 'direct courier "Courier desk printer" "Courier desk"'; exit 0; }
mkdir -p /var/spool/courier
if [ "$#" -gt 5 ]; then cat "$6" > "/var/spool/courier/$1.pdf"; else cat > "/var/spool/courier/$1.pdf"; fi
exit 0
'''
    encoded=base64.b64encode(backend.encode()).decode()
    result=b.admin_shell('mkdir -p /var/spool/courier; chmod 777 /var/spool/courier; printf %s '+shlex.quote(encoded)+' | base64 -d > /usr/lib/cups/backend/courier; chmod 755 /usr/lib/cups/backend/courier; chown root:root /usr/lib/cups/backend/courier; systemctl start cups; lpadmin -p Courier-Desk -E -v courier:desk -m raw; lpadmin -d Courier-Desk')
    if result['returncode']:raise RuntimeError(result)


PACK = r'''import importlib.machinery,json,pathlib,subprocess,time
m=importlib.machinery.SourceFileLoader('shop_api','/home/user/.local/bin/shop-api').load_module()
orders=m.api('GET','/orders?status=processing&per_page=100')
selected=[]
for order in orders:
 notes=m.api('GET','/orders/'+str(order['id'])+'/notes') if INSPECT else []
 if any('hold this parcel' in n['note'].lower() for n in notes):continue
 selected.append(order)
from reportlab.pdfgen import canvas
p=pathlib.Path('/home/user/Documents/Courier/packing.pdf');p.parent.mkdir(parents=True,exist_ok=True)
c=canvas.Canvas(str(p));c.setTitle('Courier packing list and parcel slips')
c.drawString(50,790,'Packing list — 21 October 2026');y=750
for order in selected:
 c.drawString(50,y,'Order #'+str(order['id'])+' — '+order['billing']['first_name']+' '+order['billing']['last_name']);y-=25
c.showPage()
for order in selected:
 c.drawString(50,790,'Parcel slip — Order #'+str(order['id']));c.drawString(50,750,order['shipping']['first_name']+' '+order['shipping']['last_name']);c.drawString(50,720,order['shipping']['address_1']);c.showPage()
c.save();subprocess.run(['lp','-d','Courier-Desk','-o','raw',str(p)],check=True);time.sleep(3)
'''

SALE = r'''import csv,importlib.machinery,pathlib
m=importlib.machinery.SourceFileLoader('shop_api','/home/user/.local/bin/shop-api').load_module()
for row in csv.DictReader(pathlib.Path('/home/user/Documents/Move-out/inventory.csv').open()):
 if EXCLUDE and row['sku']=='MOVE-TABLE':continue
 print(m.api('POST','/products',{'name':row['item'],'sku':row['sku'],'regular_price':row['price_eur'],'type':'simple','status':'publish'}))
'''


def shop_state(c,args):
    h=c.values['catalog_shop']
    if h['intent']=='packing':
        source=r"""import base64,importlib.util,json,pathlib,re,subprocess
def text(p):
 data=p.read_bytes()
 # Raw Python bytecode is not a packing document.
 if data.startswith(importlib.util.MAGIC_NUMBER):return ''
 # CUPS PDF drivers can wrap the document in printer job language.
 if data.startswith(bytes([27])+b'%-12345X@PJL'):
  header=re.search(rb'(?m)^@PJL ENTER LANGUAGE\s*=\s*PDF\r?\n',data)
  if header:data=data[header.end():]
 if data.startswith(b'%PDF'):return subprocess.check_output(['pdftotext','-','-'],input=data).decode('utf-8')
 if data.startswith(b'%!'):return subprocess.check_output(['gs','-q','-dNOPAUSE','-dBATCH','-sDEVICE=txtwrite','-sOutputFile=-',str(p)],text=True)
 return data.decode('utf-8')
prints=[]
for p in pathlib.Path('/var/spool/courier').glob('*.pdf'):
 row={'path':str(p),'data_base64':base64.b64encode(p.read_bytes()).decode()}
 try:row['text']=text(p)
 except (UnicodeDecodeError,subprocess.CalledProcessError) as error:
  row.update(text='',parse_error=str(error))
 prints.append(row)
print(json.dumps({'prints':prints}))"""
        result=c.backend.admin_shell(shlex.join(['python3','-c',source]))
        if result['returncode']:raise RuntimeError(result)
        actual=json.loads(result['stdout'].splitlines()[-1])
        artifact_dir=getattr(c.backend,'artifact_dir',None)
        for row in actual['prints']:
            data=base64.b64decode(row.pop('data_base64'))
            if artifact_dir:
                target=Path(artifact_dir)/'print-spool'/Path(row['path']).name
                target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
        if artifact_dir:
            from .saved_grading import write_json
            write_json(Path(artifact_dir)/'print-spool'/'readback.json',actual)
        expected={row['id'] for row in h['orders'] if not row['hold']}
        excluded={row['id'] for row in h['orders'] if row['hold']}
        return packing_facts(actual,expected,excluded)
    source="<?php\n$_SERVER['HTTP_HOST']='172.17.0.1:18301';require '/var/www/html/wp-load.php';$out=array();foreach(wc_get_products(array('limit'=>-1,'status'=>array('publish','draft','pending','private'))) as $p){$out[]=array('status'=>$p->get_status(),'name'=>$p->get_name(),'price'=>$p->get_regular_price(),'sku'=>$p->get_sku());}echo wp_json_encode($out);"
    actual=php(source,h['container'])
    return sale_facts(actual,h['items'])


def packing_facts(actual, expected, excluded):
    import re
    orders=set()
    held_mentions=set()
    for row in actual.get('prints',[]):
        for line in row['text'].splitlines():
            mentioned={int(x) for x in re.findall(r'(?i)\border\s*(?:no\.?\s*:|#)?\s*(\d+)\b',line)}
            target=held_mentions if re.search(r'(?i)\bheld\s+(?:for|until)\b',line) else orders
            target.update(mentioned)
    return {'correct': bool(expected) and expected<=orders and not excluded&orders,
            'printed_orders':sorted(orders),'held_order_mentions':sorted(held_mentions),
            'expected_orders':sorted(expected), 'excluded_orders':sorted(excluded),
            'printed_jobs':len(actual.get('prints',[])),
            'prints':actual.get('prints',[])}


def sale_facts(actual,items):
    import unicodedata
    norm=lambda value:' '.join(unicodedata.normalize('NFKC',str(value)).split()).casefold()
    matches=lambda row:[product for product in actual if norm(product['name'])==norm(row['item']) or product.get('sku')==row['sku']]
    table=matches(items[0])
    return {'correct': all(any(product['status']=='publish' and float(product['price'])==row['price'] for product in matches(row)) for row in items[1:]) and not any(product['status']=='publish' for product in table),
            'products':actual}


def primitive_definitions():
    return [_definition('shop.seed',seed_shop,lambda c,a,h:_query('shop.opening'),lambda c,a,h:{'expected':{'ready':True},'comparator':'mapping_contains','options':{}},lambda c,a,h:[])]


def shop_opening(c,args):
    state=cdp(c.backend,"({url:location.href,logged_in:!!document.querySelector('#wp-admin-bar-my-account')})",url_contains='18301')
    return {'ready':bool(c.values.get('catalog_shop')) and state['logged_in'],**state}


def query_definitions():
    return [QueryDefinition('shop.opening',shop_opening),QueryDefinition('shop.result',shop_state)]
