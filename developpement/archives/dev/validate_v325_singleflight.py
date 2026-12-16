from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import threading
import time

P = argparse.ArgumentParser()
P.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
P.add_argument('--report', type=Path)
A=P.parse_args()
ROOT=A.root.resolve(); sys.path.insert(0,str(ROOT/'src'))

from cutdeck import __version__
from cutdeck.engines.native_transition_playback import (
    _preview_cache_clear, _preview_cache_get, _preview_cache_put,
    _preview_cache_stats, _preview_flight_lock,
)

if __version__ != '0.4.5.32.7':
    raise AssertionError(f'Version inattendue: {__version__}')

_preview_cache_clear()
key='ab12cd34' + '0'*56
producer_count=0
producer_peak=0
active=0
stats_lock=threading.Lock()
barrier=threading.Barrier(8)
results=[]
errors=[]

def worker(i:int):
    global producer_count, producer_peak, active
    try:
        barrier.wait(timeout=3)
        cached=_preview_cache_get(key)
        if cached is None:
            with _preview_flight_lock(key):
                cached=_preview_cache_get(key)
                if cached is None:
                    with stats_lock:
                        producer_count += 1; active += 1; producer_peak=max(producer_peak,active)
                    time.sleep(0.05)
                    frames=(b'frame0',b'frame1',b'frame2')
                    _preview_cache_put(key,frames)
                    cached=frames
                    with stats_lock:
                        active -= 1
        results.append((i,cached))
    except Exception as exc:
        errors.append(repr(exc))

threads=[threading.Thread(target=worker,args=(i,)) for i in range(8)]
for t in threads:t.start()
for t in threads:t.join(timeout=5)
if any(t.is_alive() for t in threads): errors.append('thread_timeout')
expected=(b'frame0',b'frame1',b'frame2')
passed=(not errors and producer_count==1 and producer_peak==1 and len(results)==8 and all(v==expected for _,v in results))
report={
    'version':__version__, 'status':'PASS_SINGLE_FLIGHT' if passed else 'FAIL',
    'requesters':8, 'producer_count':producer_count, 'producer_peak':producer_peak,
    'cache':_preview_cache_stats(), 'errors':errors,
}
text=json.dumps(report,ensure_ascii=False,indent=2); print(text)
if A.report:A.report.write_text(text+'\n',encoding='utf-8')
raise SystemExit(0 if passed else 1)
