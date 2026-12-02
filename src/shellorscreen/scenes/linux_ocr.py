"""Linux OCR observations in normalized bottom-left coordinates."""
import csv,io,os,subprocess
from pathlib import Path
from PIL import Image

ENGINE='tesseract-eng-psm11-20261101'

def words(path, *, lines=False):
    prefix = Path(os.environ.get('SOS_TESSERACT_ROOT','/srv/shellorscreen/assets/tesseract'))
    with Image.open(path) as image: width,height=image.size
    env={**os.environ,'LD_LIBRARY_PATH':str(prefix/'usr/lib/x86_64-linux-gnu'),'OMP_THREAD_LIMIT':'1'}
    result=subprocess.run([str(prefix/'usr/bin/tesseract'),str(path),'stdout',
        '--tessdata-dir',str(prefix/'usr/share/tesseract-ocr/4.00/tessdata'),
        '-l','eng','--psm','11','tsv'],capture_output=True,text=True,check=True,env=env)
    rows=[row for row in csv.DictReader(io.StringIO(result.stdout),delimiter='\t')
          if row['level']=='5' and row['text'].strip()]
    groups={}
    for index,row in enumerate(rows):
        key=tuple(row[k] for k in ('page_num','block_num','par_num','line_num')) if lines else index
        groups.setdefault(key,[]).append(row)
    output=[]
    for group in groups.values():
        left=min(int(v['left']) for v in group);top=min(int(v['top']) for v in group)
        right=max(int(v['left'])+int(v['width']) for v in group)
        bottom=max(int(v['top'])+int(v['height']) for v in group)
        output.append({'text':' '.join(v['text'] for v in group),'box':
            [left/width,1-bottom/height,(right-left)/width,(bottom-top)/height]})
    return output
