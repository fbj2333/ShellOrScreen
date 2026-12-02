"""Per-episode WooCommerce and Nextcloud containers for the frozen workstation."""
import json, os, shlex, subprocess, time
from pathlib import Path

ROOT=Path(os.environ.get('SOS_SERVICE_INSTANCE_ROOT','/srv/shellorscreen/runs/services'))
SOURCES={
    'woocommerce': (
        os.environ.get('SOS_WOOCOMMERCE_CONTAINER','shellorscreen-wordpress-1'),
        os.environ.get('SOS_WOOCOMMERCE_DB_CONTAINER','shellorscreen-wordpress-db-1'),
    ),
    'nextcloud': (os.environ.get('SOS_NEXTCLOUD_CONTAINER','shellorscreen-nextcloud-1'),),
}

def docker(*args,**kw):
    return subprocess.run(['docker',*args],check=True,**kw)

def inspect(name):
    return json.loads(docker('inspect',name,capture_output=True,text=True).stdout)[0]

def create(service,identifier):
    root=ROOT/identifier;root.mkdir(parents=True,exist_ok=True)
    source=inspect(SOURCES[service][0]);network='sos-run-'+identifier
    docker('network','create',network,capture_output=True)
    app=network+'-app';containers=[]
    receipt={'service':service,'container':app,'network':network,'root':str(root),'containers':containers}
    (root/'instance.json').write_text(json.dumps(receipt))
    html=root/'html';html.mkdir()
    producer=subprocess.Popen(['docker','exec',SOURCES[service][0],'tar','-C','/var/www/html','-cpf','-','.'],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        docker('run','--rm','-i','--entrypoint','sh','-v',str(html)+':/target',source['Image'],'-c','cd /target && tar -xpf -',stdin=producer.stdout,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    finally:producer.stdout.close()
    if producer.wait():raise RuntimeError(producer.stderr.read().decode())
    clean=Path(os.environ['SOS_CLEAN_STATE_ROOT'])/service
    def into_html(command,stdin=None):
        return docker('run','--rm','-i','--entrypoint','sh','-v',str(html)+':/var/www/html',source['Image'],'-c',command,stdin=stdin,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    def launch(name,definition,volumes,alias,publish=False):
        cfg=definition['Config'];args=['run','-d','--name',name,'--network',network,'--network-alias',alias]
        if publish:
            address = '127.0.0.1' if os.environ.get('SOS_FROZEN_GUEST_PORTS') else '172.17.0.1'
            args += ['-p',address+'::80']
        for v in volumes:args+=['-v',v]
        for value in cfg['Env']:args+=['-e',value]
        if cfg['User']:args+=['--user',cfg['User']]
        if cfg['WorkingDir']:args+=['--workdir',cfg['WorkingDir']]
        entry=cfg['Entrypoint'] or []
        if entry:args+=['--entrypoint',entry[0]]
        args+=[definition['Image'],*entry[1:],*(cfg['Cmd'] or [])]
        docker(*args,capture_output=True);containers.append(name)
        (root/'instance.json').write_text(json.dumps(receipt))
    if service=='woocommerce':
        with (clean/'files.tar').open('rb') as stream:into_html('cd /var/www/html && rm -rf wp-config.php .maintenance wp-content/uploads && tar -xpf -',stream)
        db=inspect(SOURCES[service][1]);dbroot=root/'mysql';dbroot.mkdir()
        dbname=network+'-db'
        launch(dbname,db,[str(dbroot)+':/var/lib/mysql',str(clean/'mysql.sql')+':/docker-entrypoint-initdb.d/00-clean.sql:ro'],'wordpress-db')
        deadline=time.monotonic()+180
        while True:
            ready=subprocess.run(['docker','exec',dbname,'sh','-c','mysql --protocol=TCP -h127.0.0.1 -uroot -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE" -e "SELECT 1 FROM wp_options LIMIT 1"'],capture_output=True)
            if ready.returncode==0:break
            if time.monotonic()>deadline:raise RuntimeError('Per-run shop database did not finish initialization: '+ready.stderr.decode())
            time.sleep(1)
    else:
        with (clean/'config.tar').open('rb') as stream:into_html('cd /var/www/html && tar -xpf -',stream)
        with (clean/'nextcloud.db').open('rb') as stream:into_html('cat > /var/www/html/data/owncloud.db; rm -f /var/www/html/data/owncloud.db-wal /var/www/html/data/owncloud.db-shm; chown www-data:www-data /var/www/html/data/owncloud.db',stream)
    mounts=[str(html)+':/var/www/html']
    mounts += [m['Source']+':'+m['Destination']+':ro' for m in source['Mounts'] if not m['RW']]
    launch(app,source,mounts,'wordpress' if service=='woocommerce' else 'nextcloud',True)
    if service=='nextcloud':
        docker('exec','--user','www-data',app,'php','/var/www/html/occ',
               'maintenance:mode','--off',capture_output=True)
    if service=='woocommerce':
        deadline=time.monotonic()+90
        while True:
            ready=subprocess.run(['docker','exec',app,'php','-r',
                "if(!is_file('/var/www/html/wp-config.php'))exit(75);require '/var/www/html/wp-load.php';if(!function_exists('wc_get_products'))exit(76);echo 'SHOP_READY';"],capture_output=True)
            if ready.returncode==0 and ready.stdout.endswith(b'SHOP_READY'):break
            if time.monotonic()>deadline:raise RuntimeError('Per-run WordPress startup failed: '+(ready.stdout+ready.stderr).decode(errors='replace'))
            time.sleep(1)
    port=int(inspect(app)['NetworkSettings']['Ports']['80/tcp'][0]['HostPort'])
    address = '127.0.0.1' if os.environ.get('SOS_FROZEN_GUEST_PORTS') else '172.17.0.1'
    receipt.update(port=port,host_base='http://'+address+':'+str(port))
    (root/'instance.json').write_text(json.dumps(receipt))
    return receipt

def attach(context,service):
    b=context.backend
    if not getattr(b,'service_isolation',False):return None
    instance=create(service,b.service_instance_id)
    b._service_instance=instance
    visible=18301 if service=='woocommerce' else 18302
    port=instance['port']
    if registry := os.environ.get('SOS_FROZEN_GUEST_PORTS'):
        set_route(Path(registry),visible,identifier=b.service_instance_id,port=port)
        result=b.admin_shell(f'iptables -I BENCH_CMD 1 -d 172.17.0.1 -p tcp --dport {visible} -j ACCEPT')
        if result['returncode']:raise RuntimeError(result)
        return instance
    command=f'iptables -I BENCH_CMD 1 -d 172.17.0.1 -p tcp --dport {port} -j ACCEPT && iptables -t nat -I OUTPUT 1 -d 172.17.0.1 -p tcp --dport {visible} -j DNAT --to-destination 172.17.0.1:{port}'
    result=b.admin_shell(command)
    if result['returncode']:raise RuntimeError(result)
    return instance

def set_route(registry, visible, identifier, port=None):
    import fcntl
    with registry.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        routes=json.loads(registry.read_text())
        key=str(visible)
        current=routes[key]
        if port is None:
            if not isinstance(current,dict) or current['id']!=identifier:return
            routes[key]=current['base']
        else:
            base=current['base'] if isinstance(current,dict) else current
            routes[key]={'id':identifier,'port':port,'base':base}
        tmp=registry.with_suffix('.new')
        tmp.write_text(json.dumps(routes));tmp.replace(registry)


def release(backend):
    root=ROOT/backend.service_instance_id
    if not (root/'instance.json').exists():return
    value=json.loads((root/'instance.json').read_text())
    if registry := os.environ.get('SOS_FROZEN_GUEST_PORTS'):
        set_route(Path(registry),18301 if value['service']=='woocommerce' else 18302,backend.service_instance_id)
    for name in reversed(value['containers']):docker('rm','-f',name,capture_output=True)
    docker('network','rm',value['network'],capture_output=True)
    value['released_at']=time.time();(root/'instance.json').write_text(json.dumps(value))
