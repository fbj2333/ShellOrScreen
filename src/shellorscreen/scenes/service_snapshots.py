"""Restore shared application state without stopping its container."""
from __future__ import annotations

import os

from .remote_execution import remote_python
from .service_instances import SOURCES

ROOT = os.environ.get('SOS_CLEAN_STATE_ROOT', '/srv/shellorscreen/fixtures/clean-state')

PROGRAM = r'''
import json,os,pathlib,subprocess,time,uuid
root=pathlib.Path(ROOT)/service
app=containers[0]
db=containers[1] if service=='woocommerce' else None
def run(args,**kwargs):
    return subprocess.run(args,check=True,**kwargs)
def execute(container,arguments,*,interactive=False,user=None):
    remaining=max(1,int(float(os.environ['SOS_REMOTE_DEADLINE'])-time.time()-3))
    return ['docker','exec']+(['-i'] if interactive else [])+(['-u',user] if user else [])+[container,'timeout','--kill-after=2s',str(remaining)+'s',*arguments]
def php(source,**kwargs):
    return run(execute(app,['php','-r',source],user='www-data'),**kwargs)
def occ(*args):
    result=run(execute(app,['php','/var/www/html/occ',*args],user='www-data'),capture_output=True,text=True)
    return result.stdout
def users():
    text=occ('user:list','--output=json')
    return json.loads(text[text.index('{'):])
def clean_users(keep=None):
    removed=[]
    for name in users():
        selected=(name not in keep if keep is not None else name.startswith(('proposal-','acme-client-','jordan-','dana-')))
        if selected:
            occ('user:delete',name);removed.append(name)
    return removed
def archive(paths,target):
    with target.open('wb') as output:
        run(execute(app,['tar','-C','/var/www/html','-cpf','-',*paths]),stdout=output,stderr=subprocess.PIPE)
def extract(target,erase):
    command='cd /var/www/html && '+('rm -rf -- '+' '.join(erase)+' && ' if erase else '')+'tar -xpf -'
    with target.open('rb') as source:
        run(execute(app,['sh','-c',command],interactive=True),stdin=source,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
def mysql(write):
    command='mysqldump --single-transaction --routines --triggers' if write else 'mysql'
    args=execute(db,['sh','-c','exec '+command+' -uroot -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE"'],interactive=not write)
    with (root/'mysql.sql').open('wb' if write else 'rb') as stream:
        run(args,**({'stdout':stream} if write else {'stdin':stream}),stderr=subprocess.PIPE)
def sqlite(write):
    # The native backup API copies a consistent live SQLite database. Its
    # temporary database is in shared memory, outside the overlay/data disk.
    temporary='/dev/shm/sos-state-'+uuid.uuid4().hex+'.db'
    config="$CONFIG=[];include '/var/www/html/config/config.php';$db=$CONFIG['datadirectory'].'/owncloud.db';"
    try:
        if write:
            source=config+'$a=new SQLite3($db);$b=new SQLite3('+json.dumps(temporary)+');if(!$a->backup($b))throw new Exception("SQLite backup failed");$b->close();$a->close();readfile('+json.dumps(temporary)+');'
            with (root/'nextcloud.db').open('wb') as output:php(source,stdout=output,stderr=subprocess.PIPE)
        else:
            with (root/'nextcloud.db').open('rb') as source:
                run(execute(app,['sh','-c','cat > '+temporary],interactive=True,user='www-data'),stdin=source,stderr=subprocess.PIPE)
            php(config+'$a=new SQLite3('+json.dumps(temporary)+',SQLITE3_OPEN_READONLY);$b=new SQLite3($db);if(!$a->backup($b))throw new Exception("SQLite restore failed");$b->close();$a->close();',capture_output=True)
    finally:
        run(execute(app,['rm','-f',temporary],user='www-data'),capture_output=True)

removed=[]
if action=='capture':root.mkdir(parents=True,exist_ok=True)
if service=='woocommerce':
    paths=['wp-config.php','.maintenance','wp-content/uploads']
    if action=='capture':
        # Preserve the original store/account; remove only ended fixtures.
        source="$_SERVER['HTTP_HOST']='172.17.0.1:18301';require '/var/www/html/wp-load.php';"
        source+="foreach(wc_get_orders(['limit'=>-1,'meta_key'=>'_sos_packing','meta_value'=>'yes']) as $o)$o->delete(true);"
        source+="foreach(wc_get_products(['limit'=>-1,'status'=>['publish','draft','pending','private']]) as $p)if(strpos($p->get_sku(),'MOVE-')===0)$p->delete(true);"
        php(source,capture_output=True)
        existing=json.loads(php('echo json_encode(array_values(array_filter('+json.dumps(paths)+',fn($p)=>file_exists("/var/www/html/".$p))));',capture_output=True,text=True).stdout)
        (root/'files.json').write_text(json.dumps(existing))
        archive(existing,root/'files.tar');mysql(True)
    else:
        mysql(False)
        extract(root/'files.tar',paths)
else:
    if action=='capture':
        removed=clean_users()
        (root/'users.json').write_text(json.dumps(list(users())))
    else:
        removed=clean_users(set(json.loads((root/'users.json').read_text())))
    # Native user deletion restores per-run data directories and shares.
    # Baseline accounts' files are not exposed by N13's credentials.
    occ('maintenance:mode','--on')
    try:
        sqlite(action=='capture')
        if action=='capture':archive(['config'],root/'config.tar')
        else:extract(root/'config.tar',[])
    finally:
        occ('maintenance:mode','--off')
print(json.dumps({'service':service,'action':action,'snapshot':str(root),'removed_users':removed}))
'''


def _execute(service, action):
    if service not in ('woocommerce', 'nextcloud'):
        raise ValueError(service)
    return remote_python('ROOT='+repr(ROOT)+'\nservice='+repr(service)+'\ncontainers='+repr(SOURCES[service])
                         +'\naction='+repr(action)+'\n'+PROGRAM,
                         timeout=1200 if action == 'capture' else 300)


def capture(service):
    """Remove ended fixture objects and export the clean application state."""
    return _execute(service, 'capture')


def restore(service):
    """Restore under the episode's service lock, before seeding its objects."""
    return _execute(service, 'restore')
