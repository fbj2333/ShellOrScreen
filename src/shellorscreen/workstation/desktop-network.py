#!/usr/bin/env python3
"""Connect the frozen desktop's private TAP network to this installation's services."""
import argparse
import asyncio
import json
import signal
import struct
from pathlib import Path


async def relay(reader, writer, connect):
    try:
        peer_reader, peer = await connect()
    except (OSError, KeyError):
        writer.close()
        return
    async def copy(source, target):
        while chunk := await source.read(65536):
            target.write(chunk)
            await target.drain()
        if target.can_write_eof():
            target.write_eof()
    try:
        await asyncio.gather(copy(reader, peer), copy(peer_reader, writer))
    except (ConnectionError, OSError):
        pass
    finally:
        peer.close()
        writer.close()


async def main(args):
    servers = []
    registry = args.ports
    channels = args.socket_dir
    guest_services = json.loads(registry.read_text())
    async def service_from_namespace(reader, writer):
        raw = await reader.readexactly(2)
        visible = str(struct.unpack('!H', raw)[0])
        # A task can temporarily point an existing port at its own application.
        port = json.loads(registry.read_text())[visible]
        if isinstance(port, dict):
            port = port['port']
        await relay(reader, writer, lambda: asyncio.open_connection('127.0.0.1', port))
    async def connect_to_host(visible):
        reader, writer = await asyncio.open_unix_connection(str(channels/'services.sock'))
        writer.write(struct.pack('!H', visible))
        return reader, writer
    async def unix_server(name, handler):
        path = channels/name
        path.unlink(missing_ok=True)
        servers.append(await asyncio.start_unix_server(handler, str(path)))
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, stopped.set)
    try:
        for name, guest, local in [('control',5000,args.control_port),('git',3000,args.git_port),('ssh',22,args.ssh_port)]:
            if not local:
                continue
            if args.inside:
                await unix_server(name+'.sock', lambda r,w,p=guest: relay(r,w,lambda:asyncio.open_connection('20.20.20.21',p)))
            else:
                servers.append(await asyncio.start_server(lambda r,w,n=name: relay(r,w,lambda:asyncio.open_unix_connection(str(channels/(n+'.sock')))),'127.0.0.1',local))
        if args.inside:
            for visible in guest_services:
                port = int(visible)
                address = '172.30.180.2' if port == 443 else '172.17.0.1'
                servers.append(await asyncio.start_server(lambda r,w,p=port: relay(r,w,lambda:connect_to_host(p)),address,port))
        else:
            await unix_server('services.sock',service_from_namespace)
        # asyncio.start_server already accepts connections.
        await stopped.wait()
    finally:
        for server in servers:
            server.close()
        loop.remove_signal_handler(signal.SIGTERM)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inside',action='store_true')
    parser.add_argument('--ports',required=True,type=Path)
    parser.add_argument('--socket-dir',required=True,type=Path)
    for flag in ('control','git','ssh'):
        parser.add_argument('--'+flag+'-port',type=int)
    asyncio.run(main(parser.parse_args()))

