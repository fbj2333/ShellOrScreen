"""Window observations inside the existing protected OSWorld process."""
INSTALLATION = None
import ctypes
import json
import os
import shlex
import subprocess
import time


def install():
    from flask import Flask, request, jsonify
    original = Flask.run

    def run(app, *args, **kwargs):
        kwargs['use_reloader'] = False

        native = ctypes.CDLL(os.path.join(os.path.dirname(__file__), '_window_sampler.so'))
        native.sampler_status.restype = ctypes.c_char_p
        native.sampler_records.restype = ctypes.c_char_p
        native.sampler_video.argtypes = [ctypes.c_char_p]

        def status():
            return json.loads(native.sampler_status())

        def visible_rows():
            def subtract(rect, cover):
                x,y,w,h=rect; a,b,c,d=cover
                left,top,right,bottom=max(x,a),max(y,b),min(x+w,a+c),min(y+h,b+d)
                if left>=right or top>=bottom:return [rect]
                return [r for r in [(x,y,w,top-y),(x,bottom,w,y+h-bottom),
                    (x,top,left-x,bottom-top),(right,top,x+w-right,bottom-top)] if r[2]>0 and r[3]>0]
            rows=[]
            for line in native.sampler_records().decode('utf-8','replace').splitlines():
                row=json.loads(line);width,height=row.pop('screen');covers=[]
                for window in row['windows']:
                    x,y,w,h=window['position']
                    left,top,right,bottom=max(0,x),max(0,y),min(width,x+w),min(height,y+h)
                    pieces=[[left,top,right-left,bottom-top]] if window['mapped'] and not window['utility'] and left<right and top<bottom else []
                    for cover in covers:pieces=[part for piece in pieces for part in subtract(piece,cover)]
                    window['visible']=bool(pieces);window['visible_regions']=pieces
                    if window.pop('opaque') and window['mapped'] and not window['utility']:covers.append(window['position'])
                rows.append(row)
            return rows

        @app.route('/measurement/windows', methods=['GET','POST'])
        def windows():
            if request.method=='GET':
                return jsonify(status())
            body=request.get_json()
            if body['operation']=='ready':
                return jsonify({'ready':True, 'installation':INSTALLATION, 'invocation':os.environ.get('INVOCATION_ID')})
            if body['operation']=='start':
                if native.sampler_start():raise RuntimeError('Window sampler did not start')
                deadline=time.monotonic()+10
                while not status()['samples']:
                    current=status()
                    if current['error']:raise RuntimeError(current['error'])
                    if time.monotonic()>deadline:raise RuntimeError('Window sampler did not produce a sample')
                    time.sleep(.01)
                return jsonify({'started':True})
            if body['operation']=='recording':
                subprocess.run(['sudo','-n','/usr/local/libexec/bench/bench-cmd-exec','--shell',
                    shlex.join(['setfacl','-m','u:bench-osworld:rx','--',os.path.dirname(body['video'])])+' && '+
                    shlex.join(['setfacl','-m','u:bench-osworld:r','--',body['video']])],
                    check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                native.sampler_video(os.fsencode(body['video']))
                return jsonify({'recording':True})
            native.sampler_stop()
            current=status()
            if current['error']:raise RuntimeError(current['error'])
            return jsonify({'interval_seconds':.5,'samples':visible_rows()})
        return original(app,*args,**kwargs)
    Flask.run=run
